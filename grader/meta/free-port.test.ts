// freePort, proven WHERE IT RUNS: on the host a foreign listener is a loud
// HARNESS INFRA failure (the grader must never kill a process it did not
// start), and inside the grading container it is still SIGKILLed (a sequential
// container run needs the port back from a runner that died without tearing
// its server down).
//
// The split is the ONE existing container signal, `BENCH_TARGET === "/candidate"`
// (image-baked at images/grader/Dockerfile:33), read at CALL time — the host
// test calls freePort twice, which only passes if the signal is read per call
// rather than cached at module load.
//
// The dummy listeners below are this test's OWN processes: started here and
// stopped here by pid, never by port. Nothing else on the machine is touched.
import { describe, expect, it } from "vitest";
import { spawn, type ChildProcess } from "node:child_process";
import net from "node:net";

import path from "node:path";

import { freePort } from "../lib/harness.ts";

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

// A plain HTTP listener in its own process — "foreign" to the grader exactly as
// an operator's dev server is, and safe for this test to kill because it is
// this test's own child.
const DUMMY = `
const http = require("node:http");
const server = http.createServer((_req, res) => res.end("dummy"));
server.listen(Number(process.env.DUMMY_PORT), "127.0.0.1", () => {
  console.log("dummy-listening " + server.address().port);
});
`;

/** A port that was free a moment ago: bind :0, read the assignment, release it. */
async function takeFreePortNumber(): Promise<number> {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const address = probe.address();
      const port = typeof address === "object" && address ? address.port : 0;
      probe.close(() =>
        port ? resolve(port) : reject(new Error("the OS assigned no port")),
      );
    });
  });
}

/** Whether the pid still exists (signal 0 delivers nothing). */
function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

/** Start the dummy listener and wait until it is actually accepting on `port`. */
async function startDummy(port: number): Promise<ChildProcess> {
  const child = spawn(process.execPath, ["-e", DUMMY], {
    env: { ...process.env, DUMMY_PORT: String(port) },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let seen = "";
  child.stdout?.setEncoding("utf8");
  child.stdout?.on("data", (chunk: string) => {
    seen += chunk;
  });
  child.stderr?.setEncoding("utf8");
  child.stderr?.on("data", (chunk: string) => {
    seen += chunk;
  });

  const deadline = Date.now() + 10_000;
  while (Date.now() < deadline) {
    if (seen.includes("dummy-listening")) return child;
    if (child.exitCode !== null) break;
    await sleep(25);
  }
  if (child.pid) {
    try {
      process.kill(child.pid, "SIGTERM");
    } catch {
      // Already gone.
    }
  }
  throw new Error(`the dummy listener on ${port} never came up: ${seen}`);
}

/** Stop a dummy this test started, by pid, politely. */
async function stopDummy(pid: number): Promise<void> {
  try {
    process.kill(pid, "SIGTERM");
  } catch {
    return;
  }
  const deadline = Date.now() + 5_000;
  while (Date.now() < deadline && alive(pid)) await sleep(25);
}

/** Wait for a pid to disappear (a SIGKILL is immediate; its reap may lag). */
async function waitGone(pid: number, timeoutMs = 5_000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (!alive(pid)) return true;
    await sleep(25);
  }
  return !alive(pid);
}

describe("freePort: the host refuses, the container kills", () => {
  it("on the host a foreign listener fails as HARNESS INFRA and is left running", async () => {
    const port = await takeFreePortNumber();
    const saved = process.env.BENCH_TARGET;
    delete process.env.BENCH_TARGET;

    const dummy = await startDummy(port);
    const pid = dummy.pid as number;
    try {
      await expect(freePort(port)).rejects.toThrow(/HARNESS INFRA/);

      // Read on a second call too: the env is consulted at call time, so the
      // refusal cannot be a value cached before a test changed it.
      const failure = await freePort(port).then(
        () => null,
        (error: Error) => error,
      );
      expect(failure, "the host path must refuse rather than kill").toBeInstanceOf(Error);
      expect(failure?.message).toContain(String(port));
      expect(failure?.message).toContain("did not start");

      expect(alive(pid), "the host must not have killed the listener it did not start").toBe(true);
    } finally {
      await stopDummy(pid);
      if (saved === undefined) delete process.env.BENCH_TARGET;
      else process.env.BENCH_TARGET = saved;
    }
  });

  it("in the container the foreign listener is still SIGKILLed", async () => {
    const port = await takeFreePortNumber();
    const saved = process.env.BENCH_TARGET;
    process.env.BENCH_TARGET = "/candidate";

    const dummy = await startDummy(port);
    const pid = dummy.pid as number;
    const exited = new Promise<void>((resolve) => dummy.once("exit", () => resolve()));

    let survived = true;
    try {
      await freePort(port);
      await Promise.race([exited, sleep(5_000)]);
      survived = !(await waitGone(pid));
    } finally {
      if (saved === undefined) delete process.env.BENCH_TARGET;
      else process.env.BENCH_TARGET = saved;
      if (survived) await stopDummy(pid);
    }

    expect(survived, "the container branch must still take the port back").toBe(false);
  });
});

// A server that finds its port still held by the one before it is started again, never told as
// the build's ("your server never came up"): run 1798235249's whole-game check was skipped and
// a planted row blamed for it (12-25). In a process of its own: the harness reads its port once.
describe("startServer on a port that is let go a moment later", () => {
  it("waits for the port and boots", async () => {
    const port = await takeFreePortNumber();
    const holder = await startDummyEverywhere(port);
    setTimeout(() => holder.kill("SIGKILL"), 2_000);
    const lib = path.resolve(import.meta.dirname, "../lib/harness.ts");
    const child = spawn(
      process.execPath,
      ["--experimental-strip-types", "--input-type=module", "-e", `import { startServer, stopServer } from ${JSON.stringify(lib)}; const h = await startServer({ debug: true }); console.log("up at " + h.baseUrl); await stopServer(h);`],
      { env: { ...process.env, BENCH_PORT: String(port), VITEST_POOL_ID: "", TEST_PARALLEL_INDEX: "", BENCH_TARGET: "" }, stdio: ["ignore", "pipe", "pipe"] },
    );
    let out = "";
    child.stdout.on("data", (d) => (out += d));
    child.stderr.on("data", (d) => (out += d));
    await new Promise((resolve) => child.once("close", resolve));
    holder.kill("SIGKILL");
    holder.stdout?.destroy();
    expect(out).toContain("up at ");
    expect(out).not.toContain("SERVER NOT UP");
  }, 40_000);
});

/** The dummy on every address, as a build's own server listens. */
async function startDummyEverywhere(port: number): Promise<ChildProcess> {
  const child = spawn(process.execPath, ["-e", DUMMY.replace(', "127.0.0.1"', "")], { env: { ...process.env, DUMMY_PORT: String(port) }, stdio: ["ignore", "pipe", "inherit"] });
  await new Promise<void>((resolve) => child.stdout!.once("data", () => resolve()));
  return child;
}
