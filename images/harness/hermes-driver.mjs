// OpenDyno in-container driver for the Hermes 1.1.2 gateway.
//
// The Python harness runs on the host and cannot reach the container's
// ephemeral 127.0.0.1 WebSocket port, so it runs this driver over
// `docker exec -i` stdio (one JSON object per line) exactly like Pi's RPC
// transport. The driver owns the gateway child, the WebSocket client and the
// hooks.outbound HTTP receiver, and relays everything over stdout:
//
//   stdout lines:
//     {"type":"ready","version":<hermes --version first line>,
//      "gateway":{"url":...,"protocols":[...]}}
//     {"type":"response","id":...,"result":...}
//     {"type":"response","id":...,"error":{code,message,data}}
//     {"type":"event","event_type":...,"payload":...,"source":"ws"|"push"}
//     (also relays review.start/review.complete, read from
//      $HERMES_HOME/logs/agent.log by the watcher below)
//     {"type":"server_request","id":...,"method":...,"params":...}
//     {"type":"fatal","error":"..."}   (then exit non-zero)
//
//   stdin lines:
//     {"id":"...","command":"<gateway method>","params":{...}}
//
// Protocol verified against the hermes-gateway driver kit: `hermes gateway
// run` (background) -> `hermes gateway attach --json` -> WS with the returned
// sub-protocols and NO Origin header -> gateway.ready -> client.capabilities
// {server_requests:true}. Nothing but JSON lines is ever written to stdout;
// diagnostics go to stderr. The gateway this driver spawned is stopped by
// killing its own child PID only (never `hermes gateway stop --all`).
import { spawn, execFile } from "node:child_process";
import { closeSync, mkdirSync, openSync, readSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { createInterface } from "node:readline";
import { tmpdir } from "node:os";
import { join } from "node:path";

const HERMES = process.env.HERMES_BIN || "hermes";
const HERMES_HOME = process.env.HERMES_HOME || "";
const CWD = process.env.CWD || "/work";
const TOOLSETS = process.env.HERMES_TOOLSETS || "terminal,file,delegation,memory,skills";
const PUSH_PORT = Number(process.env.HERMES_PUSH_PORT || 4547);
// The gateway child writes its own agent.log under $HERMES_HOME/logs; the
// driver tails it to relay background-review start/end, which have NO WS or
// push event of their own.
const AGENT_LOG_POLL_MS = Number(process.env.HERMES_AGENT_LOG_POLL_MS || 200);
// Review fork start: agent/turn_context.py logs the review turn tagged
// ``origin=background_review`` ("conversation turn: ... origin=background_review");
// the fork's own "Turn ended" line also carries it, so require the start phrase.
const AGENT_LOG_REVIEW_START = /conversation turn:.*\borigin=background_review\b/;
// Review end: agent/background_review.py::_log_review_completion writes
// "Background review complete: thread=bg-review calls=... result=...".
const AGENT_LOG_REVIEW_END = /Background review complete/;
// Review superseded: a live next message aborts the in-flight review, logged as
// "Interrupt requested (hard): background review superseded" and/or
// "Turn ended: reason=interrupted_during_api_call(background_review_superseded)".
const AGENT_LOG_REVIEW_SUPERSEDED = /background review superseded/i;

// Isolated child env: the gateway must see the isolated HERMES_HOME and its
// lock/runtime dirs already present in process.env; these two flags keep the
// run single-purpose and offline of lazy installs.
const childEnv = {
  ...process.env,
  HERMES_YOLO_MODE: "1",
  HERMES_DISABLE_LAZY_INSTALLS: "1",
};

const log = (...parts) => {
  try {
    process.stderr.write(parts.map((p) => (typeof p === "string" ? p : JSON.stringify(p))).join(" ") + "\n");
  } catch {}
};
const brief = (o, max = 400) => {
  let s;
  try {
    s = JSON.stringify(o, (k, v) => (typeof v === "string" && v.length > 120 ? v.slice(0, 120) + "…" : v));
  } catch {
    s = String(o);
  }
  if (s === undefined) s = String(o);
  return s.length > max ? s.slice(0, max) + `…(${s.length})` : s;
};
const sleep = (ms) => new Promise((go) => setTimeout(go, ms));
const emit = (obj) => {
  try {
    process.stdout.write(JSON.stringify(obj) + "\n");
  } catch {}
};

let gw = null;
let ws = null;
let wsOpened = false;
let isReady = false;
let shuttingDown = false;
let fatalSent = false;
let shutdownPromise = null;
let pushServer = null;
let readyResolve = null;
const readyPromise = new Promise((resolve) => (readyResolve = resolve));
const stdinQueue = [];

// ---- WebSocket client (global WebSocket on Node 22+, else the `ws` package) ----
let WS = globalThis.WebSocket;
let isGlobal = !!globalThis.WebSocket;
if (!WS) {
  const mod = await import("ws");
  WS = mod.default || mod.WebSocket;
  isGlobal = false;
}

// ---- internal (driver -> gateway) request ids ----
let nextInternalId = 1;
const internalPending = new Map();

function wsSend(obj) {
  if (!ws || ws.readyState !== 1) throw new Error("websocket is not open");
  ws.send(JSON.stringify(obj));
}

function rpcInternal(method, params, timeoutMs = 60000) {
  const id = `driver-${nextInternalId++}`;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      internalPending.delete(id);
      reject(new Error(`rpc timeout after ${timeoutMs} ms: ${method}`));
    }, timeoutMs);
    internalPending.set(id, {
      resolve: (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      reject: (error) => {
        clearTimeout(timer);
        reject(error);
      },
    });
    try {
      wsSend({ jsonrpc: "2.0", id, method, params: params ?? {} });
    } catch (error) {
      clearTimeout(timer);
      internalPending.delete(id);
      reject(error);
    }
  });
}

function normalizeError(err) {
  if (!err || typeof err !== "object") {
    return { code: null, message: String(err ?? "rpc error"), data: null };
  }
  return {
    code: err.code ?? null,
    message: err.message ?? String(err),
    data: err.data ?? null,
  };
}

function handleMessageText(text) {
  let msg;
  try {
    msg = JSON.parse(text);
  } catch {
    log(`[RAW] ${String(text).slice(0, 300)}`);
    return;
  }
  if (!msg || typeof msg !== "object") return;
  if (msg.id != null && (msg.result !== undefined || msg.error !== undefined)) {
    if (internalPending.has(msg.id)) {
      const slot = internalPending.get(msg.id);
      internalPending.delete(msg.id);
      if (msg.error) {
        const e = new Error(String(msg.error.message || "rpc error"));
        e.code = msg.error.code;
        e.data = msg.error.data;
        slot.reject(e);
      } else {
        slot.resolve(msg.result ?? {});
      }
      return;
    }
    if (msg.error) {
      emit({ type: "response", id: msg.id, error: normalizeError(msg.error) });
    } else {
      emit({ type: "response", id: msg.id, result: msg.result === undefined ? {} : msg.result });
    }
    return;
  }
  if (msg.method === "event") {
    const type = msg.params?.type || "?";
    const payload = msg.params?.payload ?? {};
    if (type === "gateway.ready") {
      readyResolve?.(payload);
      return;
    }
    emit({ type: "event", event_type: type, payload, source: "ws" });
    return;
  }
  if (msg.method && msg.id != null) {
    // server -> client request: relay it and answer an empty result so the
    // gateway never blocks (approval.request arrives as an EVENT, never here).
    emit({ type: "server_request", id: msg.id, method: msg.method, params: msg.params ?? {} });
    if (msg.method !== "approval.request") {
      try {
        wsSend({ jsonrpc: "2.0", id: msg.id, result: {} });
      } catch {}
    }
    return;
  }
  log(`[FRAME] ${brief(msg)}`);
}

function connect(url, protocols) {
  return new Promise((resolve, reject) => {
    let opened = false;
    let settled = false;
    const w = new WS(url, protocols);
    ws = w;
    const onOpen = () => {
      opened = true;
      wsOpened = true;
      settled = true;
      log(`[WS] connected url=${url} subprotocol=${w.protocol || "?"}`);
      resolve();
    };
    const failConnect = (error) => {
      if (settled) return;
      settled = true;
      reject(error instanceof Error ? error : new Error(String(error)));
    };
    const onError = (e) => {
      const m = e?.message || e?.error?.message || "ws error";
      log(`[WS-ERROR] ${m}`);
      if (!opened) failConnect(new Error(m));
      else if (!shuttingDown) fatal(`websocket error: ${m}`);
    };
    const onClose = (code, reason) => {
      log(`[WS] closed code=${code} reason=${reason || ""}`);
      if (!opened) {
        failConnect(new Error(`websocket closed before open code=${code} reason=${reason || ""}`));
      } else if (!shuttingDown) {
        fatal(`websocket closed code=${code} reason=${reason || ""}`);
      }
    };
    const onMsg = (data) => {
      if (typeof data === "string") return handleMessageText(data);
      if (Buffer.isBuffer(data)) return handleMessageText(data.toString("utf8"));
      if (data instanceof ArrayBuffer) return handleMessageText(Buffer.from(data).toString("utf8"));
      if (ArrayBuffer.isView(data)) {
        return handleMessageText(Buffer.from(data.buffer, data.byteOffset, data.byteLength).toString("utf8"));
      }
      if (data && typeof data.text === "function") {
        data.text().then(handleMessageText, () => {});
        return;
      }
      handleMessageText(String(data));
    };
    if (isGlobal) {
      w.addEventListener("open", onOpen);
      w.addEventListener("error", onError);
      w.addEventListener("close", (e) => onClose(e.code, e.reason));
      w.addEventListener("message", (e) => onMsg(e.data));
    } else {
      w.on("open", onOpen);
      w.on("error", onError);
      w.on("close", onClose);
      w.on("message", onMsg);
    }
  });
}

// ---- gateway child ----
function gatewayLogPath() {
  const dirs = [];
  if (HERMES_HOME) dirs.push(join(HERMES_HOME, "logs"));
  dirs.push(join(tmpdir(), `hermes-gateway-${process.pid}`));
  for (const dir of dirs) {
    try {
      mkdirSync(dir, { recursive: true });
      return join(dir, "gateway.log");
    } catch {}
  }
  return join(tmpdir(), `hermes-gateway-${process.pid}.log`);
}

function startGateway() {
  const logPath = gatewayLogPath();
  const fd = openSync(logPath, "w");
  try {
    gw = spawn(HERMES, ["gateway", "run"], {
      cwd: CWD,
      env: childEnv,
      stdio: ["ignore", fd, fd],
    });
  } finally {
    closeSync(fd);
  }
  gw.on("error", (e) => {
    if (!shuttingDown) fatal(`gateway spawn failed: ${e?.message || e}`);
  });
  gw.on("exit", (code, signal) => {
    log(`[GATEWAY] exited code=${code} signal=${signal}`);
    if (!shuttingDown && !fatalSent) fatal(`gateway exited code=${code} signal=${signal}`);
  });
  log(`[GATEWAY] spawned pid=${gw.pid} log=${logPath} toolsets=${TOOLSETS}`);
}

function execAttach() {
  return new Promise((resolve) => {
    execFile(HERMES, ["gateway", "attach", "--json"], { env: childEnv, timeout: 15000 }, (err, stdout) => {
      let json = null;
      try {
        json = JSON.parse(String(stdout || "").trim().split("\n").pop());
      } catch {}
      resolve({ err, json });
    });
  });
}

async function waitAttach(timeoutMs = 90000) {
  const t0 = Date.now();
  let lastState = null;
  while (Date.now() - t0 < timeoutMs) {
    if (gw && gw.exitCode !== null) throw new Error(`gateway exited early code=${gw.exitCode}`);
    const { err, json } = await execAttach();
    if (json) {
      lastState = `${json.state || "?"}/${json.reason_code || "ok"}`;
      if (json.url && Array.isArray(json.protocols) && json.protocols.length) return json;
    } else {
      lastState = err ? `attach ${err.code ?? "error"}: ${String(err.message || "").split("\n")[0]}` : "no-json";
    }
    await sleep(500);
  }
  throw new Error(`gateway not attachable after ${timeoutMs} ms (last: ${lastState})`);
}

function runVersion() {
  return new Promise((resolve, reject) => {
    execFile(HERMES, ["--version"], { env: childEnv, timeout: 30000 }, (err, stdout, stderr) => {
      const lines = String(stdout || "")
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean);
      if (err || !lines.length) {
        const detail = String(stderr || err?.message || stdout || "").trim().split("\n")[0];
        reject(new Error(`hermes --version failed: ${detail || "no output"}`));
        return;
      }
      resolve(lines[0]);
    });
  });
}

async function stopGateway() {
  if (!gw || gw.exitCode !== null || gw.signalCode !== null) return;
  log(`[GATEWAY] stopping pid=${gw.pid} (SIGTERM)`);
  try {
    gw.kill("SIGTERM");
  } catch {}
  const exited = await Promise.race([
    new Promise((resolve) => gw.once("exit", () => resolve(true))),
    sleep(5000).then(() => false),
  ]);
  if (!exited && gw.exitCode === null && gw.signalCode === null) {
    log(`[GATEWAY] stopping pid=${gw.pid} (SIGKILL)`);
    try {
      gw.kill("SIGKILL");
    } catch {}
    await Promise.race([new Promise((resolve) => gw.once("exit", resolve)), sleep(1000)]);
  }
}

function doShutdown(code) {
  shuttingDown = true;
  if (agentLogTimer) {
    try {
      clearInterval(agentLogTimer);
    } catch {}
    agentLogTimer = null;
  }
  try {
    ws?.close();
  } catch {}
  try {
    pushServer?.close();
  } catch {}
  return stopGateway().then(
    () => process.exit(code),
    () => process.exit(code)
  );
}

function shutdown(code) {
  if (!shutdownPromise) shutdownPromise = doShutdown(code);
  return shutdownPromise;
}

function fatal(error) {
  if (fatalSent || shuttingDown) return Promise.resolve();
  fatalSent = true;
  emit({ type: "fatal", error: String(error ?? "unknown error") });
  return shutdown(1);
}

// ---- stdin relay ----
function forwardCommand(command) {
  const params = command.params && typeof command.params === "object" ? command.params : {};
  try {
    wsSend({ jsonrpc: "2.0", id: command.id, method: command.command, params });
  } catch (error) {
    fatal(`could not send ${command.command}: ${error?.message || error}`);
  }
}

function handleStdinLine(line) {
  const text = String(line || "").trim();
  if (!text) return;
  let command;
  try {
    command = JSON.parse(text);
  } catch {
    log(`[STDIN] not JSON: ${text.slice(0, 200)}`);
    return;
  }
  if (!command || typeof command !== "object" || typeof command.command !== "string") return;
  if (!isReady) {
    stdinQueue.push(command);
    return;
  }
  forwardCommand(command);
}

function flushStdinQueue() {
  while (stdinQueue.length) forwardCommand(stdinQueue.shift());
}

// ---- agent.log watcher: background-review start/end ----
//
// The background review leaves no WS event and no push event when it starts or
// ends: its start is only the fork turn's log line and its end only
// "Background review complete" in $HERMES_HOME/logs/agent.log. Tail that file
// from the offset the driver last read and relay each transition as a ws
// event so the host client can hold the next message until the review ends.
let agentLogTimer = null;

function agentLogPath() {
  return HERMES_HOME ? join(HERMES_HOME, "logs", "agent.log") : null;
}

function handleAgentLogLine(line) {
  if (!line) return;
  // The supersede check runs alongside start/end: a superseded review usually
  // also logs "Background review complete"; the client dedupes.
  if (AGENT_LOG_REVIEW_SUPERSEDED.test(line)) {
    emit({ type: "event", event_type: "review.superseded", payload: {}, source: "ws" });
    log(`[AGENT-LOG] review superseded: ${line.slice(0, 200)}`);
  }
  if (AGENT_LOG_REVIEW_START.test(line)) {
    emit({ type: "event", event_type: "review.start", payload: {}, source: "ws" });
    log(`[AGENT-LOG] review start: ${line.slice(0, 200)}`);
    return;
  }
  if (AGENT_LOG_REVIEW_END.test(line)) {
    emit({ type: "event", event_type: "review.complete", payload: {}, source: "ws" });
    log(`[AGENT-LOG] review complete: ${line.slice(0, 200)}`);
  }
}

function startAgentLogWatcher() {
  const path = agentLogPath();
  if (!path) return;
  const state = { path, offset: 0, pending: "" };
  try {
    // Start at the end of an existing log so a reused HERMES_HOME never
    // replays an old run's review transitions; a missing file starts at 0.
    state.offset = statSync(path).size;
  } catch {}
  const poll = () => {
    try {
      let size = 0;
      try {
        size = statSync(path).size;
      } catch {
        return; // not created yet
      }
      if (size < state.offset) {
        // Truncated/rotated: read the new file from the top.
        state.offset = 0;
        state.pending = "";
      }
      if (size === state.offset) return;
      let fd;
      try {
        fd = openSync(path, "r");
        const buffer = Buffer.allocUnsafe(64 * 1024);
        let position = state.offset;
        while (position < size) {
          const want = Math.min(buffer.length, size - position);
          const read = readSync(fd, buffer, 0, want, position);
          if (read <= 0) break;
          position += read;
          const lines = (state.pending + buffer.toString("utf8", 0, read)).split(/\r?\n/);
          state.pending = lines.pop() ?? "";
          for (const line of lines) handleAgentLogLine(line);
        }
        state.offset = position;
      } finally {
        if (fd !== undefined) closeSync(fd);
      }
    } catch (error) {
      log(`[AGENT-LOG] poll failed: ${error?.message || error}`);
    }
  };
  agentLogTimer = setInterval(poll, AGENT_LOG_POLL_MS);
  log(`[AGENT-LOG] watching ${path} every ${AGENT_LOG_POLL_MS} ms at offset ${state.offset}`);
}

// ---- hooks.outbound HTTP receiver ----
function startPushServer() {
  return new Promise((resolve, reject) => {
    pushServer = createServer((req, res) => {
      let body = "";
      req.on("data", (chunk) => {
        body += chunk;
        if (body.length > 4 * 1024 * 1024) body = body.slice(0, 4 * 1024 * 1024);
      });
      req.on("end", () => {
        if (req.method === "GET") {
          res.writeHead(200, { "content-type": "application/json" });
          res.end(JSON.stringify({ ok: true }));
          return;
        }
        let parsed = null;
        try {
          parsed = JSON.parse(body || "{}");
        } catch {}
        const bodyObj = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
        const eventType = typeof bodyObj.hook_event_name === "string" ? bodyObj.hook_event_name : null;
        const payload = { session_id: bodyObj.session_id ?? null, extra: bodyObj.extra ?? null, ...bodyObj };
        if (!parsed) payload.raw = body.slice(0, 4000);
        emit({ type: "event", event_type: eventType, payload, source: "push" });
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({ ok: true }));
      });
    });
    pushServer.once("error", reject);
    pushServer.listen(PUSH_PORT, "127.0.0.1", () => {
      log(`[PUSH] listening on 127.0.0.1:${PUSH_PORT}`);
      resolve();
    });
  });
}

async function main() {
  process.on("SIGTERM", () => {
    shutdown(0);
  });
  process.on("SIGINT", () => {
    shutdown(0);
  });
  process.on("unhandledRejection", (reason) => {
    if (!shuttingDown) fatal(`unhandled rejection: ${reason?.message || reason}`);
  });
  const stdin = createInterface({ input: process.stdin, crlfDelay: Infinity });
  stdin.on("line", handleStdinLine);
  stdin.on("close", () => {
    if (!shuttingDown) shutdown(0);
  });

  await startPushServer();
  startAgentLogWatcher();
  startGateway();
  await sleep(300);
  const attached = await waitAttach();
  log(`[ATTACH] state=${attached.state} url=${attached.url} protocols=${attached.protocols.length}`);
  await connect(attached.url, attached.protocols);
  await Promise.race([
    readyPromise,
    sleep(30000).then(() => {
      throw new Error("no gateway.ready within 30 s");
    }),
  ]);
  await rpcInternal("client.capabilities", { server_requests: true });
  const version = await runVersion();
  emit({
    type: "ready",
    version,
    gateway: { url: attached.url, protocols: attached.protocols },
  });
  isReady = true;
  flushStdinQueue();
}

main().catch((error) => {
  fatal(`hermes driver failed: ${error?.message || error}`);
});
