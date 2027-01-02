// SCREENS — the control-side screen/text CONTRACT.
//
// The ONLY module in control/ that knows a harness identity by name. It answers,
// for one cell and one agent (lead or helper), how to open that agent's screen:
// a command and where it runs (CaptureSpec), or the generic text source for an
// agent without a screen (TextSpec). tui.mjs executes whatever the contract
// returns; it never decides what a harness needs.
//
// Harness identity has one persisted source: <cellDir>/fingerprint.json →
// values.harness (a string "<name>@<version>", split at the LAST @). Absent it
// (old runs, unstarted cells), the cell.start helper_view is the kind proxy:
// "screen" → opencode, "text" → hermes, "none" → pi.

import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { execFileSync } from "node:child_process";
import { readdir, readFile, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { randomUUID } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import { STALL_THRESHOLD_S } from "./contract.mjs";
import {
  cellDirForRun,
  cellSessionId,
  cellHelperView,
  cellServeUrl,
  cellServePassword,
  cellHeartbeatAge,
} from "./runstate.mjs";
import { readAgentEvents, agentEventsPath } from "./agent-events.mjs";

/**
 * A screen the host can open (or run inside a cell's container).
 *
 * @typedef {Object} CaptureSpec
 * @property {"host"|"container"} target — where the captured process runs
 * @property {() => ({ argv: string[], env: object, home: string|null, cleanup: () => Promise<void> } | Promise<{ argv: string[], env: object, home: string|null, cleanup: () => Promise<void> }>)} prepare
 *   Builds a FRESH capture each time it is called (a new throw-away home), so a
 *   retry or reload never reuses a torn-down one. May return the plan directly
 *   (synchronous — applied before pollFor returns) or a Promise. `argv` is
 *   always handed to `script` by tui.mjs; `cleanup` removes `home` (null when
 *   there is none).
 * @property {() => Promise<{ changed: boolean }>} [refresh] — optional: did the
 *   input the process reads change? A source with nothing to watch omits it or
 *   answers `{ changed: false }`.
 */

/**
 * The generic text source for an agent with no screen.
 *
 * @typedef {Object} TextSpec
 * @property {"agent-events"|"pi-session"|"hermes-state-db"} source
 * @property {() => Promise<{ rows: object[], available: boolean, running: boolean, lead: boolean }>} read
 *   `available` — the source exists for this agent; `running` — the agent/cell
 *   is live right now; `lead` — these rows are the lead's (not a helper's).
 */

/** @typedef {() => Promise<{ changed: boolean }>} RefreshSpec */

/**
 * What the contract answers for one agent: a screen, its steps as text, or none.
 *
 * @typedef {Object} ScreenAnswer
 * @property {"screen"|"text"|"none"} mode
 * @property {string|null} harness — the harness NAME (lowercased), null unknown
 * @property {string|null} helperView — the cell.start helper_view ("screen"|"text"|"none")
 * @property {string|null} sessionId — lead session id, or the helper's own id
 * @property {"host"|"container"|null} target
 * @property {CaptureSpec|null} capture
 * @property {RefreshSpec|null} refresh
 * @property {TextSpec|null} text
 */

// ── the opencode mirror's isolated home ──────────────────────────────────────

/** Fixed grid, so the board gets a predictable frame shape. */
const TUI_ROWS = 40;
const TUI_COLS = 130;

/**
 * A throw-away home for one capture, in the system's temp folder. NEVER the
 * operator's own: opencode opened there would convert their database for good.
 * Holds a minimal opencode config (2.7.0 breaks on an empty OPENCODE_CONFIG_DIR).
 */
export function makeMirrorHome(base = tmpdir()) {
  const home = mkdtempSync(join(base, "opendyno-mirror-"));
  mkdirSync(join(home, "opencode"));
  writeFileSync(join(home, "opencode", "opencode.json"), "{}\n");
  // Owner marker: the control process pid, so a later startup can tell this
  // home is ours and abandoned (dead pid) versus still in use (live pid).
  writeFileSync(join(home, ".owner"), `${process.pid}\n`);
  return home;
}

/** Throwaway homes older than this with no owner marker are assumed abandoned. */
const STALE_MIRROR_HOME_AGE_MS = 60 * 60 * 1000; // 1 h

/** Is the given OS pid still alive? (signal 0 probes existence). */
function pidAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return Boolean(err) && err.code === "EPERM";
  }
}

/** Best-effort: does any live process hold a file open under this home? */
function liveProcessReferences(home) {
  try {
    const out = execFileSync("lsof", ["+D", home], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
    });
    return String(out).trim().length > 0;
  } catch {
    return false;
  }
}

/**
 * Reap throwaway mirror homes a previous control left behind after dying
 * without running its cleanups. Removes only homes that are provably ours and
 * abandoned: an owner-marked home whose control PID is dead, or an unmarked
 * legacy home old enough and unreferenced. Never removes a home a live process
 * (this control or another) is still using.
 */
export function reapStaleMirrorHomes(dir = tmpdir(), now = Date.now()) {
  let removed = 0;
  let kept = 0;
  let names;
  try {
    names = readdirSync(dir);
  } catch {
    return { removed, kept };
  }
  for (const name of names) {
    if (!name.startsWith("opendyno-mirror-")) continue;
    const home = join(dir, name);
    let st;
    try {
      st = statSync(home);
    } catch {
      continue;
    }
    if (!st.isDirectory()) continue;
    const ownerFile = join(home, ".owner");
    if (existsSync(ownerFile)) {
      const pid = Number.parseInt(readFileSync(ownerFile, "utf8").trim(), 10);
      if (Number.isFinite(pid) && pid > 0 && pidAlive(pid)) {
        kept += 1; // live owner: a control is using it
      } else {
        rmSync(home, { recursive: true, force: true });
        removed += 1;
      }
    } else if (now - st.mtimeMs > STALE_MIRROR_HOME_AGE_MS && !liveProcessReferences(home)) {
      rmSync(home, { recursive: true, force: true });
      removed += 1;
    } else {
      kept += 1;
    }
  }
  return { removed, kept };
}

/** Env for the isolated mirror: HOME + XDG + a NON-EMPTY OPENCODE_CONFIG_DIR. */
export function mirrorEnv(home, password) {
  return {
    HOME: home,
    XDG_CONFIG_HOME: join(home, ".config"),
    XDG_DATA_HOME: join(home, ".local", "share"),
    XDG_CACHE_HOME: join(home, ".cache"),
    XDG_STATE_HOME: join(home, ".local", "state"),
    OPENCODE_CONFIG_DIR: join(home, "opencode"),
    OPENCODE_PASSWORD: password,
    OPENCODE_SERVER_PASSWORD: password,
  };
}

/** The `sh -c` inner command: stty size, then exec the 2.x client at the URL. */
export function mirrorCommand(bin, serveUrl, sessionId) {
  return (
    `stty -echo -echoctl rows ${TUI_ROWS} cols ${TUI_COLS} 2>/dev/null; ` +
    `exec ${shQuote(bin)} --server ${shQuote(serveUrl)} --session ${shQuote(sessionId)}`
  );
}

/**
 * POSIX single-quote escaping: the capture execs through `sh -c` (for stty),
 * so every interpolated value crosses a shell.
 */
function shQuote(s) {
  return `'${String(s ?? "").replace(/'/g, `'\\''`)}'`;
}

// ── harness identity ─────────────────────────────────────────────────────────

/** helper_view → harness name, for cells whose fingerprint.json is absent. */
const HELPER_VIEW_HARNESS = { screen: "opencode", text: "hermes", none: "pi" };

/** True when `agentId` names no helper: the lead (or the agent-events lead stream). */
function isLead(agentId) {
  return agentId === null || agentId === undefined || agentId === "";
}

/**
 * The harness NAME a cell ran (or runs) on: `<name>@<version>` from
 * `<cellDir>/fingerprint.json` → values.harness, split at the LAST @ and
 * lowercased. On any failure (no cell dir, no file, unparseable, no harness)
 * falls back to the cell.start helper_view kind proxy ("screen"→opencode,
 * "text"→hermes, "none"→pi); null when even that names nothing.
 *
 * @returns {Promise<string|null>}
 */
export async function harnessNameFor(runsRoot, runDir, sequenceIndex) {
  try {
    const cell = await cellDirForRun(runsRoot, runDir, sequenceIndex);
    if (cell) {
      const fp = JSON.parse(await readFile(join(runsRoot, cell.cellDir, "fingerprint.json"), "utf8"));
      const h = fp?.values?.harness;
      if (typeof h === "string") {
        const at = h.lastIndexOf("@");
        const name = at > 0 ? h.slice(0, at).toLowerCase() : "";
        if (name) return name;
      }
    }
  } catch {
    // absent or unreadable fingerprint: the helper_view proxy below answers
  }
  const view = await cellHelperView(runsRoot, runDir, sequenceIndex);
  return HELPER_VIEW_HARNESS[view] ?? null;
}

// ── the specs ────────────────────────────────────────────────────────────────

/**
 * The opencode host mirror, byte-for-byte what tui.mjs spawned before the
 * contract: a fresh isolated HOME, the 130×40 PTY env, and the `script -q
 * /dev/null sh -c "stty …; exec '<bin>' --server '<url>' --session '<id>'"` argv.
 * Nothing to watch: refresh never reports a change.
 *
 * @param {{ bin: string, serveUrl: string, sessionId: string, password: string }} args
 * @returns {CaptureSpec}
 */
export function opencodeCapture({ bin, serveUrl, sessionId, password }) {
  return {
    target: "host",
    prepare() {
      // A fresh home per prepare: a retry or reload never reuses a torn-down one.
      const home = makeMirrorHome();
      const env = {
        ...process.env,
        ...mirrorEnv(home, password),
        TERM: "xterm-256color",
        COLUMNS: String(TUI_COLS),
        LINES: String(TUI_ROWS),
        // Stop the client adapting to the terminal it thinks it has.
        NO_COLOR: "",
        CI: "",
      };
      return {
        argv: ["-q", "/dev/null", "sh", "-c", mirrorCommand(bin, serveUrl, sessionId)],
        env,
        home,
        cleanup: async () => {
          rmSync(home, { recursive: true, force: true });
        },
      };
    },
    async refresh() {
      return { changed: false };
    },
  };
}

/** So many steps of one agent go to the board: the newest. A long run records tens of
 *  thousands, and drawing them all at every refresh stops the page. */
export const STEPS_SENT = 300;

/** A thought or an answer is recorded in hundreds of small pieces. Together they are one step. */
export function newestSteps(rows) {
  const piece = (r) => typeof r.text === "string" && String(r.type ?? "").endsWith(".delta");
  const steps = [];
  for (const row of rows) {
    const last = steps.at(-1);
    if (last && piece(row) && piece(last) && last.type === row.type) last.text += row.text;
    else steps.push({ ...row });
  }
  return { rows: steps.slice(-STEPS_SENT), earlier: Math.max(0, steps.length - STEPS_SENT) };
}

/**
 * The generic text source: the agent's steps as recorded today in the run's
 * agent-events.jsonl. Lead rows are read by the cell's session (helper:null +
 * sequenceIndex); a helper's rows are filtered by its own id (helper:agentId).
 * `running` is the cell's heartbeat liveness (runstate's one source of truth).
 *
 * @param {{ runsRoot: string, runDir: string, sequenceIndex: number, agentId?: string|null }} args
 * @returns {TextSpec}
 */
export function agentEventsText({ runsRoot, runDir, sequenceIndex, agentId = null }) {
  const lead = isLead(agentId);
  return {
    source: "agent-events",
    async read() {
      const res = await readAgentEvents({
        runsRoot,
        runDir,
        sequenceIndex,
        helper: lead ? null : agentId,
      });
      const heartbeatAgeMs = await cellHeartbeatAge({ runsRoot, runDir, sequenceIndex });
      return {
        ...newestSteps(Array.isArray(res.rows) ? res.rows : []),
        available: Boolean(res.attached),
        running: heartbeatAgeMs !== null && heartbeatAgeMs < STALL_THRESHOLD_S * 1000,
        lead,
      };
    },
  };
}

// ── hermes container screens ─────────────────────────────────────────────────

const HERMES_SRC_ROOT = "/opt/bench/hermes/.hermes/hermes-agent";
const HERMES_DEFAULT_HOME = "/home/worker/hermes";
const HERMES_NODE = "/usr/local/bin/node";
const HERMES_DRIVER_MARKER = "hermes-driver.mjs";

const HERMES_CHILD_SID_SQL =
  "SELECT id FROM sessions WHERE source='subagent' " +
  "AND json_extract(model_config,'$._subagent_id') = ? " +
  "ORDER BY started_at DESC, id DESC LIMIT 1";

/** JS run inside the container: print `export KEY='value'` lines for a pid's environ. */
const HERMES_ENV_TO_SH_JS = String.raw`
const fs = require("node:fs");
const raw = fs.readFileSync("/proc/" + process.argv[1] + "/environ", "utf8");
const sq = String.fromCharCode(39);
const q = (s) => sq + s.split(sq).join(sq + "\\" + sq + sq) + sq;
let out = "";
for (const kv of raw.split("\0")) {
  const i = kv.indexOf("=");
  if (i <= 0) continue;
  const k = kv.slice(0, i);
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(k)) continue;
  out += "export " + k + "=" + q(kv.slice(i + 1)) + "\n";
}
process.stdout.write(out);
`.trim();

/** JS run inside the container: look up a helper's child session id in state.db. */
const HERMES_CHILD_SID_JS = String.raw`
const { DatabaseSync } = require("node:sqlite");
const sq = String.fromCharCode(39);
const sql = "SELECT id FROM sessions WHERE source=" + sq + "subagent" + sq +
  " AND json_extract(model_config," + sq + "$._subagent_id" + sq + ") = ?" +
  " ORDER BY started_at DESC, id DESC LIMIT 1";
const db = new DatabaseSync(process.argv[1] + "/state.db", { readOnly: true });
const row = db.prepare(sql).get(process.argv[2]);
db.close();
process.stdout.write(row && row.id ? String(row.id) : "");
`.trim();

/** JS run inside the container: the child session's message_count. */
const HERMES_MESSAGE_COUNT_JS = String.raw`
const { DatabaseSync } = require("node:sqlite");
const db = new DatabaseSync(process.argv[1] + "/state.db", { readOnly: true });
const row = db.prepare("SELECT message_count FROM sessions WHERE id = ?").get(process.argv[2]);
db.close();
process.stdout.write(row && row.message_count !== null && row.message_count !== undefined ? String(row.message_count) : "");
`.trim();

/** JS run inside the container: the child session's messages, as JSON. */
const HERMES_MESSAGES_JS = String.raw`
const { DatabaseSync } = require("node:sqlite");
const db = new DatabaseSync(process.argv[1] + "/state.db", { readOnly: true });
const rows = db.prepare("SELECT role, content, timestamp FROM messages WHERE session_id = ? ORDER BY timestamp ASC").all(process.argv[2]);
db.close();
process.stdout.write(JSON.stringify(rows));
`.trim();

/** Shell prefix that resolves the gateway's HERMES_HOME (fallback to the runtime home). */
function hermesHomeLookupShell() {
  return [
    `GW=$(pgrep -f 'gateway run' | head -1)`,
    `H=""`,
    `if [ -n "$GW" ]; then`,
    `  H=$(tr '\\0' '\\n' < /proc/$GW/environ 2>/dev/null | grep '^HERMES_HOME=' | head -1 | cut -d= -f2-)`,
    `fi`,
    `[ -n "$H" ] || H=${HERMES_DEFAULT_HOME}`,
  ].join("\n");
}

/** One node:sqlite query inside the container, with args already shell-quoted. */
function hermesContainerQueryCmd(nodeScript, quotedArgs) {
  return [
    hermesHomeLookupShell(),
    `${HERMES_NODE} --no-warnings -e '${nodeScript}' "$H" ${quotedArgs.join(" ")}`,
  ].join("\n");
}

/** The inner `sh -c`: source the gateway env, then exec the Hermes TUI on one session. */
function hermesScreenInner(resumeId, screenId) {
  return [
    `GW=$(pgrep -f 'gateway run' | head -1)`,
    `if [ -n "$GW" ]; then`,
    `  ENVSH="/tmp/od-henv.$$"`,
    `  ${HERMES_NODE} --no-warnings -e '${HERMES_ENV_TO_SH_JS}' "$GW" > "$ENVSH" 2>/dev/null || true`,
    `  . "$ENVSH"`,
    `  rm -f "$ENVSH"`,
    `  HERMES_PYTHON=$(tr '\\0' '\\n' < /proc/$GW/cmdline 2>/dev/null | head -1)`,
    `  export HERMES_PYTHON`,
    `fi`,
    `export HERMES_PYTHON_SRC_ROOT=${HERMES_SRC_ROOT}`,
    `export HERMES_CWD=/work`,
    `export HERMES_TUI_CWD=/work`,
    `export HERMES_TUI_RESUME=${shQuote(resumeId)}`,
    `export TERM=xterm-256color`,
    `export COLORTERM=truecolor`,
    `stty -echo -echoctl cols ${TUI_COLS} rows ${TUI_ROWS} 2>/dev/null`,
    `cd ${HERMES_SRC_ROOT}/ui-tui || exit 1`,
    `mkdir -p /tmp/od-screen-${screenId}`,
    `echo $$ > /tmp/od-screen-${screenId}/pid`,
    `exec node dist/entry.js ${HERMES_DRIVER_MARKER}`,
  ].join("\n");
}

/** Run the Hermes TUI capture argv for a resolved session id. */
function hermesScreenArgv(containerName, resumeId, screenId) {
  return ["-q", "/dev/null", "docker", "exec", "-it", containerName, "sh", "-c", hermesScreenInner(resumeId, screenId)];
}

/** Kill only THIS capture's in-container TUI (its own pidfile), never a sibling. */
async function hermesScreenCleanup(containerName, exec, screenId) {
  const pidDir = `/tmp/od-screen-${screenId}`;
  const killCmd = [
    `P=$(cat ${shQuote(`${pidDir}/pid`)} 2>/dev/null || true)`,
    `if [ -n "$P" ]; then`,
    `  for c in $(pgrep -P "$P" 2>/dev/null); do kill -9 "$c" 2>/dev/null || true; done`,
    `  kill "$P" 2>/dev/null || true`,
    `  sleep 0.2`,
    `  kill -9 "$P" 2>/dev/null || true`,
    `fi`,
    `rm -rf ${shQuote(pidDir)}`,
  ].join("; ");
  await exec(["docker", "exec", "-i", containerName, "sh", "-c", killCmd]);
}

/** Read-only child-session lookup through `docker exec` + node:sqlite. */
async function resolveHermesChildSidLive(containerName, exec, helperId) {
  try {
    const cmd = hermesContainerQueryCmd(HERMES_CHILD_SID_JS, [shQuote(helperId)]);
    const res = await exec(["docker", "exec", "-i", containerName, "sh", "-c", cmd]);
    if (!res || res.code !== 0) return null;
    const sid = String(res.stdout ?? "").trim().split(/\s+/)[0] ?? "";
    return sid || null;
  } catch {
    return null;
  }
}

/** Read-only message_count poll for a child session through `docker exec` + node:sqlite. */
async function readHermesMessageCountLive(containerName, exec, childSid) {
  try {
    const cmd = hermesContainerQueryCmd(HERMES_MESSAGE_COUNT_JS, [shQuote(childSid)]);
    const res = await exec(["docker", "exec", "-i", containerName, "sh", "-c", cmd]);
    if (!res || res.code !== 0) return null;
    const out = String(res.stdout ?? "").trim();
    if (!out) return null;
    const n = Number(out);
    return Number.isFinite(n) ? n : null;
  } catch {
    return null;
  }
}

/** Read-only child message rows through `docker exec` + node:sqlite. */
async function readHermesMessagesLive(containerName, exec, childSid) {
  try {
    const cmd = hermesContainerQueryCmd(HERMES_MESSAGES_JS, [shQuote(childSid)]);
    const res = await exec(["docker", "exec", "-i", containerName, "sh", "-c", cmd]);
    if (!res || res.code !== 0) return null;
    const out = String(res.stdout ?? "").trim();
    if (!out) return [];
    const parsed = JSON.parse(out);
    return Array.isArray(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

/** Host-side path of an ended cell's Hermes state.db. */
async function hermesStateDbPath(runsRoot, runDir, sequenceIndex) {
  const cell = await cellDirForRun(runsRoot, runDir, sequenceIndex);
  if (!cell) return null;
  return join(runsRoot, cell.cellDir, "hermes-home", "state.db");
}

/** Read-only host query for the helper's child session id (ended cell). */
function queryHermesChildSidHost(dbPath, helperId) {
  let db = null;
  try {
    db = new DatabaseSync(dbPath, { readOnly: true });
    const row = db.prepare(HERMES_CHILD_SID_SQL).get(helperId);
    return row && row.id ? String(row.id) : null;
  } catch {
    return null;
  } finally {
    try {
      db?.close();
    } catch {
      // already closed
    }
  }
}

/** Read-only host query for a child session's messages (ended cell). */
function queryHermesMessagesHost(dbPath, childSid) {
  let db = null;
  try {
    db = new DatabaseSync(dbPath, { readOnly: true });
    return db
      .prepare("SELECT role, content, timestamp FROM messages WHERE session_id = ? ORDER BY timestamp ASC")
      .all(childSid);
  } catch {
    return null;
  } finally {
    try {
      db?.close();
    } catch {
      // already closed
    }
  }
}

/**
 * The Hermes lead screen: the shipped TUI inside the cell container, attached to
 * the gateway process's env, resuming the lead session. Launched with the
 * `hermes-driver.mjs` argv marker so the pre-grade sweep exempts it; the TUI
 * ignores the extra argv. Live-attaches to the gateway, so nothing to watch.
 *
 * @param {{ sessionId: string, containerName?: string|null, exec?: Function|null }} args
 * @returns {CaptureSpec}
 */
export function hermesLeadScreen({ sessionId, containerName, exec }) {
  return {
    target: "container",
    async prepare() {
      if (!containerName || typeof exec !== "function") {
        throw new Error("hermesLeadScreen: containerName and exec are required");
      }
      const screenId = randomUUID().replace(/-/g, "");
      return {
        argv: hermesScreenArgv(containerName, sessionId, screenId),
        env: process.env,
        home: null,
        cleanup: async () => {
          await hermesScreenCleanup(containerName, exec, screenId);
        },
      };
    },
    async refresh() {
      return { changed: false };
    },
  };
}

/**
 * The Hermes helper screen: resolve live.jsonl's subagent id to the child
 * Hermes session id in state.db, then open the same TUI on that child session
 * (idle replay; the shipped gateway refuses `lazy`). `refresh` polls the child
 * row's message_count so the caller can relaunch on a new step.
 *
 * @param {{ agentId: string, sessionId?: string|null, containerName?: string|null, exec?: Function|null }} args
 * @returns {CaptureSpec}
 */
export function hermesHelperScreen({ agentId, sessionId, containerName, exec }) {
  void sessionId; // the child sid is derived from agentId + state.db, not the lead sid
  let childSid = null;
  let lastMessageCount = null;
  return {
    target: "container",
    async prepare() {
      if (!containerName || typeof exec !== "function") {
        throw new Error("hermesHelperScreen: containerName and exec are required");
      }
      childSid = await resolveHermesChildSidLive(containerName, exec, agentId);
      if (!childSid) {
        throw new Error(`hermesHelperScreen: no child session for helper ${agentId}`);
      }
      if (childSid) {
        const launchCount = await readHermesMessageCountLive(containerName, exec, childSid);
        if (launchCount !== null) lastMessageCount = launchCount;
      }
      const screenId = randomUUID().replace(/-/g, "");
      return {
        argv: hermesScreenArgv(containerName, childSid, screenId),
        env: process.env,
        home: null,
        cleanup: async () => {
          await hermesScreenCleanup(containerName, exec, screenId);
        },
      };
    },
    async refresh() {
      if (!containerName || typeof exec !== "function") return { changed: false };
      if (!childSid) {
        childSid = await resolveHermesChildSidLive(containerName, exec, agentId);
        if (!childSid) return { changed: false };
      }
      const count = await readHermesMessageCountLive(containerName, exec, childSid);
      if (count === null) return { changed: false };
      // The first successful read establishes the baseline: opening the screen
      // is not a step change, so it never triggers a spurious reload.
      if (lastMessageCount === null) {
        lastMessageCount = count;
        return { changed: false };
      }
      const changed = count !== lastMessageCount;
      lastMessageCount = count;
      return { changed };
    },
  };
}

// ── pi container screen + helper text ────────────────────────────────────────

const PI_AGENT_DIR = "/home/worker/.pi/agent";
const PI_SESSIONS_GLOB = `${PI_AGENT_DIR}/sessions/--work--/*.jsonl`;
const PI_BUNDLE =
  "/usr/local/lib/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js";

const PI_LATEST_SESSION_CMD = `ls -t ${PI_SESSIONS_GLOB} | head -1`;
const PI_READ_LATEST_SESSION_CMD = `${PI_LATEST_SESSION_CMD} | xargs cat`;
const PI_SESSION_SIGNATURE_CMD = `${PI_LATEST_SESSION_CMD} | xargs stat -c '%Y %s'`;

/** Parse a JSONL text into entry objects, skipping blank/partial lines. */
function parseJsonl(text) {
  const entries = [];
  for (const line of String(text ?? "").split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    try {
      entries.push(JSON.parse(trimmed));
    } catch {
      // a partial last line while the file is being written
    }
  }
  return entries;
}

/** Recursively collect `*.jsonl` paths under a directory. */
async function listJsonlFiles(root) {
  const files = [];
  async function walk(dir) {
    let entries;
    try {
      entries = await readdir(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const p = join(dir, entry.name);
      if (entry.isDirectory()) await walk(p);
      else if (entry.isFile() && entry.name.endsWith(".jsonl")) files.push(p);
    }
  }
  await walk(root);
  return files;
}

/** An ended cell's exported lead Pi session text (newest session file). */
async function readEndedPiSession(runsRoot, runDir, sequenceIndex) {
  const cell = await cellDirForRun(runsRoot, runDir, sequenceIndex);
  if (!cell) return null;
  const files = await listJsonlFiles(join(runsRoot, cell.cellDir, "pi-session", "sessions"));
  let newest = null;
  let newestMtime = -Infinity;
  for (const file of files) {
    try {
      const st = await stat(file);
      if (st.mtimeMs >= newestMtime) {
        newestMtime = st.mtimeMs;
        newest = file;
      }
    } catch {
      // vanished between listing and stat
    }
  }
  if (!newest) return null;
  try {
    return await readFile(newest, "utf8");
  } catch {
    return null;
  }
}

/** Live lead session text via `docker exec cat`, else the ended export. */
async function readPiLeadSessionText({ containerName, exec, runsRoot, runDir, sequenceIndex }) {
  if (containerName && typeof exec === "function") {
    try {
      const res = await exec([
        "docker",
        "exec",
        "-i",
        containerName,
        "sh",
        "-c",
        PI_READ_LATEST_SESSION_CMD,
      ]);
      if (res && res.code === 0 && typeof res.stdout === "string" && res.stdout.length > 0) {
        return res.stdout;
      }
    } catch {
      // container gone: fall through to the exported session
    }
  }
  return readEndedPiSession(runsRoot, runDir, sequenceIndex);
}

/** The lead session's `model_change` entry, or null when absent/unparsable. */
function parsePiModelChange(line) {
  if (!line) return null;
  try {
    const entry = JSON.parse(line);
    const provider = typeof entry?.provider === "string" && entry.provider ? entry.provider : null;
    const modelId = typeof entry?.modelId === "string" && entry.modelId ? entry.modelId : null;
    return provider && modelId ? { provider, modelId } : null;
  } catch {
    return null;
  }
}

/** The latest top-level assistant message's provider/model, or null. */
function parsePiAssistantModel(line) {
  if (!line) return null;
  try {
    const entry = JSON.parse(line);
    const msg = entry?.message;
    const provider = typeof msg?.provider === "string" && msg.provider ? msg.provider : null;
    const model = typeof msg?.model === "string" && msg.model ? msg.model : null;
    return provider && model ? { provider, modelId: model } : null;
  } catch {
    return null;
  }
}

/**
 * The Pi lead read-along screen: a private copy of the run's newest lead
 * session + private agent dir declaring the session's own provider/model at a
 * dead baseUrl (suppresses the restore warning), opened with the FULL bundle
 * path so the pre-grade sweep exempts it. `refresh` watches the run session's
 * mtime/size; a changed session means reload (a fresh `prepare` copy).
 *
 * @param {{ sessionId?: string|null, containerName?: string|null, exec?: Function|null }} args
 * @returns {CaptureSpec}
 */
export function piLeadScreen({ sessionId, containerName, exec }) {
  void sessionId; // the screen finds its own newest lead session file
  let lastSig = null;
  return {
    target: "container",
    async prepare() {
      if (!containerName || typeof exec !== "function") {
        throw new Error("piLeadScreen: containerName and exec are required");
      }
      const privateDir = `/tmp/od-screen-${randomUUID().replace(/-/g, "")}`;
      const agentDir = `${privateDir}/agent`;
      const sessionCopy = `${privateDir}/s.jsonl`;
      const cleanup = async () => {
        await exec([
          "docker",
          "exec",
          "-i",
          containerName,
          "sh",
          "-c",
          `rm -rf ${shQuote(privateDir)}`,
        ]);
      };
      try {
        const newestRes = await exec([
          "docker",
          "exec",
          "-i",
          containerName,
          "sh",
          "-c",
          PI_LATEST_SESSION_CMD,
        ]);
        const newest = String(newestRes?.stdout ?? "").trim();
        if (!newestRes || newestRes.code !== 0 || !newest) {
          throw new Error("piLeadScreen: no lead session file in the container");
        }

        const copyCmd =
          `mkdir -p ${shQuote(agentDir)} && cp ${shQuote(newest)} ${shQuote(sessionCopy)}`;
        const copyRes = await exec([
          "docker",
          "exec",
          "-i",
          containerName,
          "sh",
          "-c",
          copyCmd,
        ]);
        if (!copyRes || copyRes.code !== 0) {
          throw new Error(
            `piLeadScreen: could not copy session: ${String(copyRes?.stderr ?? "").trim()}`,
          );
        }

        let model = null;
        try {
          const mcRes = await exec([
            "docker",
            "exec",
            "-i",
            containerName,
            "sh",
            "-c",
            `grep -m1 '"type":"model_change"' ${shQuote(sessionCopy)}`,
          ]);
          if (mcRes && mcRes.code === 0) model = parsePiModelChange(String(mcRes.stdout ?? "").trim());
        } catch {
          // no parsed model: leave models.json absent (restore warning is the fallback)
        }

        if (!model) {
          // No model_change line: derive provider/model from the latest top-level
          // assistant message, so the private models.json is still written (the
          // dead baseUrl keeps the screen making zero model requests).
          try {
            const amRes = await exec([
              "docker",
              "exec",
              "-i",
              containerName,
              "sh",
              "-c",
              `grep '"message":{"role":"assistant"' ${shQuote(sessionCopy)} | tail -1`,
            ]);
            if (amRes && amRes.code === 0) {
              model = parsePiAssistantModel(String(amRes.stdout ?? "").trim());
            }
          } catch {
            // still no model: leave models.json absent (restore warning is the fallback)
          }
        }

        if (model) {
          const models = {
            providers: {
              [model.provider]: {
                baseUrl: "http://127.0.0.1:1/v1",
                api: "openai-completions",
                apiKey: "dead-placeholder",
                models: [
                  {
                    id: model.modelId,
                    contextWindow: 200000,
                    maxTokens: 32000,
                    reasoning: true,
                  },
                ],
              },
            },
          };
          const settings = { defaultProvider: model.provider, defaultModel: model.modelId };
          const writeCmd = [
            `printf '%s\\n' ${shQuote(JSON.stringify(models))} > ${shQuote(`${agentDir}/models.json`)}`,
            `printf '%s\\n' ${shQuote(JSON.stringify(settings))} > ${shQuote(`${agentDir}/settings.json`)}`,
          ].join(" && ");
          const writeRes = await exec([
            "docker",
            "exec",
            "-i",
            containerName,
            "sh",
            "-c",
            writeCmd,
          ]);
          if (!writeRes || writeRes.code !== 0) {
            throw new Error(
              `piLeadScreen: could not write private model settings: ${String(writeRes?.stderr ?? "").trim()}`,
            );
          }
        }

        const inner = [
          `stty -echo -echoctl cols ${TUI_COLS} rows ${TUI_ROWS} 2>/dev/null`,
          `export PI_CODING_AGENT_DIR=${shQuote(agentDir)} PI_OFFLINE=1 TERM=xterm-256color COLORTERM=truecolor`,
          `cd /work || exit 1`,
          `exec node ${PI_BUNDLE} --session ${shQuote(sessionCopy)}`,
        ].join("; ");

        return {
          argv: ["-q", "/dev/null", "docker", "exec", "-it", containerName, "sh", "-c", inner],
          env: process.env,
          home: null,
          cleanup,
        };
      } catch (err) {
        try {
          await cleanup();
        } catch {
          // best effort
        }
        throw err;
      }
    },
    async refresh() {
      if (!containerName || typeof exec !== "function") return { changed: false };
      try {
        const res = await exec([
          "docker",
          "exec",
          "-i",
          containerName,
          "sh",
          "-c",
          PI_SESSION_SIGNATURE_CMD,
        ]);
        if (!res || res.code !== 0) return { changed: false };
        const sig = String(res.stdout ?? "").trim();
        if (!sig) return { changed: false };
        // The first successful signature read establishes the baseline: opening
        // the screen is not a session change, so it never triggers a reload.
        if (lastSig === null) {
          lastSig = sig;
          return { changed: false };
        }
        const changed = sig !== lastSig;
        lastSig = sig;
        return { changed };
      } catch {
        return { changed: false };
      }
    },
  };
}

/** Split `<toolCallId>#<place>` at the LAST `#`. */
function splitPiHelperId(agentId) {
  const raw = String(agentId ?? "");
  const at = raw.lastIndexOf("#");
  if (at < 0) return { callId: raw, place: null };
  const callId = raw.slice(0, at);
  const placeStr = raw.slice(at + 1);
  if (!/^\d+$/.test(placeStr)) return { callId, place: null };
  return { callId, place: Number.parseInt(placeStr, 10) };
}

/** Find the subagent toolResult entry's result for one place. */
function findPiHelperResult(entries, callId, place) {
  let found = null;
  for (const entry of entries) {
    if (!entry || typeof entry !== "object") continue;
    const msg =
      entry.message && typeof entry.message === "object" ? entry.message : entry;
    if (!msg || msg.role !== "toolResult" || msg.toolCallId !== callId) continue;
    const details = msg.details ?? entry.details;
    const results = details && Array.isArray(details.results) ? details.results : null;
    if (!results || place === null || place < 0 || place >= results.length) continue;
    const result = results[place];
    if (!result || typeof result !== "object") continue;
    found = { result, entryTs: msg.timestamp ?? entry.timestamp ?? null };
  }
  return found;
}

/** The human text of one Pi helper message (role/content/toolCall blocks). */
function piMessageText(msg) {
  if (!msg || typeof msg !== "object") return "";
  const content = msg.content ?? msg.text;
  if (typeof content === "string") return content;
  if (Array.isArray(content)) {
    const parts = [];
    for (const block of content) {
      if (typeof block === "string") {
        parts.push(block);
        continue;
      }
      if (!block || typeof block !== "object") continue;
      if (typeof block.text === "string") parts.push(block.text);
      else if (typeof block.thinking === "string") parts.push(block.thinking);
      else if (block.type === "toolCall" || block.type === "tool_use") {
        parts.push(`${block.name ?? "tool"}(${JSON.stringify(block.arguments ?? block.input ?? {})})`);
      } else {
        parts.push(JSON.stringify(block));
      }
    }
    return parts.join("\n");
  }
  if (content !== undefined && content !== null) {
    return typeof content === "object" ? JSON.stringify(content) : String(content);
  }
  return "";
}

/** One text row for a Pi helper message, carrying its result's metadata. */
function piHelperMessageRow(msg, result, entryTs) {
  if (!msg || typeof msg !== "object") return null;
  const row = {
    role: msg.role ?? null,
    text: piMessageText(msg),
    content: msg.content ?? null,
    agent: result.agent ?? null,
    task: result.task ?? null,
    status: result.status ?? null,
    model: result.model ?? null,
    usage: result.usage ?? null,
  };
  const ts = msg.timestamp ?? entryTs;
  if (ts !== undefined && ts !== null) row.timestamp = ts;
  if (msg.usage !== undefined && msg.usage !== null) row.messageUsage = msg.usage;
  return row;
}

/**
 * Pi helper text: a helper runs `--no-session`, so its steps exist only in the
 * lead's session JSONL — the `subagent` toolResult's
 * `details.results[place].messages[]`. `agentId` is `<toolCallId>#<place>`.
 *
 * @param {{ runsRoot: string, runDir: string, sequenceIndex: number, agentId: string,
 *           containerName?: string|null, exec?: Function|null }} args
 * @returns {TextSpec}
 */
export function piHelperText({
  runsRoot,
  runDir,
  sequenceIndex,
  agentId,
  containerName = null,
  exec = null,
}) {
  return {
    source: "pi-session",
    async read() {
      const heartbeatAgeMs = await cellHeartbeatAge({ runsRoot, runDir, sequenceIndex });
      const running =
        heartbeatAgeMs !== null && heartbeatAgeMs < STALL_THRESHOLD_S * 1000;
      const { callId, place } = splitPiHelperId(agentId);
      const text = await readPiLeadSessionText({
        containerName,
        exec,
        runsRoot,
        runDir,
        sequenceIndex,
      });
      if (!text || !callId || place === null) {
        return { rows: [], available: false, running, lead: false };
      }
      const entries = parseJsonl(text);
      const found = findPiHelperResult(entries, callId, place);
      if (!found) {
        return { rows: [], available: false, running, lead: false };
      }
      const messages = Array.isArray(found.result.messages) ? found.result.messages : [];
      const rows = [];
      for (const msg of messages) {
        const row = piHelperMessageRow(msg, found.result, found.entryTs);
        if (row) rows.push(row);
      }
      return { rows, available: true, running, lead: false };
    },
  };
}

/**
 * Hermes helper text: the child session's `messages` rows from state.db,
 * read-only — live through `docker exec` + node:sqlite, ended through the
 * exported state.db on the host. Fails gracefully when neither is reachable.
 *
 * @param {{ runsRoot: string, runDir: string, sequenceIndex: number, agentId: string,
 *           sessionId?: string|null, containerName?: string|null, exec?: Function|null }} args
 * @returns {TextSpec}
 */
export function hermesHelperText({
  runsRoot,
  runDir,
  sequenceIndex,
  agentId,
  sessionId,
  containerName = null,
  exec = null,
}) {
  void sessionId; // child sid is derived from agentId + state.db
  return {
    source: "hermes-state-db",
    async read() {
      let childSid = null;
      let rawRows = null;
      let readLive = false;

      if (containerName && typeof exec === "function") {
        childSid = await resolveHermesChildSidLive(containerName, exec, agentId);
        if (childSid) {
          const liveRows = await readHermesMessagesLive(containerName, exec, childSid);
          if (Array.isArray(liveRows)) {
            rawRows = liveRows;
            readLive = true;
          }
        }
      }

      if (!readLive) {
        const dbPath = await hermesStateDbPath(runsRoot, runDir, sequenceIndex);
        if (dbPath) {
          if (!childSid) childSid = queryHermesChildSidHost(dbPath, agentId);
          if (childSid) rawRows = queryHermesMessagesHost(dbPath, childSid);
        }
      }

      const heartbeatAgeMs = await cellHeartbeatAge({ runsRoot, runDir, sequenceIndex });
      const running =
        heartbeatAgeMs !== null && heartbeatAgeMs < STALL_THRESHOLD_S * 1000;
      const rows = (Array.isArray(rawRows) ? rawRows : []).map((row) => ({
        role: row.role ?? null,
        text: row.content === null || row.content === undefined ? "" : String(row.content),
        timestamp: row.timestamp ?? null,
      }));
      return { rows, available: Boolean(childSid), running, lead: false };
    },
  };
}

// ── the resolver ─────────────────────────────────────────────────────────────

/**
 * Answer how to open ONE agent's screen: the harness's CaptureSpec for a
 * screen harness, else the safe "steps as recorded today" TextSpec fallback.
 * A helper is addressed by its own agentId; the lead resolves its session id
 * from the cell.start record. serveUrl/password are taken as given when passed
 * and otherwise read from the cell (cellServeUrl / cellServePassword).
 *
 * @param {{ runsRoot: string, runDir: string, sequenceIndex: number, agentId?: string|null,
 *           bin: string, serveUrl?: string|null, password?: string|null,
 *           containerName?: string|null, exec?: Function|null, running?: boolean }} args
 * @returns {Promise<ScreenAnswer>}
 */
export async function resolveScreen({
  runsRoot,
  runDir,
  sequenceIndex,
  agentId = null,
  bin,
  serveUrl,
  password,
  containerName = null,
  exec = null,
  running = true,
}) {
  const harness = await harnessNameFor(runsRoot, runDir, sequenceIndex);
  const helperView = await cellHelperView(runsRoot, runDir, sequenceIndex);
  const leadSessionId =
    isLead(agentId) || harness === "hermes" || harness === "pi"
      ? await cellSessionId(runsRoot, runDir, sequenceIndex)
      : null;
  const sessionId = isLead(agentId) ? leadSessionId : agentId;
  const canScreen = Boolean(containerName) && typeof exec === "function";
  const textAnswer = (text) => ({
    mode: "text",
    harness,
    helperView,
    sessionId,
    target: null,
    capture: null,
    refresh: null,
    text,
  });
  const screenAnswer = (capture) => ({
    mode: "screen",
    harness,
    helperView,
    sessionId,
    target: "container",
    capture,
    refresh: capture.refresh,
    text: null,
  });

  if (harness === "opencode") {
    if (!running) {
      const hasRecord = existsSync(agentEventsPath(runsRoot, runDir));
      return hasRecord
        ? textAnswer(agentEventsText({ runsRoot, runDir, sequenceIndex, agentId }))
        : {
            mode: "none",
            harness,
            helperView,
            sessionId,
            target: null,
            capture: null,
            refresh: null,
            text: null,
          };
    }
    const url = serveUrl ?? (await cellServeUrl(runsRoot, runDir, sequenceIndex));
    const pass = password ?? (await cellServePassword(runsRoot, runDir, sequenceIndex));
    const capture = opencodeCapture({ bin, serveUrl: url, sessionId, password: pass });
    return {
      mode: "screen",
      harness,
      helperView,
      sessionId,
      target: "host",
      capture,
      refresh: capture.refresh,
      text: null,
    };
  }

  if (harness === "hermes") {
    if (isLead(agentId)) {
      if (canScreen) {
        return screenAnswer(hermesLeadScreen({ sessionId, containerName, exec }));
      }
      return textAnswer(agentEventsText({ runsRoot, runDir, sequenceIndex, agentId }));
    }
    if (canScreen) {
      return screenAnswer(
        hermesHelperScreen({ agentId, sessionId: leadSessionId, containerName, exec }),
      );
    }
    return textAnswer(
      hermesHelperText({
        runsRoot,
        runDir,
        sequenceIndex,
        agentId,
        sessionId: leadSessionId,
        containerName,
        exec,
      }),
    );
  }

  if (harness === "pi") {
    if (isLead(agentId)) {
      if (canScreen) {
        return screenAnswer(piLeadScreen({ sessionId, containerName, exec }));
      }
      return textAnswer(agentEventsText({ runsRoot, runDir, sequenceIndex, agentId }));
    }
    return textAnswer(
      piHelperText({ runsRoot, runDir, sequenceIndex, agentId, containerName, exec }),
    );
  }

  // Unknown or no persisted harness: the steps as recorded today.
  return textAnswer(agentEventsText({ runsRoot, runDir, sequenceIndex, agentId }));
}
