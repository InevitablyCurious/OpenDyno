import {
  execFile,
  spawn,
  type ChildProcess,
  type ChildProcessWithoutNullStreams,
} from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { fileURLToPath, pathToFileURL } from "node:url";

const execFileAsync = promisify(execFile);

// ── THE PORT IS ASSIGNED, NOT FIXED ─────────────────────────────────────────
//
// The grader needs a KNOWN port, which is not the same requirement as a FIXED
// one — and conflating the two is what made the built artifact impossible to
// run alongside a grading pass. `BENCH_PORT` assigns it; unset, it is 8002
// exactly as before, so a default grading run is byte-identical to every run
// that came before this seam and stays comparable with them.
//
// The artifact reads the same value from `PORT` (scaffold/golden
// `Number(process.env.PORT ?? 8002)`), and `startServer` passes it down
// explicitly rather than letting the operator's shell decide.
// ── ONE PORT PER WORKER ─────────────────────────────────────────────────────
//
// The suite runs SERIALLY today for one reason: every runner, and every test
// inside the frontend runner, boots a game server on the same fixed port, so
// two at once would fight over it and over each other's in-memory game state.
//
// That is a shared-resource problem, not a sequencing one. Verified in the test
// bodies: every frontend test builds its own position from scratch — F03 starts
// a new game and forces its own dice, F09 constructs an entire board and pushes
// it in — and none reads anything a previous test left behind. Give each worker
// its own server and the constraint is gone.
//
// The index comes from whichever runner is driving. Both set it per worker
// PROCESS, and this module is evaluated per process, so `PORT` and `BASE_URL`
// are already correct everywhere they are read — no test has to ask.
//
//   Playwright  TEST_PARALLEL_INDEX   0-based
//   Vitest      VITEST_POOL_ID        1-based (forks pool)
//
// Absent both — a single-worker run, or a direct `node` invocation — the index
// is 0 and the port is the base, byte-identical to every run before this.
const WORKER_INDEX = (() => {
  const pw = process.env.TEST_PARALLEL_INDEX;
  if (pw !== undefined && pw !== "") return Number(pw) || 0;
  const vi = process.env.VITEST_POOL_ID;
  if (vi !== undefined && vi !== "") return Math.max(0, (Number(vi) || 1) - 1);
  return 0;
})();

export const PORT_BASE = Number(process.env.BENCH_PORT ?? 8002);
export const PORT = PORT_BASE + WORKER_INDEX;
export const BASE_URL = `http://localhost:${PORT}`;
// Repo-relative: harness.ts lives at grader/lib/, the golden
// solution at task/backgammon/golden/. ESM, so derive from import.meta.url.
const DEFAULT_TARGET_DIR = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../../task/backgammon/golden",
);

export const TARGET_DIR = process.env.BENCH_TARGET
  ? path.resolve(process.env.BENCH_TARGET)
  : DEFAULT_TARGET_DIR;

// Resolution lives in `lib/entrypoint.mjs` so the control plane's play server
// can spawn a build exactly the way the gates do — see that file's header.
// Imported as well as re-exported: a bare `export … from` publishes the name to
// importers without binding it in THIS module's scope, and `startServer` below
// calls it.
import { resolveEntrypoint, resolveStartCommand } from "./entrypoint.mjs";

export { resolveEntrypoint, resolveStartCommand };

// ── ONE BROKEN MODULE MUST NOT ABORT THE OTHER'S GATES ──────────────────────
//
// Both modules used to be imported in ONE unguarded `Promise.all`, so an
// import-time fault in `ai.ts` rejected the whole load. A file that calls this
// at module top level (`backend/gates-09-12.test.ts:32`) then recorded no gate
// at all, and its ENGINE gates went `not_run` — the engine grade failing for an
// AI fault the model was never asked to fix.
//
// So the engine loads on its own, UNGUARDED: `game.ts` is the half those gates
// judge, and a broken engine rejecting the whole load IS a correct engine-grade
// failure. The AI loads beside it in a GUARD: a broken `ai.ts` yields
// `ai = null`, the engine gates still run, and an AI gate that touches `ai.*`
// fails at the AI grade with its own TypeError. No `HARNESS INFRA` prefix — a
// null `ai` is the signal, not an infrastructure abort.
export async function loadEngine(): Promise<{ game: any; ai: any }> {
  const gameUrl = pathToFileURL(path.join(TARGET_DIR, "src/game.ts")).href;
  const aiUrl = pathToFileURL(path.join(TARGET_DIR, "src/ai.ts")).href;
  const game = await import(gameUrl);
  let ai: any = null;
  try {
    ai = await import(aiUrl);
  } catch {
    // A broken AI is not a broken engine: leave it null, let the AI gates fail.
  }
  return { game, ai };
}

/**
 * Free the port, deciding what a foreign listener MEANS by where this runs.
 *
 * ── TWO PLACES, TWO ANSWERS ────────────────────────────────────────────────
 *
 * The split keys on the ONE existing container signal, `BENCH_TARGET ===
 * "/candidate"` (image-baked at images/grader/Dockerfile:33) — read at call
 * time, never at module load, so it is whatever the run's own environment says.
 *
 * INSIDE THE GRADING CONTAINER there is nobody else. Every process there belongs
 * to this grading run, so "SIGKILL whoever holds the port" is both complete and
 * harmless — the two properties that could not hold at the same time on a
 * shared machine. And it is still NEEDED: the container's runners execute
 * SEQUENTIALLY and share its port namespace, so a runner that dies without
 * tearing down its server leaves the port held and the NEXT runner cannot bind.
 * Measured: gates-09-12 crashed mid-file and frontend then failed with "8002 is
 * already used".
 *
 * ON THE HOST it was indefensible: it `lsof`ed the port and SIGKILLed every pid
 * it found, ours or not — the operator's editor, an unrelated dev server, the
 * game they were playing (it killed a dev-tools service on :8720). A grader
 * must never kill a process it did not start. So on the host a held port is a
 * LOUD HARNESS INFRA failure naming the port and the pids — the backend runner
 * reroutes that marker to a grader-infra abort, not a gate failure, because it
 * is the grader's environment that is wrong, never the candidate's build.
 *
 * The ownership registry under `runs/servers/` that once made the host case
 * discriminate is gone: the host no longer kills at all, so it has nothing to
 * discriminate.
 */
export async function freePort(port = PORT): Promise<void> {
  let stdout = "";
  try {
    ({ stdout } = await execFileAsync("lsof", ["-nP", `-iTCP:${port}`, "-sTCP:LISTEN", "-t"]));
  } catch {
    // lsof exits nonzero when nothing holds the port. That is the goal state.
    return;
  }

  // Who holds it, for the host's message below.
  const pids: number[] = [];
  for (const raw of String(stdout).split(/\s+/)) {
    const pid = Number(raw.trim());
    if (!Number.isInteger(pid) || pid <= 0 || pid === process.pid) continue;
    pids.push(pid);
  }
  if (pids.length === 0) return;

  // THE HOST: a listener we did not start is the operator's process, not ours
  // to kill. Fails as harness infrastructure so the run stops with a plain
  // instruction instead of silently taking a service down.
  if (process.env.BENCH_TARGET !== "/candidate") {
    throw new Error(
      `${HARNESS_INFRA}: BENCH_PORT ${port} is held by a foreign process (pid ${pids.join(", ")}) — this grader will not kill a process it did not start. Free the port, then re-run.`,
    );
  }

  // THE CONTAINER: unchanged kill, as it has always been.
  for (const raw of String(stdout).split(/\s+/)) {
    const pid = Number(raw.trim());
    if (!Number.isInteger(pid) || pid <= 0 || pid === process.pid) continue;
    try {
      process.kill(pid, "SIGKILL");
    } catch {
      // Already gone.
    }
  }
}

export interface ServerHandle {
  proc: ChildProcess;
  baseUrl: string;
  stdout?: string;
  stderr?: string;
  /** The writable checkout this server runs from (freshCheckout), removed on stop. */
  checkout?: string;
}

/**
 * A FRESH, WRITABLE COPY of the candidate for one server to run from.
 *
 * The candidate is mounted read-only (harness/grader_run.py), which no
 * deployment an app is written for looks like. An app that keeps a file of its
 * own — a perfectly ordinary design — worked in the model's container and died
 * here on EROFS, and every later gate reported a failure the model could not
 * see (run 1790183923, attempt 3: 44 gates). Each server now boots from its own
 * copy: writes succeed, and nothing written survives into the next server, so
 * every boot is the clean checkout the feedback promises. The mount stays
 * read-only: grading never changes the model's tree.
 */
export function freshCheckout(): string {
  let dir: string;
  try {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "candidate-"));
  } catch (error) {
    throw new Error(
      `${HARNESS_INFRA}: could not make a fresh checkout (temp dir): ${(error as Error).message}`,
    );
  }
  try {
    fs.cpSync(TARGET_DIR, dir, { recursive: true });
  } catch (error) {
    throw new Error(
      `${HARNESS_INFRA}: could not copy the candidate into a fresh checkout: ${(error as Error).message}`,
    );
  }
  return dir;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function attachOutput(
  proc: ChildProcessWithoutNullStreams,
  handle: ServerHandle,
): void {
  proc.stdout.setEncoding("utf8");
  proc.stderr.setEncoding("utf8");

  proc.stdout.on("data", (chunk: string) => {
    handle.stdout = `${handle.stdout ?? ""}${chunk}`;
  });
  proc.stderr.on("data", (chunk: string) => {
    handle.stderr = `${handle.stderr ?? ""}${chunk}`;
  });
}

function normalizePath(pathname: string): string {
  return pathname.startsWith("/") ? pathname : `/${pathname}`;
}

function waitForExit(proc: ChildProcess, timeoutMs: number): Promise<boolean> {
  if (proc.exitCode !== null) {
    return Promise.resolve(true);
  }

  return new Promise((resolve) => {
    const onDone = () => {
      cleanup();
      resolve(true);
    };
    const timeout = setTimeout(() => {
      cleanup();
      resolve(proc.exitCode !== null);
    }, timeoutMs);
    const cleanup = () => {
      clearTimeout(timeout);
      proc.off("exit", onDone);
      proc.off("close", onDone);
    };

    proc.once("exit", onDone);
    proc.once("close", onDone);
  });
}

/**
 * Resolve the artifact's start command for a boot, marking a build that
 * declares no entrypoint as a SERVER-NOT-UP fault rather than letting the
 * resolver's raw error reach the model as the calling gate's own line.
 */
export function resolveBootCommand(
  targetDir: string,
): { entrypoint: string; flags: string[] } {
  try {
    return resolveStartCommand(targetDir);
  } catch (error) {
    throw new Error(
      `${SERVER_NOT_UP}: no server entrypoint was declared\n${(error as Error).message}`,
    );
  }
}

/**
 * `node --import` of the seeded Math.random (lib/seed-random.mjs), put in front
 * of every start of the build's server: the same code always grades the same.
 */
export const SEED_RANDOM = ["--import", new URL("./seed-random.mjs", import.meta.url).href];

/** What a server says when something else holds its port. */
const portTaken = /EADDRINUSE|address already in use|port \d+ is (?:already )?(?:in use|taken)/i;

/** Whether a server could listen on `port` now, on every address as a build's own does. */
function canListen(port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const probe = net.createServer();
    probe.once("error", () => resolve(false));
    probe.listen(port, () => probe.close(() => resolve(true)));
  });
}

// A PORT STILL HELD IS OURS TO WAIT FOR, NEVER THE BUILD'S FAULT. The server before this one,
// or a browser's own connection, can hold the port for a moment after it is let go: run
// 1798235249's whole-game check was skipped because its second play's server met "Port 40710
// is already in use", and a planted row was told "your server never came up: it exited with
// code 1" (12-25). A server that says so is started again once the port can be listened on.
// One that says it of a free port, time after time, is telling its own fault.
export async function startServer(opts?: {
  debug?: boolean;
  env?: Record<string, string>;
}): Promise<ServerHandle> {
  for (let left = 3; ; left--) {
    try {
      return await startServerOnce(opts);
    } catch (error) {
      const text = String((error as Error)?.message ?? error);
      if (left === 0 || !text.startsWith(SERVER_NOT_UP) || !portTaken.test(text)) throw error;
      const until = Date.now() + 10_000;
      while (Date.now() < until && !(await canListen(PORT))) await sleep(200);
    }
  }
}

async function startServerOnce(opts?: {
  debug?: boolean;
  env?: Record<string, string>;
}): Promise<ServerHandle> {
  // The artifact's OWN start command, flags included. See `lib/entrypoint.mjs`
  // for why discarding them made grading depend on the operator's host Node.
  const checkout = freshCheckout();
  const { entrypoint, flags } = resolveBootCommand(checkout);
  const proc = spawn("node", [...SEED_RANDOM, ...flags, entrypoint], {
    cwd: checkout,
    env: {
      ...process.env,
      // Authoritative: the harness assigns the port, never the operator's
      // shell. Unset `BENCH_PORT` and this is 8002, as it has always been.
      PORT: String(PORT),
      DEBUG_API: opts?.debug === false ? "" : "1",
      ...(opts?.env ?? {}),
    },
    stdio: ["ignore", "pipe", "pipe"],
  });

  const handle: ServerHandle = {
    proc,
    baseUrl: BASE_URL,
    stdout: "",
    stderr: "",
    checkout,
  };
  attachOutput(proc as ChildProcessWithoutNullStreams, handle);

  let spawnError: Error | null = null;
  proc.once("error", (err) => {
    spawnError = err;
    handle.stderr = `${handle.stderr ?? ""}${String(err)}\n`;
  });

  const deadline = Date.now() + 6_000;
  while (Date.now() < deadline) {
    if (spawnError) {
      throw new Error(
        `${HARNESS_INFRA}: could not start the server process: ${spawnError.message}\nstderr:\n${handle.stderr ?? ""}`,
      );
    }
    if (proc.exitCode !== null) {
      throw new Error(
        `${SERVER_NOT_UP}: it exited with code ${proc.exitCode} before it became healthy\nstderr:\n${handle.stderr ?? ""}`,
      );
    }

    try {
      const res = await fetch(`${BASE_URL}/health`, {
        // Never reuse a pooled connection between boots (see `api()`).
        headers: { "Connection": "close" },
        signal: AbortSignal.timeout(500),
      });
      if (res.status === 200) {
        return handle;
      }
    } catch {
      // Retry until timeout.
    }

    await sleep(100);
  }

  await stopServer(handle);
  const stderr = (handle.stderr ?? "").trim() || "<empty>";
  throw new Error(
    `${SERVER_NOT_UP}: no /health came up within 6000ms\nstderr:\n${stderr}`,
  );
}

export async function stopServer(h: ServerHandle): Promise<void> {
  try {
    await stopProcess(h);
  } finally {
    if (h.checkout) fs.rmSync(h.checkout, { recursive: true, force: true });
  }
}

async function stopProcess(h: ServerHandle): Promise<void> {
  const proc = h.proc;
  if (!proc) {
    return;
  }

  if (proc.exitCode !== null) {
    return;
  }

  try {
    proc.kill("SIGTERM");
  } catch {
    // Best-effort shutdown.
  }

  const exitedAfterTerm = await waitForExit(proc, 1_500);
  if (exitedAfterTerm || proc.exitCode !== null) {
    return;
  }

  try {
    proc.kill("SIGKILL");
  } catch {
    // Best-effort shutdown.
  }

  await waitForExit(proc, 1_500);
}

export async function api(pathname: string, body?: any): Promise<any> {
  let response: Response;
  try {
    response = await fetch(`${BASE_URL}${normalizePath(pathname)}`, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        // A FRESH CONNECTION PER REQUEST. Node's `fetch` (undici) pools
        // keep-alive connections, so a request issued right after a server was
        // SIGTERM/SIGKILLed could be written into a pooled half-open socket and
        // hang until the 30s abort fired — a stall on a server that answers
        // /health. `Connection: close` asks for a new connection each time; the
        // candidate's `http` server honours it, and responses are unchanged.
        "Connection": "close",
      },
      body: JSON.stringify(body ?? {}),
      signal: AbortSignal.timeout(30_000),
    });
  } catch (error) {
    // A timeout is the request hanging, not the connection failing: it is a
    // stall and reaches the model as harness infrastructure, unchanged.
    const name = (error as Error)?.name;
    if (name === "TimeoutError" || name === "AbortError") {
      throw error;
    }
    throw new Error(
      `${NO_ANSWER}: POST ${normalizePath(pathname)} — ${(error as Error).message}`,
    );
  }

  // A non-2xx is never a success: surface it (status + the server's error
  // detail) instead of letting an error body pass as a parsed response.
  // The body is read exactly once — as text — then parsed from that text,
  // because a Response body cannot be consumed twice.
  const text = await response.text();
  if (!response.ok) {
    let detail = text.trim();
    try {
      const parsed = JSON.parse(text);
      if (parsed && typeof parsed.error === "string" && parsed.error.trim()) {
        detail = parsed.error.trim();
      }
    } catch {
      // Non-JSON error body — keep the raw text as the detail.
    }
    throw new Error(
      `HTTP ${response.status} from POST ${normalizePath(pathname)}: ${detail || "<empty body>"}`,
    );
  }
  return JSON.parse(text);
}

export async function getState(): Promise<any> {
  return api("/api/state");
}

// ── A SETUP THAT DID NOT TAKE IS NOT THE BEHAVIOUR UNDER TEST ────────────────
//
// Most gates reach their situation through the candidate's own debug endpoint
// and then judge player behaviour. When the endpoint refused or dropped part of
// the setup, the gate failed anyway — and the model was told the PLAYER story
// ("I picked the hard computer, refreshed the page…") about a thing that never
// happened (run 1790183923: the endpoint rejected every partial body). So the
// setup is checked against what the endpoint echoes BEFORE the behaviour is
// judged, and a setup that did not take fails with this marker. The harness
// routes a marked failure to a true line about the debug endpoint
// (harness/adapters/challenge/feedback.py SETUP_REFUSED), never the gate's own.
//
// ONLY THE FIELDS THAT DEFINE THE POSITION ARE COMPARED (SETUP_CHECKED below).
// The echo is not the state: a correct build may recompute a derived field on
// the way back, and refusing the setup for that told the model its position had
// not taken when the position — the part the gate goes on to judge — had. The
// fields a gate writes to place pieces are the ones this checks; the rest of
// the body is the build's to derive or to display.
export const SETUP_REFUSED = "SETUP REFUSED";

// A PRESS OF ROLL THAT ROLLED NOTHING (WO-LI-HIDDEN-FREEZE-SWEEP). The roll helper
// used to wait for the /api/roll a press makes and, finding none, carry on as if
// all were well — so "I pressed Roll and nothing happened" reached the model as
// whatever the gate checked next ("my dice didn't render", "my turn ends by
// itself"). A press that makes no roll fails with this marker, which
// harness/adapters/challenge/feedback.py tells as that, in the player's voice,
// whatever gate it happened in; it waits on F89, the gate that presses Roll on its
// own, so a Roll dead everywhere is told once.
export const ROLL_DEAD = "ROLL DEAD";

// A BOARD THAT NEVER HOLDS STILL (WO-LI-HIDDEN-FREEZE-SWEEP). Every check waits
// for the pieces to stop moving before it measures; when they never do, the throw
// used to be told as whatever the check measured next ("points aren't laid out in
// the right order"). It is told as what the player sees, in any gate
// (harness/adapters/challenge/feedback.py).
export const BOARD_RESTLESS = "BOARD RESTLESS";

// A CLICK THAT NEVER REACHED WHAT THE CHECK MEANT TO PRESS (WO-LI-CLICK-MISSED).
// `playerClick` throws this from any gate when the thing it was told to click
// could not take a click at all: either it was still moving (its centre never
// held still through 20 tries), or it stood still and every part of it was
// covered by something else drawn over it. It names the thing (piece, hint,
// button and its label) and the cause, and is told as that, in the player's
// voice, whatever the gate measured next (harness/adapters/challenge/feedback.py).
export const CLICK_MISSED = "CLICK MISSED";

export const SERVER_NOT_UP = "SERVER NOT UP";

export const HARNESS_INFRA = "HARNESS INFRA";

// A CALL THAT GOT NO ANSWER AT ALL. `api()` marks a fetch that never reached a
// response — connection refused, socket reset, DNS failure — with this and the
// call's method and path, so it is told as what an integrating team saw ("nothing
// answered") instead of falling through to the check's own line. A timeout is a
// hang/stall, not a failed connection, and keeps its own error for the infra
// path. Read by feedback.py's `no_answer_line`.
export const NO_ANSWER = "NO ANSWER";

// A MOVE A CHECK PLAYED TO REACH ITS POSITION, THAT DID NOT TAKE. Since checks play to
// their positions instead of loading them (class C08, 2026-11-26), a scripted move the
// build refuses leaves the check judging a turn that never happened: run 1795614488
// a3's server listed only the bear-off for a 1 with a piece on 3, so G39's 3->2 did
// not take, End Turn was refused, and the computer was told it "moved 0 pips" of a
// turn it never had. Every move a check plays to set up its position goes through
// `playMove`, which confirms it took (the board changed, or a die was spent) and
// otherwise throws this marker. Read by feedback.py's `move_refused_line`.
export const MOVE_REFUSED = "MOVE REFUSED";

/** Plays one move through the server and confirms it took; throws MOVE_REFUSED if not. */
export async function playMove(m: { from: number; to: number; die: number }): Promise<any> {
  const before = await getState();
  const after = await api("/api/move", { from: m.from, to: m.to, die: m.die });
  if (!moveTook(before, after)) {
    throw new Error(`${MOVE_REFUSED}: ${m.from}->${m.to} with the ${m.die} [position: ${describePosition(before)}]`);
  }
  return after;
}

/**
 * The position a refused move was played in, as an integrating team reads it: where each
 * side's checkers stand (white from 24 down, black from 1 up, every point with its count:
 * "2 white checkers on 13 and 1 on 8" — a lone checker unnumbered read as two in proof run
 * 1796742583),
 * the bar and borne off when not empty, the dice left, and the moves the server listed.
 * Proof run 1796155153 (2026-12-01) heard "They played 3->2 with the 1 … a legal move in
 * that position" three rounds and never found it: the line named a move, not the position.
 * Read by feedback.py's `move_refused_line` from the `[position: …]` marker.
 */
export function describePosition(s: any): string {
  const pts: number[] = Array.isArray(s?.points) ? s.points : [];
  const on = (white: boolean): string[] => {
    const at: { point: number; count: number }[] = [];
    for (let i = 1; i <= 24; i++) {
      const v = Number(pts[i] ?? 0);
      if (white ? v > 0 : v < 0) at.push({ point: i, count: Math.abs(v) });
    }
    const colour = white ? "white" : "black";
    const ordered = white ? at.reverse() : at;
    if (ordered.length === 0) return [`no ${colour} checkers`];
    return ordered.map((x, idx) =>
      idx === 0
        ? `${x.count} ${colour} ${x.count === 1 ? "checker" : "checkers"} on ${x.point}`
        : `${x.count} on ${x.point}`,
    );
  };
  const list = (xs: string[]) =>
    xs.length > 1 ? `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}` : (xs[0] ?? "nowhere");
  const parts = [list(on(true)), list(on(false))];
  const bar = s?.bar ?? {};
  const off = s?.off ?? {};
  if (bar.white || bar.black) parts.push(`on the bar white ${bar.white ?? 0}, black ${bar.black ?? 0}`);
  if (off.white || off.black) parts.push(`borne off white ${off.white ?? 0}, black ${off.black ?? 0}`);
  const dice = Array.isArray(s?.remainingDice) ? s.remainingDice : [];
  parts.push(`dice left ${dice.length ? dice.join(", ") : "none"}`);
  const where = (n: number, isFrom: boolean) => (isFrom && n === 0 ? "bar" : !isFrom && (n === 25 || n === 0) ? "off" : String(n));
  if (Array.isArray(s?.legalMoves)) {
    const legal = s.legalMoves as { from: number; to: number; die: number }[];
    const shown = legal.slice(0, 8).map((x) => `${where(x.from, true)}->${where(x.to, false)} with the ${x.die}`);
    parts.push(
      legal.length === 0
        ? "your server's legalMoves listed nothing"
        : `your server's legalMoves listed ${legal.length > 8 ? `${legal.length}, among them` : "only"} ${list(shown)}`,
    );
  }
  return parts.join("; ").replace(/[[\]]/g, "");
}

/**
 * The side that is to play, and its dice, in one house form:
 *
 *   toPlay("black", [2, 5]) → "black to play a 2 and 5"
 *   toPlay("white", [3])    → "white to play a 3"
 *   toPlay("black", [4, 4]) → "black to play a 4 and 4"
 *
 * The article is "a" before the first die only (never "an", even before 8), and the dice
 * join with " and " in the order given; doubles read "a 4 and 4" the same way.
 */
export function toPlay(side: "white" | "black", dice: readonly number[]): string {
  return `${side} to play a ${dice.join(" and ")}`;
}

type ListedMove = { from: number; to: number; die: number };

/** A move as a told line names it: "13 to 11 with the 2"; 0 is the bar and 25 is off, never points. */
export function moveInWords(m: ListedMove): string {
  return `${m.from === 0 ? "bar" : m.from} to ${m.to === 25 ? "off" : m.to} with the ${m.die}`;
}

/** Moves in words, each once, or "no move at all". */
export function movesInWords(moves: readonly ListedMove[]): string {
  const words = [...new Set(moves.map(moveInWords))];
  return words.length === 0 ? "no move at all" : words.length === 1 ? words[0] : `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;
}

/** One full turn in the order it is played: "6 to 2 with the 4, then 2 to off with the 6". */
export function turnInWords(moves: readonly ListedMove[]): string {
  return moves.length === 0 ? "no move at all" : moves.map(moveInWords).join(", then ");
}

/** A position as a told line gives it: where the checkers stand, then whose turn and the roll. */
export function sceneInWords(s: { points: number[]; bar?: any; off?: any }, side: "white" | "black", dice: readonly number[]): string {
  return `with ${describePosition({ points: s.points, bar: s.bar, off: s.off }).replace(/; dice left none$/, "")}, and ${toPlay(side, dice)}`;
}

/**
 * A message that has the winner turning the double down, or losing. Run 1798158425's
 * server, when the computer passed: "White declines the double and loses." of a game
 * white had just won. Only a side named right before its verb counts, so "You win by a
 * declined double" says nothing wrong.
 */
export function winnerSaidToDecline(message: unknown, winner: "white" | "black"): boolean {
  const side = winner === "white" ? "white|you|the player|player" : "black|the computer|computer|ai";
  return new RegExp(`\\b(?:${side})\\s+(?:has\\s+|have\\s+)?(?:declin(?:e|es|ed)|pass(?:es|ed)?|drop(?:s|ped)?|refus(?:e|es|ed)|loses?|lost|conced(?:e|es|ed))\\b`, "i").test(String(message ?? ""));
}

/** A move the server's own list leaves out: what is missing, how many it does list, the position. */
export function leavesOut(state: any, missing: string): string {
  const n = Array.isArray(state?.legalMoves) ? state.legalMoves.length : 0;
  const has = n === 0 ? "your server lists no move at all" : `your server lists ${n} ${n === 1 ? "move" : "moves"} and leaves out ${missing}`;
  return `${has} — ${sceneInWords(state, "white", state?.remainingDice ?? [])}`;
}

/** Whether a move changed the game: the board moved, or a die was spent. */
export function moveTook(before: any, after: any): boolean {
  const left = (s: any) => (Array.isArray(s?.remainingDice) ? s.remainingDice.length : null);
  const board = (s: any) => JSON.stringify([s?.points, s?.bar, s?.off]);
  const b = left(before);
  const a = left(after);
  return board(after) !== board(before) || (a !== null && b !== null && a < b);
}

// What a setup is judged on: the fields that DEFINE the position. Everything
// else in a written body is the build's to derive or to display, so an echo
// that recomputes it is not a setup that did not take.
//
//   compared      points, bar, off, turn, phase, dice, remainingDice, cube,
//                 difficulty, score — the pieces on the board, whose turn and
//                 phase it is, the dice in hand, the cube, the difficulty and
//                 the match score a check seeds.
//   derived       pip, legalMoves, canDouble, turnOver, pointsWon — a correct
//                 build recomputes these from the position, so a differing (or
//                 missing) echo value never refuses the setup.
//   display       message — text the app may rewrite as the state changes.
//   not compared  winner, winType, doubleOfferedBy — defining fields, but no
//                 check reads them back after seeding (verified), so per ruling
//                 they stay out of the comparison rather than risk refusing a
//                 setup over a field the gate never asks about again.
const SETUP_CHECKED = new Set([
  "points",
  "bar",
  "off",
  "turn",
  "phase",
  "dice",
  "remainingDice",
  "cube",
  "difficulty",
  "score",
]);

function sameValue(a: unknown, b: unknown): boolean {
  if (Array.isArray(a) || Array.isArray(b)) {
    return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v, i) => sameValue(v, b[i]));
  }
  if (a && b && typeof a === "object" && typeof b === "object") {
    const ka = Object.keys(a as object);
    return ka.length === Object.keys(b as object).length &&
      ka.every((k) => sameValue((a as any)[k], (b as any)[k]));
  }
  return a === b;
}

/** The defining fields of `sent` that the echo does not carry back unchanged. */
export function setupNotTaken(sent: Record<string, any>, echo: unknown): string[] {
  const defining = Object.keys(sent).filter((k) => SETUP_CHECKED.has(k));
  if (!echo || typeof echo !== "object") return defining;
  return defining.filter((k) => !sameValue(sent[k], (echo as any)[k]));
}

export function assertSetupTook(sent: Record<string, any>, echo: unknown): void {
  const missed = setupNotTaken(sent, echo);
  if (missed.length) {
    // What was SENT travels with what did not take: "a position" and "just
    // difficulty" are different requests, and a candidate that tested the one
    // it was told about found it working (run 1790191629: the gate sent only
    // {difficulty}, the model was told "a position", sent a full board, and
    // saw it take). Only the DEFINING fields are named: the rest of the body
    // is derived or display text, never something the setup could fail to take.
    // And the app's own error text, when it answered with one: it is what the
    // integrating team would have in front of them.
    const said = echo && typeof (echo as any).error === "string" ? ` [error: ${(echo as any).error}]` : "";
    const sentDefining = Object.keys(sent).filter((k) => SETUP_CHECKED.has(k)).join(", ");
    throw new Error(
      `${SETUP_REFUSED}: /api/debug/state did not take ${missed.join(", ")} (sent ${sentDefining})${said}`,
    );
  }
}

export async function debugSetState(partial: Record<string, any>): Promise<any> {
  let echo: any;
  try {
    echo = await api("/api/debug/state", partial);
  } catch (error) {
    throw new Error(`${SETUP_REFUSED}: /api/debug/state answered ${String((error as Error).message).split("\n")[0]}`);
  }
  assertSetupTook(partial, echo);
  return echo;
}

/**
 * An ordinary turn from the opening position: a FRESH game first, then the seeded
 * position. Tests share one server, and a build can keep state from an earlier test
 * that the debug seam never resets (run 1791304274: after the doubles hunt, G23's
 * roll left no legal move and the player was told "no checker I could pick up").
 * `extra` carries the fields a test sets on top (difficulty, ...).
 */
export async function ordinaryTurn(extra: Record<string, any> = {}): Promise<any> {
  await api("/api/new", {});
  return debugSetState(makeState({ points: openingPoints(), turn: "white", phase: "roll", ...extra }));
}

export async function debugRoll(dice: number[]): Promise<any> {
  return api("/api/debug/roll", { dice });
}

/**
 * The player holding `dice` in a position, the way a player comes to hold them:
 * seeded at the player's roll, then dealt by the build's own roll — never seeded
 * straight into the move phase, whose dice arrive in the check's order and not
 * the build's (frontend/fixtures.ts seedRolled, run 1794497751 round 4).
 */
export async function seedRolled(partial: Record<string, any>, dice: number[]): Promise<any> {
  await debugSetState({ ...partial, turn: "white", phase: "roll", dice: [], remainingDice: [] });
  await debugRoll(dice);
  const before = await getState().catch(() => null);
  const rolled = await api("/api/roll", {});
  assertRollTook(dice, rolled, before);
  return rolled;
}

/** A sorted copy of `xs` when every entry is a finite number, else null. */
function sortedNumbers(xs: unknown): number[] | null {
  if (!Array.isArray(xs)) return null;
  if (!xs.every((v) => typeof v === "number" && Number.isFinite(v))) return null;
  return [...(xs as number[])].sort((a, b) => a - b);
}

// THE ROLL QUEUE HAS NO ECHO. /api/debug/roll answers without a queue field, so a
// build that ignores the queue turned every dice-forced check into a coin flip
// reported as a verdict (WO-GATE-WALL-FLUKES: G31 flipped 16 times on server code
// that never changed). The forced dice are checked where they surface — in the
// answer to the /api/roll that consumed them, never in a later read of the state,
// which a no-move roll has already handed to the computer. A roll that did not use
// them fails with the SETUP REFUSED marker, which feedback.py tells in the team's
// voice. Compared as sorted lists: normal rolls come back sorted, opening rolls as
// [player, computer]; who won is the check's own question.
/** Which moment a refused roll was for, from the pre-roll state. */
function rollMoment(before?: unknown): string | null {
  const b = before as { phase?: unknown; turn?: unknown } | null | undefined;
  if (!b) return null;
  if (b.phase === "openingRoll") return "opening";
  if (b.turn === "black" && b.phase === "roll") return "computer";
  if (b.turn === "white" && b.phase === "roll") return "white";
  return null;
}

/** Where black's checkers stand — points, bar, off — as one comparable string. */
function blackCheckers(state: unknown): string | null {
  const s = state as { points?: unknown; bar?: { black?: unknown }; off?: { black?: unknown } } | null | undefined;
  if (!s || !Array.isArray(s.points)) return null;
  return JSON.stringify([s.points.map((v) => (typeof v === "number" && v < 0 ? v : 0)), s.bar?.black ?? null, s.off?.black ?? null]);
}

export function assertRollTook(sent: number[], answer: unknown, before?: unknown): void {
  // A roll asked for while dice are still down to play is rightly refused: the
  // turn before it never ended, and the queue was never reached. That is the
  // check's own setup, waiting on the checks that own a played move and the turn
  // ending — never "your debug endpoint didn't take the dice" (planted row
  // SERVER-PAIRS-MOVES-REFUSED, 12-23: a server refusing every move was told its
  // queued 3-1 came up as the 4-5 still waiting to be played).
  const b = before as { phase?: unknown; turn?: unknown; remainingDice?: unknown } | null | undefined;
  if (b?.phase === "move") {
    throw new Error(
      `[setup] [needs: G13 G23 G31 F92] the roll was asked for in the middle of ${b.turn === "black" ? "the computer's" : "the player's"} turn, with ${JSON.stringify(b.remainingDice ?? [])} still to play`,
    );
  }
  const moment = rollMoment(before);
  const momentSuffix = moment ? ` [moment: ${moment}]` : "";
  // Once the computer has played any part of a turn inside the roll's own call,
  // the answer's dice are the computer's, not the roll's: no evidence about the
  // queue either way, like an answer that carries none (below). What the roll
  // should have led to is the check's own question. Two ways to see it:
  // - the answer shows the computer to move (run 1795181750 a11: it won a queued
  //   1-2 opening and rolled fresh dice inside /api/roll);
  // - its checkers moved since just before the roll (run 1795203830 a14: it won
  //   the 1-2 opening, re-rolled, played its whole turn and handed back inside
  //   the same call — the answer showed the player's turn and the computer's 5-2).
  // Both were told "your debug endpoint didn't take the dice" of a queue the build
  // had used; the fault is the computer's opening move (G31.numbers, F88.numbers).
  if ((answer as { turn?: unknown } | null | undefined)?.turn === "black") return;
  const blackBefore = blackCheckers(before);
  if (blackBefore !== null && blackBefore !== blackCheckers(answer)) return;
  const rolled = (answer as { dice?: unknown } | null | undefined)?.dice;
  const want = sortedNumbers(sent);
  const got = sortedNumbers(rolled);
  // An answer that carries no dice can't be checked: a build that hands a no-move
  // roll, or an opening the computer won, straight on may clear them before it
  // answers (run 1791204055's cp-02; snapshot 1791210678406). Only dice seen, and
  // different, are a refusal; a queue ignored without a trace is the pre-gate's
  // REQ-DEBUG/debug.roll finding, told before any of these.
  if (got === null && Array.isArray(rolled) && rolled.length > 0) {
    // Dice that are not a flat list of numbers ([[6, 5], 1]: the whole queued entry
    // taken as one die) are dice SEEN and wrong, not an answer with none: passing
    // them let every check riding on this roll tell the player their pieces showed
    // no moves, when the roll the check set up never gave them the dice (run
    // 1791304274: F03, F04, F45, F58, F60 and the pre-gate's hint check).
    throw new Error(`${SETUP_REFUSED}: /api/debug/roll did not take dice (sent ${sent.join(", ")}) [rolled ${JSON.stringify(rolled)}]${momentSuffix}`);
  }
  if (got === null || got.length === 0) return;
  const double = want !== null && want.length === 2 && want[0] === want[1];
  // A double may come back as its two dice or as the four moves it gives.
  const same =
    want !== null &&
    ((want.length === got.length && want.every((v, i) => v === got[i])) ||
      (double && got.length === 4 && got.every((v) => v === want[0])));
  if (!same) {
    throw new Error(`${SETUP_REFUSED}: /api/debug/roll did not take dice (sent ${sent.join(", ")}) [rolled ${got.join(", ")}]${momentSuffix}`);
  }
}

/** Queue `dice`, roll through the API, and prove that roll used them; returns the roll's answer. */
export async function debugRollVerified(dice: number[]): Promise<any> {
  await debugRoll(dice);
  const before = await getState().catch(() => null);
  const state = await api("/api/roll", {});
  assertRollTook(dice, state, before);
  return state;
}

/**
 * A request the way a person makes one: it answers, or it is given up on after
 * `seconds` and said so. Never left to the test's own timer, whose error names
 * nothing a line can tell: a server that never finished a response killed the
 * check silently and the run stopped with a GRADER ALARM (two-round pairs test,
 * 12-23: the page fallback and the unknown-route 404 each left unanswered).
 * `heard` is what came back, in words a told line can carry.
 */
export async function answerWithin(
  url: string,
  init: { method?: string; headers?: Record<string, string>; body?: string } = {},
  seconds = 5,
): Promise<{ status: number | null; contentType: string; text: string; heard: string }> {
  try {
    const res = await fetch(url, {
      ...init,
      // Never reuse a pooled connection between boots (see `api()`).
      headers: { "Connection": "close", ...(init.headers ?? {}) },
      signal: AbortSignal.timeout(seconds * 1000),
    });
    const text = await res.text();
    const contentType = res.headers.get("content-type") || "";
    return { status: res.status, contentType, text, heard: `answered status ${res.status} with body ${JSON.stringify(text.slice(0, 120))}` };
  } catch {
    return { status: null, contentType: "", text: "", heard: `never answered within ${seconds} seconds` };
  }
}

export async function health(): Promise<Response> {
  return fetch(`${BASE_URL}/health`, {
    // Never reuse a pooled connection between boots (see `api()`).
    headers: { "Connection": "close" },
    signal: AbortSignal.timeout(30_000),
  });
}

export function emptyPoints(): number[] {
  return new Array(26).fill(0);
}

// The standard opening arrangement, written out here rather than read from the
// candidate's engine: a check that needs an ordinary turn from the opening
// position sets it up through the debug seam, because a new game now starts
// with the opening roll (G31), which is not what those checks are about.
export function openingPoints(): number[] {
  const points = emptyPoints();
  points[24] = 2;
  points[13] = 5;
  points[8] = 3;
  points[6] = 5;
  points[1] = -2;
  points[12] = -5;
  points[17] = -3;
  points[19] = -5;
  return points;
}

export function makeState(partial: Record<string, any>): Record<string, any> {
  const base = {
    points: emptyPoints(),
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "move",
    dice: [] as number[],
    remainingDice: [] as number[],
    cube: { value: 1, owner: null as "white" | "black" | null },
    difficulty: "medium",
    score: { white: 0, black: 0 },
    winner: null as "white" | "black" | null,
    winType: null as "single" | "gammon" | "backgammon" | null,
    pointsWon: 0,
    doubleOfferedBy: null as "white" | "black" | null,
    message: "",
    // A position starts mid-turn. Without this the debug route keeps the previous
    // test's turnOver (G28 sets it true), so G32 read "the game just stopped".
    turnOver: false,
  };

  return {
    ...base,
    ...partial,
    points: Array.isArray(partial.points) ? [...partial.points] : base.points,
    bar: { ...base.bar, ...(partial.bar ?? {}) },
    off: { ...base.off, ...(partial.off ?? {}) },
    dice: Array.isArray(partial.dice) ? [...partial.dice] : base.dice,
    remainingDice: Array.isArray(partial.remainingDice)
      ? [...partial.remainingDice]
      : base.remainingDice,
    cube: { ...base.cube, ...(partial.cube ?? {}) },
    score: { ...base.score, ...(partial.score ?? {}) },
  };
}
