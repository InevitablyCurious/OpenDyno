/*
 * egress-sidecar — port routing and the loop-kill SCAN GATE.
 *
 * The gate is the fix for run 1788883142: the scanner used to run on every
 * port, including the WO-25 ingress forward that carries the harness's own
 * opencode-serve reads. Once a loop kill is recorded in a session, opencode
 * replays that error out of its persisted message list on every poll, so the
 * sidecar forged a fresh marker each time and killed 62 healthy turns.
 *
 * These tests boot the real `listen`/`forward` against a stub upstream on
 * ephemeral ports and assert which ports write markers.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

process.env.BENCH_LOOP_KILL_MARKER_DIR ||= fs.mkdtempSync(
  path.join(os.tmpdir(), "bench-sidecar-markers-"),
);
const MARKER_DIR = process.env.BENCH_LOOP_KILL_MARKER_DIR;

const { createRequire } = await import("node:module");
const require = createRequire(import.meta.url);
const { upstreamOf, listen, variantTraffic, VARIANT_ROUTE_FILE } = require("./egress-sidecar.js");

// A stub upstream that answers every request with a body carrying the
// loop-kill signature — exactly what opencode's message list replays.
function stubUpstream(body) {
  return new Promise((resolve) => {
    const server = http.createServer((_req, res) => {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(body);
    });
    server.listen(0, "127.0.0.1", () => resolve(server));
  });
}

function get(port, headers = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request(
      { host: "127.0.0.1", port, path: "/session/ses_1/message", headers },
      (res) => {
        let out = "";
        res.on("data", (c) => (out += c));
        res.on("end", () => resolve(out));
      },
    );
    req.on("error", reject);
    req.end();
  });
}

const SIGNATURE_BODY = JSON.stringify({
  parts: [{ error: { type: "relay_loop_detected" } }],
});

async function markersAfterRequest({ scan, sessionId }) {
  for (const f of fs.readdirSync(MARKER_DIR)) fs.rmSync(path.join(MARKER_DIR, f));
  const upstream = await stubUpstream(SIGNATURE_BODY);
  const upPort = upstream.address().port;
  const proxy = await listen(0, {
    proto: "http",
    host: "127.0.0.1",
    port: upPort,
    ...(scan ? { scan: true } : {}),
  });
  try {
    const body = await get(
      proxy.address().port,
      sessionId ? { "x-session-id": sessionId } : {},
    );
    assert.equal(body, SIGNATURE_BODY, "the pipe must stay byte-transparent");
    // The marker write happens on the "data" event, which has already fired by
    // the time the response ends; one macrotask makes the fs write observable.
    await new Promise((r) => setImmediate(r));
    return fs.readdirSync(MARKER_DIR);
  } finally {
    proxy.close();
    upstream.close();
  }
}

test("(a) a scan:true port writes a session-keyed marker on the signature", async () => {
  const markers = await markersAfterRequest({ scan: true, sessionId: "ses_1" });
  assert.deepEqual(markers, ["loop-kill-ses_1.json"]);
  const payload = JSON.parse(
    fs.readFileSync(path.join(MARKER_DIR, "loop-kill-ses_1.json"), "utf8"),
  );
  assert.equal(payload.session_id, "ses_1");
  assert.equal(payload.signature, "relay_loop_detected");
});

test("(b) a port WITHOUT scan writes no marker, signature or not", async () => {
  // The regression: this is the ingress forward replaying a recorded loop kill.
  const markers = await markersAfterRequest({ scan: false, sessionId: null });
  assert.deepEqual(markers, [], "a non-model port must never forge a marker");
});

test("(c) a scanned port with no session header still cannot forge 'unknown'", async () => {
  // The sidecar may still write loop-kill-unknown.json here, but the harness
  // never honours it (see read_loop_kill_marker). What matters is that it is
  // never mistaken for a real session's marker.
  const markers = await markersAfterRequest({ scan: true, sessionId: null });
  assert.deepEqual(markers, ["loop-kill-unknown.json"]);
});

/** The sidecar's map as a run would get it, from a process of its own. */
async function mapWith(env) {
  const { execFileSync } = await import("node:child_process");
  return JSON.parse(
    execFileSync(process.execPath, ["-e", 'console.log(JSON.stringify(require("./egress-sidecar.js").UPSTREAMS));'], {
      cwd: path.dirname(new URL(import.meta.url).pathname),
      env: { ...process.env, BENCH_MODEL_UPSTREAM: "", BENCH_VARIANT_UPSTREAM: "", ...env },
    }).toString(),
  );
}

test("(d) the run's own endpoint is the one model route, and the only one scanned", async () => {
  const map = await mapWith({
    BENCH_MODEL_UPSTREAM: "https://openrouter.ai",
    BENCH_VARIANT_UPSTREAM: "http://host.docker.internal:8000",
    BENCH_INGRESS_CELL_HOST: "bench-cell-x",
  });
  assert.deepEqual(map[4545], {
    proto: "https", host: "openrouter.ai", port: 443, hostHeader: "openrouter.ai", scan: true,
  });
  // 4560 (variant) and 4096 (ingress forward) carry other traffic and must stay unscanned.
  assert.deepEqual(Object.keys(map).filter((port) => map[port].scan), ["4545"]);

  const local = await mapWith({ BENCH_MODEL_UPSTREAM: "http://host.docker.internal:11434" });
  assert.deepEqual(Object.keys(local), ["4545"]);
  assert.equal(local[4545].port, 11434);
  assert.equal(local[4545].hostHeader, "host.docker.internal:11434");
});

test("(k) without an endpoint the sidecar says so and stops", async () => {
  const { spawnSync } = await import("node:child_process");
  const out = spawnSync(process.execPath, ["egress-sidecar.js"], {
    cwd: path.dirname(new URL(import.meta.url).pathname),
    env: { ...process.env, BENCH_MODEL_UPSTREAM: "", BENCH_INGRESS_CELL_HOST: "" },
    timeout: 10_000,
  });
  assert.equal(out.status, 1);
  assert.match(out.stderr.toString(), /BENCH_MODEL_UPSTREAM is not set/);
});

test("(l) path, key and Host reach the endpoint", async () => {
  let got = null;
  const upstream = http.createServer((req, res) => {
    got = { url: req.url, key: req.headers.authorization, host: req.headers.host };
    res.end("{}");
  });
  await new Promise((r) => upstream.listen(0, "127.0.0.1", r));
  const origin = `http://127.0.0.1:${upstream.address().port}`;
  const proxy = await listen(0, upstreamOf(origin, { scan: true }));
  try {
    await new Promise((resolve, reject) => {
      const req = http.request(
        { host: "127.0.0.1", port: proxy.address().port, method: "POST", path: "/api/v1/chat/completions", headers: { authorization: "Bearer k" } },
        (res) => res.resume().on("end", resolve),
      );
      req.on("error", reject);
      req.end("{}");
    });
    assert.deepEqual(got, { url: "/api/v1/chat/completions", key: "Bearer k", host: origin.slice("http://".length) });
  } finally {
    proxy.close();
    upstream.close();
  }
});

test("(g) the variant route exists only when the run names a variant server", async () => {
  assert.equal((await mapWith({}))[4560], undefined);
  assert.deepEqual((await mapWith({ BENCH_VARIANT_UPSTREAM: "http://host.docker.internal:8000" }))[4560], {
    proto: "http",
    host: "host.docker.internal",
    port: 8000,
    hostHeader: "host.docker.internal:8000",
    count: true,
  });
});

function post(port, body) {
  return new Promise((resolve, reject) => {
    const req = http.request(
      { host: "127.0.0.1", port, path: "/v3/workspaces/w/sessions", method: "POST" },
      (res) => {
        let out = "";
        res.on("data", (c) => (out += c));
        res.on("end", () => resolve({ status: res.statusCode, body: out }));
      },
    );
    req.on("error", reject);
    req.end(body);
  });
}

function resetVariantTraffic() {
  Object.assign(variantTraffic, {
    requests: 0,
    answered: {},
    unreachable: 0,
    bytes_sent: 0,
    bytes_received: 0,
  });
  fs.rmSync(path.join(MARKER_DIR, VARIANT_ROUTE_FILE), { force: true });
}

test("(h) variant-route traffic is counted and written for the harness", async () => {
  resetVariantTraffic();
  const reply = JSON.stringify({ id: "ses_1" });
  const upstream = await stubUpstream(reply);
  const proxy = await listen(0, {
    proto: "http",
    host: "127.0.0.1",
    port: upstream.address().port,
    count: true,
  });
  try {
    const sent = JSON.stringify({ messages: [{ content: "hello" }] });
    const res = await post(proxy.address().port, sent);
    assert.equal(res.body, reply, "the pipe must stay byte-transparent");
    await new Promise((r) => setImmediate(r));
    const counted = JSON.parse(
      fs.readFileSync(path.join(MARKER_DIR, VARIANT_ROUTE_FILE), "utf8"),
    );
    assert.deepEqual(counted, {
      requests: 1,
      answered: { "2xx": 1 },
      unreachable: 0,
      bytes_sent: Buffer.byteLength(sent),
      bytes_received: Buffer.byteLength(reply),
    });
  } finally {
    proxy.close();
    upstream.close();
  }
});

test("(i) a variant server that cannot be reached is counted as unreachable", async () => {
  resetVariantTraffic();
  const closed = await stubUpstream("");
  const deadPort = closed.address().port;
  await new Promise((r) => closed.close(r)); // nothing listens there now
  const proxy = await listen(0, { proto: "http", host: "127.0.0.1", port: deadPort, count: true });
  try {
    const res = await post(proxy.address().port, "{}");
    assert.equal(res.status, 502);
    const counted = JSON.parse(
      fs.readFileSync(path.join(MARKER_DIR, VARIANT_ROUTE_FILE), "utf8"),
    );
    assert.equal(counted.requests, 1);
    assert.equal(counted.unreachable, 1);
    assert.deepEqual(counted.answered, {});
  } finally {
    proxy.close();
  }
});

test("(j) a port without count writes no traffic file", async () => {
  resetVariantTraffic();
  const markers = await markersAfterRequest({ scan: false, sessionId: null });
  assert.deepEqual(markers, []);
  assert.equal(variantTraffic.requests, 0);
});

test("(e) the ingress forward is registered without scan", async () => {
  const ingress = (await mapWith({ BENCH_INGRESS_CELL_HOST: "bench-cell-x" }))[4096];
  assert.equal(ingress.host, "bench-cell-x");
  assert.equal(ingress.scan, undefined, "the ingress forward must not be scanned");
});
