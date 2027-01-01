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
const { upstreamOf, listen } = require("./egress-sidecar.js");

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

const HERE = path.dirname(new URL(import.meta.url).pathname);
const EMPTY = {
  BENCH_UPSTREAMS: "",
  BENCH_TOOLS_UPSTREAM: "",
  BENCH_TOOLS_UPSTREAM_KEY: "",
  BENCH_TOOLS_UPSTREAM_HEADER: "",
  BENCH_INGRESS_CELL_HOST: "",
  BENCH_INGRESS_PORT: "",
};
const routes = (...list) => JSON.stringify(list);

/** The sidecar's map as a run would get it, from a process of its own. */
async function mapWith(env) {
  const { execFileSync } = await import("node:child_process");
  return JSON.parse(
    execFileSync(process.execPath, ["-e", 'console.log(JSON.stringify(require("./egress-sidecar.js").UPSTREAMS));'], {
      cwd: HERE, env: { ...process.env, ...EMPTY, ...env },
    }).toString(),
  );
}

/** What it says when it can't start. */
async function refusal(env) {
  const { spawnSync } = await import("node:child_process");
  const out = spawnSync(process.execPath, ["egress-sidecar.js"], { cwd: HERE, env: { ...process.env, ...EMPTY, ...env }, timeout: 10_000 });
  assert.equal(out.status, 1);
  return out.stderr.toString();
}

test("(d) one route for each address the run's models live at, each with its own key", async () => {
  const map = await mapWith({
    BENCH_UPSTREAMS: routes(
      { port: 4545, origin: "https://openrouter.ai", key: "key-one" },
      { port: 4546, origin: "http://host.docker.internal:11434", key: null },
    ),
    BENCH_TOOLS_UPSTREAM: "http://host.docker.internal:8000",
    BENCH_INGRESS_CELL_HOST: "bench-cell-x",
  });
  assert.deepEqual(map[4545], {
    proto: "https", host: "openrouter.ai", port: 443, hostHeader: "openrouter.ai", scan: true, key: "key-one",
  });
  assert.deepEqual(map[4546], {
    proto: "http", host: "host.docker.internal", port: 11434, hostHeader: "host.docker.internal:11434", scan: true,
  });
  // The tools' server and the way into the cell carry no model's answers and get no key.
  assert.deepEqual(map[4560], { proto: "http", host: "host.docker.internal", port: 8000, hostHeader: "host.docker.internal:8000" });
  assert.deepEqual(Object.keys(map).filter((port) => map[port].scan), ["4545", "4546"]);
});

test("(k) without a model route, or with a broken list, it says so and stops, and shows no key", async () => {
  assert.match(await refusal({}), /names no model route/);
  assert.match(await refusal({ BENCH_TOOLS_UPSTREAM: "http://h:1" }), /names no model route/);
  assert.match(await refusal({ BENCH_UPSTREAMS: routes({ port: 0, origin: "http://h" }) }), /needs a port and an origin/);
  const broken = await refusal({ BENCH_UPSTREAMS: '[{"port": 4545, "key": "never-shown"' });
  assert.match(broken, /BENCH_UPSTREAMS is not valid JSON/);
  assert.doesNotMatch(broken, /never-shown/);
});

/** One POST through a proxy over a stub upstream; returns what the upstream saw. */
async function probeAuthorization(upstreamExtra, clientAuthorization) {
  let got = null;
  const upstream = http.createServer((req, res) => {
    got = { url: req.url, key: req.headers.authorization, host: req.headers.host };
    res.end("{}");
  });
  await new Promise((r) => upstream.listen(0, "127.0.0.1", r));
  const origin = `http://127.0.0.1:${upstream.address().port}`;
  const proxy = await listen(0, upstreamOf(origin, upstreamExtra));
  try {
    await new Promise((resolve, reject) => {
      const req = http.request(
        {
          host: "127.0.0.1",
          port: proxy.address().port,
          method: "POST",
          path: "/api/v1/chat/completions",
          headers: clientAuthorization === undefined ? {} : { authorization: clientAuthorization },
        },
        (res) => res.resume().on("end", resolve),
      );
      req.on("error", reject);
      req.end("{}");
    });
    return { got, origin };
  } finally {
    proxy.close();
    upstream.close();
  }
}

test("(l) path, INJECTED key and Host reach the endpoint", async () => {
  // The worker carries no real key: it may send a placeholder (or nothing).
  // When the upstream has a key, the sidecar OVERWRITES authorization with it.
  const { got, origin } = await probeAuthorization(
    { scan: true, key: "test-injected-key" },
    "Bearer worker-placeholder",
  );
  assert.deepEqual(got, {
    url: "/api/v1/chat/completions",
    key: "Bearer test-injected-key",
    host: origin.slice("http://".length),
  });

  // No client authorization at all is still filled in by the sidecar.
  const bare = await probeAuthorization({ scan: true, key: "test-injected-key" });
  assert.equal(bare.got.key, "Bearer test-injected-key");
});

test("(l2) an upstream with NO key leaves the worker's authorization untouched", async () => {
  const { got } = await probeAuthorization({ scan: true }, "Bearer worker-key");
  assert.equal(got.key, "Bearer worker-key");
});

/** Boot a stub tools upstream, build the sidecar map from env pointing the tools
 *  route (4560) at it, and drive one request through that route's row. */
async function probeTools(env, clientAuthorization) {
  let got = null;
  const upstream = http.createServer((req, res) => {
    got = { url: req.url, key: req.headers.authorization, host: req.headers.host, headers: req.headers };
    res.end("{}");
  });
  await new Promise((r) => upstream.listen(0, "127.0.0.1", r));
  const origin = `http://127.0.0.1:${upstream.address().port}`;
  const map = await mapWith({
    BENCH_UPSTREAMS: routes({ port: 4545, origin: "http://h:1" }),
    BENCH_TOOLS_UPSTREAM: origin,
    ...env,
  });
  const proxy = await listen(0, map[4560]);
  try {
    await new Promise((resolve, reject) => {
      const req = http.request(
        {
          host: "127.0.0.1",
          port: proxy.address().port,
          method: "POST",
          path: "/api/v1/chat/completions",
          headers: clientAuthorization === undefined ? {} : { authorization: clientAuthorization },
        },
        (res) => res.resume().on("end", resolve),
      );
      req.on("error", reject);
      req.end("{}");
    });
    return { got, row: map[4560] };
  } finally {
    proxy.close();
    upstream.close();
  }
}

test("(m) the tools route attaches BENCH_TOOLS_UPSTREAM_KEY as Authorization: Bearer", async () => {
  const { got, row } = await probeTools(
    { BENCH_TOOLS_UPSTREAM_KEY: "tools-key-bearer" },
    "Bearer worker-placeholder",
  );
  assert.equal(got.key, "Bearer tools-key-bearer");
  assert.equal(row.headerTemplate, "Authorization: Bearer {key}");
});

test("(n) BENCH_TOOLS_UPSTREAM_HEADER overrides the tools route's auth header template", async () => {
  const { got } = await probeTools(
    {
      BENCH_TOOLS_UPSTREAM_KEY: "tools-key-token",
      BENCH_TOOLS_UPSTREAM_HEADER: "Authorization: Token {key}",
    },
    "Bearer worker-placeholder",
  );
  assert.equal(got.key, "Token tools-key-token");
});

test("(n2) X-API-Key: {key} template (Hermes mem0 form) injects the key as x-api-key", async () => {
  const canary = "mem0-canary-key";
  const { got, row } = await probeTools(
    {
      BENCH_TOOLS_UPSTREAM_KEY: canary,
      BENCH_TOOLS_UPSTREAM_HEADER: "X-API-Key: {key}",
    },
    "Bearer worker-placeholder",
  );
  assert.equal(row.headerTemplate, "X-API-Key: {key}");
  assert.equal(got.headers["x-api-key"], canary);
  // The key must never be echoed to the sidecar's own stderr.
  const broken = await refusal({
    BENCH_UPSTREAMS: '[{"port": 4545, "key": "never-shown"',
    BENCH_TOOLS_UPSTREAM: "http://h:1",
    BENCH_TOOLS_UPSTREAM_KEY: canary,
    BENCH_TOOLS_UPSTREAM_HEADER: "X-API-Key: {key}",
  });
  assert.doesNotMatch(broken, new RegExp(canary));
});

test("(o) the tools key never appears in the sidecar's own stderr", async () => {
  const secret = "tools-key-never-shown";
  const broken = await refusal({
    BENCH_UPSTREAMS: '[{"port": 4545, "key": "never-shown"',
    BENCH_TOOLS_UPSTREAM: "http://h:1",
    BENCH_TOOLS_UPSTREAM_KEY: secret,
    BENCH_TOOLS_UPSTREAM_HEADER: "Authorization: Token {key}",
  });
  assert.match(broken, /BENCH_UPSTREAMS is not valid JSON/);
  assert.doesNotMatch(broken, new RegExp(secret));
  const noModel = await refusal({
    BENCH_TOOLS_UPSTREAM: "http://h:1",
    BENCH_TOOLS_UPSTREAM_KEY: secret,
  });
  assert.match(noModel, /names no model route/);
  assert.doesNotMatch(noModel, new RegExp(secret));
});

test("(p) tools route with NO key forwards the client's Authorization untouched", async () => {
  const { got, row } = await probeTools({}, "Bearer worker-key");
  assert.equal(got.key, "Bearer worker-key");
  assert.equal(row.key, undefined);
  assert.equal(row.headerTemplate, undefined);
});

test("(g) without a setup that names a server, there is no such route", async () => {
  assert.deepEqual(Object.keys(await mapWith({ BENCH_UPSTREAMS: routes({ port: 4545, origin: "http://h:1" }) })), ["4545"]);
});

test("(i) a server that can't be reached is a 502", async () => {
  const closed = await stubUpstream("");
  const deadPort = closed.address().port;
  await new Promise((r) => closed.close(r)); // nothing listens there now
  const proxy = await listen(0, { proto: "http", host: "127.0.0.1", port: deadPort });
  try {
    const status = await new Promise((resolve, reject) => {
      http.get({ host: "127.0.0.1", port: proxy.address().port, path: "/" }, (res) => { res.resume(); resolve(res.statusCode); }).on("error", reject);
    });
    assert.equal(status, 502);
  } finally {
    proxy.close();
  }
});

test("(e) the ingress forward is registered without scan", async () => {
  const ingress = (await mapWith({ BENCH_INGRESS_CELL_HOST: "bench-cell-x" }))[4096];
  assert.equal(ingress.host, "bench-cell-x");
  assert.equal(ingress.scan, undefined, "the ingress forward must not be scanned");
});
