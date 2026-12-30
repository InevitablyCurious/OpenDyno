// The live probe: runs inside a CLOSED container (--network none) against a
// pretend model. It proves the setup boots the harness with its helpers, tools,
// skills, plugins and rule. Reads JOB from the environment and prints
// `RESULT <json>` as the last stdout line.
import { execSync, spawn } from "node:child_process";
import { cpSync, existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { createServer, request } from "node:http";
import { join } from "node:path";

const JOB = JSON.parse(process.env.JOB ?? "{}");
const H = process.env.CHECK_HOME || "/home/worker";
const W = process.env.CHECK_WORK || "/work";
const OCBIN = process.env.OCBIN || "opencode";
const SETUP = "/opt/bench/setup";
const REAL = "the-real-key";
const good = [];
const bad = [];
const notes = [];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const firstLine = (v, n = 140) => String(v ?? "").split("\n")[0].trim().slice(0, n);
const escRe = (s) => String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const helpers = Array.isArray(JOB.helpers) ? JOB.helpers : [];

// 1. Scrub the environment down to what the harness should see.
for (const k of Object.keys(process.env)) if (/^(XDG_|OPENCODE)/.test(k)) delete process.env[k];
delete process.env.JOB;
Object.assign(process.env, {
  HOME: H,
  OPENCODE_DISABLE_AUTOUPDATE: "1",
  OPENCODE_SERVER_PASSWORD: "pretend",
  OPENCODE_PASSWORD: "pretend",
});

const deepMerge = (base, over) => {
  if (!isObj(base) || !isObj(over)) return over;
  const out = { ...base };
  for (const [k, v] of Object.entries(over)) out[k] = isObj(v) && isObj(out[k]) ? deepMerge(out[k], v) : v;
  return out;
};
const contentText = (c) => {
  if (typeof c === "string") return c;
  if (!Array.isArray(c)) return c == null ? "" : JSON.stringify(c);
  return c.map((x) => (typeof x === "string" ? x : typeof x?.text === "string" ? x.text : JSON.stringify(x))).join("\n");
};
const requestText = (r) => {
  if (!isObj(r)) return "";
  const parts = [];
  if (typeof r.system === "string") parts.push(r.system);
  else if (r.system != null) parts.push(contentText(r.system));
  for (const m of Array.isArray(r.messages) ? r.messages : []) if (m && m.content != null) parts.push(contentText(m.content));
  return parts.join("\n");
};

// 2. Pretend model on 127.0.0.1:9999. Answers only to the real key.
const usage = { prompt_tokens: 1000, completion_tokens: 5, total_tokens: 1005 };
const modelServer = createServer((q, a) => {
  let raw = "";
  q.on("data", (d) => (raw += d));
  q.on("end", () => {
    if (q.headers.authorization !== "Bearer " + REAL) {
      a.writeHead(401, { "content-type": "application/json" });
      return a.end(JSON.stringify({ error: { message: "invalid api key" } }));
    }
    let r = {};
    try { r = raw ? JSON.parse(raw) : {}; } catch { r = {}; }
    const model = isObj(r) && r.model != null ? r.model : "pretend";
    if (q.method !== "POST") {
      a.writeHead(200, { "content-type": "application/json" });
      return a.end(JSON.stringify({ object: "list", data: [] }));
    }
    if (isObj(r) && r.stream === false) {
      a.writeHead(200, { "content-type": "application/json" });
      return a.end(JSON.stringify({
        id: "chatcmpl-pretend", object: "chat.completion", created: 1, model,
        choices: [{ index: 0, message: { role: "assistant", content: "Ready." }, finish_reason: "stop" }],
        usage,
      }));
    }
    a.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache" });
    const send = (o) => a.write("data: " + JSON.stringify({ id: "chatcmpl-pretend", object: "chat.completion.chunk", created: 1, model, ...o }) + "\n\n");
    send({ choices: [{ index: 0, delta: { role: "assistant", content: "Ready." }, finish_reason: null }] });
    send({ choices: [{ index: 0, delta: {}, finish_reason: "stop" }] });
    send({ choices: [], usage });
    a.end("data: [DONE]\n\n");
  });
});

// 3. The door on 127.0.0.1:4545: maps a pass to a helper name, records each
// call, swaps in the real key and forwards to the pretend model.
const passToName = Object.fromEntries(helpers.map((h) => ["Bearer " + h.pass, h.name]));
const book = [];
const strangers = [];
const door = createServer((q, a) => {
  const chunks = [];
  q.on("data", (d) => chunks.push(d));
  q.on("end", () => {
    const body = Buffer.concat(chunks);
    const path = (q.url ?? "/").split("?")[0];
    if (q.method === "GET" && path === "/v1/models") {
      a.writeHead(200, { "content-type": "application/json" });
      return a.end(JSON.stringify({ object: "list", data: helpers.map((h) => ({ id: h.name, object: "model" })) }));
    }
    let r = {};
    try { r = body.length ? JSON.parse(body.toString("utf8")) : {}; } catch { r = {}; }
    const whose = passToName[q.headers.authorization];
    if (!whose) {
      strangers.push(isObj(r) && r.model != null ? String(r.model) : (q.url ?? "/"));
      a.writeHead(401, { "content-type": "application/json" });
      return a.end(JSON.stringify({ error: { message: "no such pass" } }));
    }
    book.push({ who: whose, model: isObj(r) ? r.model : undefined, text: requestText(r) });
    const headers = {
      ...q.headers,
      host: "127.0.0.1:9999",
      authorization: "Bearer " + REAL,
      "content-length": String(body.length),
    };
    delete headers["transfer-encoding"];
    const up = request({ host: "127.0.0.1", port: 9999, path: q.url, method: q.method, headers }, (u) => {
      a.writeHead(u.statusCode ?? 502, u.headers);
      u.pipe(a);
    });
    up.on("error", () => {
      try { a.writeHead(502, { "content-type": "text/plain" }); a.end("pretend model unreachable"); } catch {}
    });
    up.end(body);
  });
});
const listen = (srv, port) =>
  new Promise((resolve, reject) => {
    srv.once("error", reject);
    srv.listen(port, "127.0.0.1", () => { srv.removeListener("error", reject); resolve(); });
  });
await listen(modelServer, 9999);
await listen(door, 4545);

// 4. Put the setup where the harness keeps its settings; start the project folder nearly empty.
const cfgDir = join(H, ".config", "opencode");
mkdirSync(cfgDir, { recursive: true });
mkdirSync(W, { recursive: true });
if (existsSync(SETUP)) {
  try {
    for (const entry of readdirSync(SETUP)) cpSync(join(SETUP, entry), join(cfgDir, entry), { recursive: true, force: true });
  } catch (e) {
    notes.push("could not copy the setup into the harness home: " + firstLine(e?.message ?? e));
  }
}
writeFileSync(join(W, "package.json"), '{"name":"game","type":"module"}\n');
try { execSync("git init -q .", { cwd: W, stdio: "ignore", timeout: 15000 }); }
catch (e) { notes.push("git init did not run: " + firstLine(e?.message ?? e)); }

// 5. Merge the setup's own config with the helpers and the door.
let setupConfig = {};
if (existsSync(join(SETUP, "opencode.json"))) {
  try { setupConfig = JSON.parse(readFileSync(join(SETUP, "opencode.json"), "utf8")); }
  catch (e) { notes.push("could not read the setup's opencode.json: " + firstLine(e?.message ?? e)); }
}
if (!isObj(setupConfig)) setupConfig = {};
const overlay = { autoupdate: false, compaction: { background: false }, provider: {}, agent: {} };
for (const h of helpers) {
  overlay.provider[h.name] = {
    npm: "@ai-sdk/openai-compatible",
    name: h.name,
    options: { baseURL: "http://127.0.0.1:4545/v1", apiKey: h.pass },
    models: { [h.model]: { name: h.model, tool_call: true, limit: { context: 200000, output: 8000 } } },
  };
  overlay.agent[h.name] = { model: `${h.name}/${h.model}` };
}
const leadH = helpers.find((h) => h.name === JOB.lead) ?? helpers[0];
if (leadH) overlay.model = overlay.small_model = `${leadH.name}/${leadH.model}`;
const merged = deepMerge(setupConfig, overlay);
process.env.OPENCODE_CONFIG_CONTENT = JSON.stringify(merged);

// 6. Start the harness and wait for a stable agent list.
const freePort = () =>
  new Promise((resolve, reject) => {
    const s = createServer();
    s.once("error", reject);
    s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => resolve(p)); });
  });
const port = await freePort();
let log = "";
let ocExited = false;
const oc = spawn(OCBIN, ["serve", "--hostname", "127.0.0.1", "--port", String(port), "--print-logs", "--log-level", "info"], {
  cwd: W,
  env: process.env,
  stdio: ["ignore", "pipe", "pipe"],
});
oc.on("exit", () => { ocExited = true; });
oc.on("error", (e) => { ocExited = true; notes.push("could not start the harness: " + firstLine(e?.message ?? e)); });
for (const s of [oc.stdout, oc.stderr]) s?.on("data", (d) => { log += d; });

const base = `http://127.0.0.1:${port}`;
const auth = "Basic " + Buffer.from("opencode:pretend").toString("base64");
const L = `location%5Bdirectory%5D=${encodeURIComponent(W)}`;
const api = async (p, body) => {
  try {
    const r = await fetch(base + p, {
      method: body ? "POST" : "GET",
      headers: { authorization: auth, "content-type": "application/json" },
      body: body ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(15000),
    });
    const t = await r.text();
    try { return JSON.parse(t).data; } catch { return null; }
  } catch { return null; }
};

let agents = [];
{
  let last, same = 0;
  for (let i = 0; i < 100; i++) {
    const r = await api("/api/agent?" + L);
    const now = (Array.isArray(r) ? r : []).map((x) => x?.id ?? x?.name).filter((x) => x != null).sort();
    if (now.length && String(now) === String(last)) {
      if (++same >= 8) { agents = now; break; }
    } else same = 0;
    if (now.length) agents = now;
    last = now;
    if (ocExited && !now.length) break;
    await sleep(150);
  }
}

// 7. Are the tool servers up, and do they really offer tools?
let mcp = [];
const t0 = Date.now();
while (Date.now() - t0 < 45000) {
  const r = await api("/api/mcp?" + L);
  if (Array.isArray(r)) mcp = r;
  if (Date.now() - t0 > 2500 && !mcp.some((t) => t?.status?.status === "pending")) break;
  if (ocExited && !mcp.length) break;
  await sleep(200);
}
const took = ((Date.now() - t0) / 1000).toFixed(1);
for (const t of mcp) {
  const st = t?.status?.status;
  if (st === "disabled") continue;
  const name = t?.name ?? t?.id ?? "?";
  if (st !== "connected") {
    const detail = firstLine(t?.status?.error ?? t?.status?.status ?? t?.status ?? "no answer");
    bad.push(`its tool \`${name}\` doesn't start: ${detail}`);
    continue;
  }
  const re = new RegExp(`mcp connected" server=${escRe(name)} tools=(\\d+)`, "g");
  const n = Number([...log.matchAll(re)].pop()?.[1]);
  if (!n) bad.push(`its tool \`${name}\` starts but offers nothing. Does it look at /work?`);
  else good.push(`tool ${name}: ${n} tools, up after ${took} s`);
}

// 8. Plugins: what loaded, and what did opencode go on without?
const rawPlugins = await api("/api/plugin?" + L);
const plugins = (Array.isArray(rawPlugins) ? rawPlugins : []).map((p) => ({
  id: p?.id ?? p?.name,
  status: p?.status?.status ?? p?.status,
  error: p?.status?.error ?? p?.error,
}));
const seenLoad = new Set();
for (const line of log.split("\n")) {
  if (!/failed to load (?!.*models)/.test(line) || seenLoad.has(line)) continue;
  seenLoad.add(line);
  const m = line.match(/failed to load ([\w ]+?)".*?target=\S*?\/([^\/\s]+)(?:\s|$)/);
  const kind = m?.[1] ?? "part";
  const file = m?.[2] ?? kind;
  const why = line.match(/(?:Error|Message|Fail|Die)\w*: ([^\n(]{0,120})/)?.[1] ?? "no reason given";
  bad.push(`its plugin \`${file}\` doesn't load, and opencode goes on without it: ${why.replace(/ imported from.*/, "").trim()}`);
}

// 9. Skills that arrived.
const rawSkills = await api("/api/skill?" + L);
const skills = (Array.isArray(rawSkills) ? rawSkills : []).map((s) => s?.name ?? s?.id).filter(Boolean);

// 10. Does every helper answer, on its own model, under its own name?
const startSession = async (title, agent) => {
  const s = await api("/api/session", { title, agent, location: { directory: W } });
  if (!s?.id) return null;
  await api(`/api/session/${encodeURIComponent(s.id)}/prompt`, { text: "Say ready." });
  return s.id;
};
const started = new Set();
await Promise.all(
  helpers.map(async (h) => {
    const sid = await startSession(h.name, h.name);
    if (!sid) return;
    started.add(h.name);
    for (let i = 0; i < 100 && !book.some((b) => b.who === h.name); i++) {
      if (ocExited) break;
      await sleep(150);
    }
  }),
);
for (const h of helpers) {
  if (started.has(h.name) && book.some((b) => b.who === h.name)) {
    good.push(`helper ${h.name}: answers on ${h.model}, counted under its own name`);
  } else bad.push(`helper \`${h.name}\` never reached its model`);
}

// 11. Does the lead's session arrive at its model, and does the rule get there?
const leadName = leadH?.name ?? JOB.lead ?? "";
if (leadName) {
  const leadMark = book.length;
  const leadSid = await startSession("lead", leadName);
  if (leadSid) {
    for (let i = 0; i < 100 && !book.slice(leadMark).some((b) => b.who === leadName); i++) {
      if (ocExited) break;
      await sleep(150);
    }
    await sleep(400);
    const leadText = book.slice(leadMark).filter((b) => b.who === leadName).map((b) => b.text ?? "").join("\n");
    if (JOB.rule && !leadText.includes(JOB.rule)) bad.push("the rule in AGENTS.md never reaches the model");
  } else if (JOB.rule) bad.push("the rule in AGENTS.md never reaches the model");
}

// 12. Calls that reached a model without a known helper's name.
if (strangers.length) {
  bad.push(`${strangers.length} calls to a model came from nobody we know: ${[...new Set(strangers)].slice(0, 3).join(", ")}`);
}

// 13. Report: RESULT on stdout, then any error/warn log lines, then stop the harness.
await new Promise((resolve) => process.stdout.write("RESULT " + JSON.stringify({ good, bad, notes, skills, plugins, agents }) + "\n", resolve));
const errs = log.split("\n").filter((l) => /ERROR|WARN/.test(l)).slice(0, 25);
if (errs.length) await new Promise((resolve) => process.stderr.write(errs.join("\n") + "\n", resolve));
try { oc.kill("SIGKILL"); } catch {}
process.exit(0);
