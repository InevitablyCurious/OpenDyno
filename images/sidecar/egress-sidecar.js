/*
 * egress-sidecar — the one way out of a cell. The contract is harness/egress.py.
 *
 * It listens on plain HTTP and forwards, each port to one place:
 *   4545, 4546, …  the addresses the run's models live at: $BENCH_UPSTREAMS, a JSON
 *                  list of {"port", "origin", "key"}
 *   4560           the server the setup's tools need: $BENCH_TOOLS_UPSTREAM, only
 *                  when the setup names one; auth via $BENCH_TOOLS_UPSTREAM_KEY
 *                  and (optionally) $BENCH_TOOLS_UPSTREAM_HEADER
 *   4096           into the cell: its own server, for the harness and the live view
 *                  ($BENCH_INGRESS_CELL_HOST)
 *
 * THE KEYS LIVE HERE and never in the cell. A route with a key gets its auth
 * header (`authorization: Bearer <key>` by default; a tools route may set
 * BENCH_TOOLS_UPSTREAM_HEADER to `Header: Token {key}`) whatever the cell sent;
 * one without passes the request on as it came.
 *
 * Method, path and headers go on as they are (Host names the upstream), bodies stream
 * both ways, a dead upstream is a 502. Node's own modules only. Responses of the
 * model routes are watched for a relay's loop-kill signature (loop-kill-scanner.cjs);
 * not a byte of them changes.
 */
"use strict";

const fs = require("node:fs");
const http = require("node:http");
const https = require("node:https");
const net = require("node:net");
const { createLoopKillScanner, writeLoopKillMarker } =
  require("./loop-kill-scanner.cjs");

// Loop-kill marker output dir (empty = disabled); read once at startup.
const MARKER_DIR = process.env.BENCH_LOOP_KILL_MARKER_DIR || "";

// `scan: true` marks a MODEL-WIRE port: only these have their responses
// observed for relay loop-kill signatures.
//
// WHY THE FLAG EXISTS (2026-09-08, run 1788883142). The scanner used to run on
// every port. The other ports do not carry model output — they carry OUR OWN
// traffic, and the ingress forward (4096) replays opencode's PERSISTED session
// messages to the harness. Once a real loop kill is recorded in the session, it
// is in that message list forever, so every harness poll re-matched the
// signature and forged a fresh marker. One real loop kill produced 62 forged
// ones, each aborting a healthy turn ~4s in, until the run blew the
// per-benchmark error cap. A signature is only evidence of a loop kill when it
// arrives on the wire the model answers on.
const UPSTREAMS = {};

/** An origin (scheme://host[:port]) as a row of the map. */
function upstreamOf(origin, extra) {
  const url = new URL(origin);
  const secure = url.protocol === "https:";
  return {
    proto: secure ? "https" : "http",
    host: url.hostname.replace(/^\[|\]$/g, ""),
    port: url.port ? Number(url.port) : secure ? 443 : 80,
    // Host names a port only when it isn't the usual one.
    hostHeader: url.host,
    ...extra,
  };
}

// The model routes. Never echo the variable: it holds the keys.
function modelRoutes(text) {
  let entries;
  try {
    entries = JSON.parse(text);
  } catch {
    throw new Error("BENCH_UPSTREAMS is not valid JSON");
  }
  if (!Array.isArray(entries)) throw new Error("BENCH_UPSTREAMS is not a list of {port, origin, key}");
  return entries.map(({ port, origin, key } = {}) => {
    if (!Number.isInteger(port) || port < 1 || port > 65535 || typeof origin !== "string") {
      throw new Error(`BENCH_UPSTREAMS: a route needs a port and an origin (port ${port})`);
    }
    return [port, upstreamOf(origin, { scan: true, ...(key ? { key: String(key) } : {}) })];
  });
}
if (process.env.BENCH_UPSTREAMS) Object.assign(UPSTREAMS, Object.fromEntries(modelRoutes(process.env.BENCH_UPSTREAMS)));

// The setup's own server. No `scan`: what comes back is no model's answer.
// Auth is optional and never logged: BENCH_TOOLS_UPSTREAM_KEY (the key) and
// BENCH_TOOLS_UPSTREAM_HEADER (`Header-Name: template with {key}`).
const TOOLS_PORT = 4560;
if (process.env.BENCH_TOOLS_UPSTREAM) {
  const key = process.env.BENCH_TOOLS_UPSTREAM_KEY;
  UPSTREAMS[TOOLS_PORT] = upstreamOf(
    process.env.BENCH_TOOLS_UPSTREAM,
    key
      ? {
          key: String(key),
          headerTemplate: process.env.BENCH_TOOLS_UPSTREAM_HEADER || "Authorization: Bearer {key}",
        }
      : {},
  );
}

// Ingress forward (host :4096 -> cell :4096): contract in harness/egress.py.
// BENCH_INGRESS_CELL_HOST is the cell's container name, resolved by Docker embedded DNS at request time.
const INGRESS_CELL_HOST = process.env.BENCH_INGRESS_CELL_HOST;
const INGRESS_PORT = parseInt(process.env.BENCH_INGRESS_PORT || "4096", 10);
// No `scan`: this port carries the harness's own opencode-serve API reads.
if (INGRESS_CELL_HOST) {
  UPSTREAMS[INGRESS_PORT] = { proto: "http", host: INGRESS_CELL_HOST, port: INGRESS_PORT };
}

// RFC 7230 hop-by-hop headers: never forwarded across a proxy hop. Node
// re-frames transfer encoding on each hop, so stripping these is required
// for correct chunked/SSE pass-through.
const HOP_BY_HOP = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);

function filterHeaders(headers) {
  const out = {};
  for (const [key, value] of Object.entries(headers)) {
    if (HOP_BY_HOP.has(key.toLowerCase())) continue;
    out[key] = value;
  }
  return out;
}

function badGateway(clientRes, err) {
  if (clientRes.headersSent) {
    clientRes.destroy();
    return;
  }
  const reason = err && err.code ? err.code : err && err.message ? err.message : "unreachable";
  const body = `egress upstream error: ${reason}\n`;
  clientRes.writeHead(502, {
    "content-type": "text/plain; charset=utf-8",
    "content-length": Buffer.byteLength(body),
  });
  clientRes.end(body);
}

// A route's key is sent as one header. The template is `Header-Name: value`,
// with `{key}` replaced by the key; the default is the model-route Bearer form.
const DEFAULT_AUTH_TEMPLATE = "Authorization: Bearer {key}";

function applyRouteKey(headers, up) {
  const template = up.headerTemplate || DEFAULT_AUTH_TEMPLATE;
  const colon = template.indexOf(":");
  const name = (colon === -1 ? template : template.slice(0, colon)).trim().toLowerCase();
  const value = colon === -1 ? "" : template.slice(colon + 1);
  headers[name] = value.replaceAll("{key}", String(up.key).trim()).trim();
}

function forward(up, clientReq, clientRes) {
  const headers = filterHeaders(clientReq.headers);
  headers.host = up.hostHeader ?? up.host; // rewrite Host to the upstream host
  if (up.key) applyRouteKey(headers, up);

  // Loop-kill observation: one scanner per request, at most one marker per
  // response, and ONLY on a model-wire port (see UPSTREAMS `scan`).
  const sessionId = clientReq.headers["x-session-id"] || null;
  const scanner = up.scan
    ? createLoopKillScanner({
        onMatch: (sig) => {
          // onMatch runs synchronously inside the proxyRes "data" listener,
          // BEFORE pipe() forwards the signature-bearing chunk.
          writeLoopKillMarker({
            markerDir: MARKER_DIR, sessionId, signature: sig, now: () => Date.now(),
          });
        },
      })
    : null;

  const options = {
    protocol: `${up.proto}:`,
    hostname: up.host,
    port: up.port,
    method: clientReq.method,
    path: clientReq.url, // forward path + query exactly as received
    headers,
    agent: false, // fresh socket per request: no stale-pool failure class
  };
  if (up.proto === "https" && !net.isIP(up.host)) options.servername = up.host; // explicit SNI

  const lib = up.proto === "https" ? https : http;
  const proxyReq = lib.request(options);
  proxyReq.setTimeout(0); // long model streams: no socket timeout

  proxyReq.on("response", (proxyRes) => {
    clientRes.writeHead(proxyRes.statusCode, filterHeaders(proxyRes.headers));
    clientRes.flushHeaders(); // start streaming immediately (SSE)
    proxyRes.on("error", () => clientRes.destroy()); // truncated upstream
    // observe only (model wire only) — the pipe stays byte-transparent
    if (scanner) proxyRes.on("data", (chunk) => scanner.feed(chunk));
    proxyRes.pipe(clientRes);
  });
  proxyReq.on("error", (err) => badGateway(clientRes, err));

  clientReq.on("error", () => proxyReq.destroy());
  clientReq.on("aborted", () => proxyReq.destroy());
  clientRes.on("close", () => {
    if (!clientRes.writableEnded) proxyReq.destroy(); // client went away
  });

  clientReq.pipe(proxyReq);
}

function listen(port, up) {
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => forward(up, req, res));
    server.timeout = 0;        // no inactivity kill on long streams
    server.requestTimeout = 0; // no cap on slow request receipt
    server.keepAliveTimeout = 65000;
    server.once("error", reject);
    server.listen(port, "0.0.0.0", () => resolve(server));
  });
}

async function main() {
  if (!Object.values(UPSTREAMS).some((up) => up.scan)) {
    throw new Error("BENCH_UPSTREAMS names no model route: this run has no model endpoint");
  }
  await Promise.all(
    Object.entries(UPSTREAMS).map(([port, up]) => listen(Number(port), up)),
  );
  const map = Object.entries(UPSTREAMS)
    .map(([port, up]) => `${port}->${up.proto}://${up.host}:${up.port}${up.scan ? " (scan)" : ""}`)
    .join(" ");
  console.log(`egress-sidecar listening on 0.0.0.0: ${map}`);
}

// Run only when executed directly (the image's CMD). `require`d — by
// egress-sidecar.test.mjs — the module just exports its pieces so the routing
// and the scan gate can be driven against stub upstreams on ephemeral ports.
if (require.main === module) {
  main().catch((err) => {
    console.error(`egress-sidecar fatal: ${(err && err.stack) || err}`);
    process.exit(1);
  });
}

module.exports = { UPSTREAMS, upstreamOf, forward, listen, main };
