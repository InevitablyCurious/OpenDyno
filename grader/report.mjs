#!/usr/bin/env node
import { spawnWithDeadline } from "./lib/runner.mjs";
import { describeWorkers, insufficientResources } from "./lib/workers.mjs";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  foldGateResults,
  gateInScope,
  layerVerdict,
  loadRoster,
  makeMatcher,
} from "./gate-results.mjs";
import { runConformancePhase } from "./lib/conformance.mjs";
import { runBackendPhase } from "./lib/backend.mjs";
import { runFrontendPhase } from "./lib/frontend.mjs";
import { runPiecesPhase } from "./lib/pieces.mjs";
import { dedupeProblems, dedupeStrings, stripAnsi, truncate } from "./lib/parse.mjs";
import { loadLayerMap } from "./roster.mjs";
import { pagePartNeeded, pageGateIds, PAGE_BUDGET_MARKER } from "./lib/page-part.mjs";

export const GATES_DIR = path.dirname(fileURLToPath(import.meta.url));

// ── NOTICES — this runner speaking for itself ────────────────────────────────
//
// The harness spawns this process and streams its stdout, so it COULD parse
// what it sees and relay it. That is the pattern the backend feed exists to
// replace: a consumer recovering by regex what a producer could have stated.
// The runner knows what happened to its own workers; it says so directly.
//
// The seam is `BENCH_LIVE_STREAM`, the same one a third-party backend gets.
// UNSET MEANS NO TELEMETRY IS WANTED — carry on, do not error: a gate run must
// never depend on a stream being there.
//
// NEVER THROWS, and never on the grading path. Telemetry about a failure must
// not become a second failure, and an unwritable stream costs a row on a feed,
// never a measurement.
const LIVE_STREAM_PATH = String(process.env.BENCH_LIVE_STREAM ?? "").trim();

export function notice(source, event, { level = "info", detail = null } = {}) {
  if (!LIVE_STREAM_PATH) return false;
  try {
    const rec = { v: 1, ts: Date.now(), kind: "notice", source, event, level };
    // Nulls are DROPPED, not written — a null on the wire cannot be told apart
    // from "this producer does not set that field", and absence is a state
    // everywhere else on this stream.
    if (detail !== null && detail !== undefined) rec.detail = detail;
    fs.appendFileSync(LIVE_STREAM_PATH, `${JSON.stringify(rec)}\n`, "utf8");
    return true;
  } catch {
    return false;
  }
}

function argValue(flag) {
  const idx = process.argv.indexOf(flag);
  if (idx < 0) {
    return null;
  }
  const next = process.argv[idx + 1];
  return next && !next.startsWith("--") ? next : null;
}

// PREFLIGHT ASKS THE CONTAINER, not the host: only the container knows what it
// has been given. `--resources` reports and exits, running no gates.
if (process.argv.includes("--resources")) {
  const shortfallNow = insufficientResources();
  process.stdout.write(`${describeWorkers()}\n`);
  if (shortfallNow) {
    process.stderr.write(`${shortfallNow}\n`);
    process.exit(1);
  }
  process.exit(0);
}

const targetArg = argValue("--target");
const outArg = argValue("--out");
const rosterArg = argValue("--roster");
const attemptArg = argValue("--attempt");

// ── LAYERS — grade a prefix of the suite ─────────────────────────────────────
//
// `--layer N` grades layers 1..N and reports every gate above N as
// `not_graded` (never `fail`): it did not fail, it was not asked. The layer of
// a gate is authored once in grader/layers.json and stamped onto the roster
// (roster.mjs), so the selector never carries a second copy of that map.
const layerArg = argValue("--layer");
const layerParsed = layerArg == null ? null : Number.parseInt(layerArg, 10);
if (layerArg != null && !(Number.isInteger(layerParsed) && layerParsed >= 1 && layerParsed <= 3)) {
  process.stderr.write(`[report] invalid --layer ${JSON.stringify(layerArg)}: must be 1, 2, or 3\n`);
  process.exit(2);
}
const LAYER = layerParsed;

// ── CHECKS — grade an explicit set of gates ─────────────────────────────────
//
// `--checks G01,F20,REQ-BIND/boot` grades exactly the named gates and reports
// every other gate as `not_graded` (never `fail`): it did not fail, it was not
// asked. A token is one of the three roster identities a reader can quote — a
// bare token that names exactly one test (`G01`), the slug id
// (`backend/gates-01-08.test.ts::[G01] …`), or a conformance REQ key
// (`REQ-BIND/boot`, or a template such as `REQ-STATE/state.{x}`).
//
// `--checks-file <path>` grades the ids in that file, one per line, trimmed.
// It is the unambiguous form for an id whose own text contains a comma (a
// vitest title like "…no off, no bar, and none in winner home"), where the
// comma form would split one id into several. Blank lines are ignored; an
// empty file is refused, exactly like a bare `--checks`.
//
// A PRESENT SELECTOR THAT NAMES NOTHING IS AN ERROR, NEVER A FULL GRADE. This
// process reads only the flags it asks for (`argValue`), so a selector nobody
// validated falls through to "no scope" and grades everything — the exact
// opposite of what was asked, with a confident verdict attached. A bare
// `--checks` (no value) is refused here; an unknown id is refused once the
// roster is loaded, because resolving an id needs the roster.
const checksFilePresent = process.argv.includes("--checks-file");
const checksFileArg = argValue("--checks-file");
const checksPresent = process.argv.includes("--checks");
const checksArg = argValue("--checks");
let CHECK_SET = null;

if (checksFilePresent && checksPresent) {
  process.stderr.write(
    "[report] pass exactly one of --checks or --checks-file, never both — this is never a full grade\n",
  );
  process.exit(2);
}

if (checksFilePresent) {
  if (checksFileArg == null) {
    process.stderr.write(
      "[report] --checks-file needs a path to a file listing one check id per line — this is never a full grade\n",
    );
    process.exit(2);
  }
  let fileText;
  try {
    fileText = fs.readFileSync(checksFileArg, "utf8");
  } catch (error) {
    process.stderr.write(
      `[report] --checks-file ${JSON.stringify(checksFileArg)} is unreadable: ${error?.message ?? error} — this is never a full grade\n`,
    );
    process.exit(2);
  }
  const tokens = fileText
    .split(/\r?\n/)
    .map((token) => token.trim())
    .filter((token) => token.length > 0);
  if (tokens.length === 0) {
    process.stderr.write(
      `[report] --checks-file ${JSON.stringify(checksFileArg)} names no check ids: expected one id per line — this is never a full grade\n`,
    );
    process.exit(2);
  }
  CHECK_SET = new Set(tokens);
} else if (checksPresent) {
  const tokens = String(checksArg ?? "")
    .split(",")
    .map((token) => token.trim())
    .filter((token) => token.length > 0);
  if (tokens.length === 0) {
    process.stderr.write(
      `[report] --checks ${JSON.stringify(checksArg ?? "")} names no check ids: expected a `
        + "comma-separated list of gate ids — this is never a full grade\n",
    );
    process.exit(2);
  }
  CHECK_SET = new Set(tokens);
}

// THE SELECTOR THIS PASS RUNS UNDER. Both fields null is the full grade — the
// exact behaviour every existing consumer reads. One object is handed unchanged
// to the fold, the membership test and the verdict, so the three can never
// disagree about which gates were asked for.
const SCOPE = LAYER != null || CHECK_SET != null ? { layer: LAYER, checks: CHECK_SET } : null;

/**
 * Does this backend file hold at least one gate the pass is grading?
 *
 * A scoped run (the fault suite always scopes) must not boot the candidate
 * server for a file whose every gate is out of scope. Engine/AI rows grade
 * phases 1/2 — pure engine/AI gates — but the backend runner otherwise runs
 * every file in `backendTestFiles()`, so an engine row would boot servers in
 * gates-09-12 (cube state), gates-13-16 and server-path-integrity for no
 * reason. A full grade (SCOPE == null) still runs every file, exactly as before.
 */
export function backendFileSelected(file) {
  if (SCOPE == null) return true;
  return ROSTER.gates.some(
    (g) => g.phase === "backend" && g.file === file && gateInScope(g, SCOPE),
  );
}

// The layer a told problem belongs to, as layers.json places it: the check's own
// entry (a number or {layer}) — `[F03] …` → F03, `conformance:REQ-RENDER/x — …`
// → that requirement, a key ending in "/" covering its family — else the layer of
// the stage checks.json files it under. An id neither names is kept in every
// layer (1), never silently dropped.
const LAYER_MAP = LAYER == null ? null : loadLayerMap(GATES_DIR);
const STAGE_KEYS = LAYER == null
  ? []
  : (JSON.parse(fs.readFileSync(path.join(GATES_DIR, "checks.json"), "utf8")).stages ?? []).map((st) => ({
      stage: String(st.stage),
      keys: (st.checks ?? []).map(String),
    }));
const layerValue = (v) => (typeof v === "number" ? v : typeof v?.layer === "number" ? v.layer : null);
function problemLayer(check) {
  const raw = String(check ?? "");
  const id = /^\[([A-Z]+\d+)\]/.exec(raw)?.[1] ?? /(?:^|:)(REQ-[A-Z]+\/[^\s—]*)/.exec(raw)?.[1];
  if (!id) return 1;
  const own = layerValue(LAYER_MAP.checks[id]);
  if (own != null) return own;
  let best = null;
  for (const [key, v] of Object.entries(LAYER_MAP.checks)) {
    if (key.endsWith("/") && id.startsWith(key) && (best == null || key.length > best[0].length)) best = [key, v];
  }
  if (best && layerValue(best[1]) != null) return layerValue(best[1]);
  for (const { stage, keys } of STAGE_KEYS) {
    if (keys.some((k) => k === id || (k.endsWith("/") && id.startsWith(k)))) {
      const v = layerValue(LAYER_MAP.stages?.[stage]);
      if (v != null) return v;
    }
  }
  return 1;
}

// ── WHICH GATE A TOLD CHECK NAMES ───────────────────────────────────────────
//
// `problems[]` and `failed_gates[]` carry check STRINGS, not roster rows, and
// the phases shape them differently:
//   conformance  "conformance:REQ-RENDER/die — the dice are drawn after a roll"
//                (the REQ key, then the description the pregate wrote)
//   backend/page "[G20] the AI accepts a take"  (the bracket token, then the
//                test's own title, as vitest/playwright report it)
// Resolving that string back to a roster gate is what lets a check-id selector
// scope both lists. An id that names no gate is kept IN SCOPE — the same
// conservative `return 1` problemLayer has always used for an id no layer names
// — because a scoped run must never hide a finding it cannot classify.
const CHECK_TOKEN_RE = /^\[([A-Z]+\d+)\]/;
const CHECK_REQ_RE = /(?:^|:)(REQ-[A-Z]+\/[^\s—]*)/;

/** A title as comparable text: the bracket token removed, whitespace collapsed. */
function checkText(raw) {
  return String(raw ?? "")
    .replace(/^\s*\[[A-Z]+\d*\]\s*/, "")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
}

/**
 * The roster gate a check string names, or null.
 *
 * A bracket token names its gate only when it is unique. A reused token
 * (G03/G10/G12/G13/G14/G24/G35/E03) names several gates, so the check's own
 * text picks the one — and when it picks none, the answer is null, which keeps
 * the finding in scope rather than guessing a gate.
 */
function problemGate(check) {
  const raw = String(check ?? "");
  const token = CHECK_TOKEN_RE.exec(raw)?.[1] ?? null;
  if (token == null) return null;
  const candidates = ROSTER.gates.filter((g) => g.gate_token === token);
  if (candidates.length <= 1) return candidates[0] ?? null;
  const wanted = checkText(raw);
  const matches = candidates.filter(
    (g) => checkText(g.title) === wanted || checkText(g.test_name) === wanted,
  );
  return matches.length === 1 ? matches[0] : null;
}

/** The conformance REQ-* key a check string carries, or null. */
function checkKey(check) {
  return CHECK_REQ_RE.exec(String(check ?? ""))?.[1] ?? null;
}

const escapeForPattern = (text) => String(text).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/**
 * Is a REQ-* key covered by the requested set?
 *
 * Keyed by COVERAGE, not equality: the conformance join names 97 gates with 31
 * setup keys, three of them templates — `REQ-STATE/state.{x}` covers all 21
 * state gates. A template token is matched by substituting `{x}` for one
 * non-space run and anchoring the result, so `REQ-STATE/state.{x}` covers
 * `REQ-STATE/state.pip` and nothing in another family.
 */
function keyCovered(key) {
  if (CHECK_SET == null) return false;
  if (CHECK_SET.has(key)) return true;
  for (const token of CHECK_SET) {
    if (!token.includes("{x}")) continue;
    const pattern = `^${token.split("{x}").map(escapeForPattern).join("\\S+")}$`;
    if (new RegExp(pattern).test(key)) return true;
  }
  return false;
}

/**
 * Is this check string inside the pass's scope?
 *
 * The ONE predicate both `problems` and `failed_gates` are filtered by, so the
 * two lists can never disagree about what a scoped run told.
 */
function checkInScope(check) {
  if (SCOPE == null) return true;
  const gate = problemGate(check);
  if (gate != null) return gateInScope(gate, SCOPE);
  const key = checkKey(check);
  if (key != null && keyCovered(key)) return true;
  // A check no gate or key resolved is placed by the layer map when this pass
  // carries a layer — the authored fallback a `--layer` run has always used, and
  // the union a `--layer … --checks …` run promises (a gate in EITHER is in).
  if (SCOPE.layer != null) return problemLayer(check) <= SCOPE.layer;
  // A conformance key outside the requested set is the one case a set run can
  // classify as out: it named a gate and the pass did not ask for it.
  if (key != null) return false;
  // Unclassifiable with no layer to place it by: keep it (see the note above).
  return true;
}

/**
 * Does this finding record the debug-seam refusal?
 *
 * A build that refuses the seam fails every gate riding on it with the SAME
 * `SETUP REFUSED` marker (`/api/debug/roll` dice queue or `/api/debug/state`
 * fields). That is ONE true thing, never 87 separate failures.
 */
function isSeamRefusal(problem) {
  return typeof problem?.observed === "string" && problem.observed.includes("SETUP REFUSED");
}

/** The roster gate a refused check string names, by bracket token or REQ key. */
function seamRefusalGateId(check) {
  const gate = problemGate(check);
  if (gate) return gate.id;
  const key = checkKey(check);
  if (key != null) {
    const g = ROSTER.gates.find((r) => r.key === key);
    if (g) return g.id;
  }
  return null;
}

/**
 * Collapse every SEAM-REFUSAL problem but one, and mark the gates they failed
 * as NOT GRADED.
 *
 * A set of refusals is one line: the seam line, which the conformance phase
 * already emits in its clean `conformance:` form. The backend/frontend gates
 * that fell with it never got their subject, so they are not graded — never
 * failed. The dropped problems are spliced out of `problems` and their failed
 * gate strings out of `failedGates`, both in place (the caller owns fresh,
 * const arrays and the render-blocked pass already mutates them the same way).
 *
 * Returns the ids the fold must stamp `not_run` / `not_graded`.
 */
function collapseSeamRefusals(problems, failedGates) {
  const refused = problems.filter(isSeamRefusal);
  if (refused.length <= 1) return { refusedGateIds: new Set() };

  // KEEP ONE. The conformance line is the canonical, clean one; failing that, a
  // line that names the dice queue; failing that, whichever came first.
  const kept =
    refused.find(
      (p) => String(p.check).startsWith("conformance:") && p.observed.includes("/api/debug/roll"),
    ) ??
    refused.find((p) => p.observed.includes("/api/debug/roll")) ??
    refused[0];

  const refusedGateIds = new Set();
  const droppedChecks = new Set();
  for (const p of refused) {
    if (p === kept) continue;
    const gateId = seamRefusalGateId(p.check);
    if (gateId != null) refusedGateIds.add(gateId);
    droppedChecks.add(p.check);
  }

  // Splice in place, descending, so indices stay valid.
  for (let i = problems.length - 1; i >= 0; i -= 1) {
    if (isSeamRefusal(problems[i]) && problems[i] !== kept) problems.splice(i, 1);
  }
  for (let i = failedGates.length - 1; i >= 0; i -= 1) {
    if (droppedChecks.has(failedGates[i])) failedGates.splice(i, 1);
  }

  return { refusedGateIds };
}

/** Does this finding record a page phase that exceeded its budget? */
function isPageBudgetExceeded(problem) {
  return typeof problem?.observed === "string" && problem.observed.includes(PAGE_BUDGET_MARKER);
}

/** The page part ran over its budget: ONE line and every page-part gate NOT GRADED. */
function collapsePageBudget(problems, failedGates) {
  const exceeded = problems.filter(isPageBudgetExceeded);
  if (exceeded.length === 0) return { pageBudgetGateIds: new Set() };
  const pageBudgetGateIds = pageGateIds(ROSTER);
  const droppedChecks = new Set(exceeded.map((p) => p.check));
  for (let i = problems.length - 1; i >= 0; i -= 1) {
    if (isPageBudgetExceeded(problems[i])) problems.splice(i, 1);
  }
  for (let i = failedGates.length - 1; i >= 0; i -= 1) {
    if (droppedChecks.has(failedGates[i])) failedGates.splice(i, 1);
  }
  return { pageBudgetGateIds };
}

// Null when absent or unparseable — the phase notice omits a null `attempt`
// from its detail rather than putting one on the wire (absence is a state).
const attemptParsed = Number.parseInt(attemptArg ?? "", 10);
const ATTEMPT = Number.isNaN(attemptParsed) ? null : attemptParsed;

export const TARGET = path.resolve(
  targetArg || process.env.BENCH_TARGET || path.join(GATES_DIR, "..", "task", "backgammon", "golden"),
);
const env = {
  ...process.env,
  BENCH_TARGET: TARGET,
  // The runners are this process's own children, so the selected layer travels
  // the same way the target does — one env read, no argv duplication.
  ...(LAYER != null ? { BENCH_LAYER: String(LAYER) } : {}),
};

const nowIso = new Date().toISOString();
const defaultOut = path.join(
  GATES_DIR,
  "..",
  "runs",
  `${nowIso.replace(/[:.]/g, "-")}-report.json`,
);
const OUT_FILE = path.resolve(outArg || defaultOut);
const OUT_DIR = path.dirname(OUT_FILE);

/**
 * Per-runner log file, beside the report it explains.
 *
 * The runner's output now streams to disk WHILE it runs (lib/runner.mjs), so
 * a runner killed on its deadline still leaves a readable trace of what it
 * managed to say — the in-memory copy alone used to die with the process.
 *   "conformance"        -> conformance.log
 *   "frontend"           -> frontend.log
 *   "backend <file>"     -> backend-<slug>.log  (e.g. backend-gates-13-16.log)
 */
function phaseLogPath(label) {
  const text = String(label ?? "");
  if (text.startsWith("backend ")) {
    const file = text.slice("backend ".length);
    const slug = path
      .basename(file)
      .replace(/\.test\.ts$/, "")
      .replace(/[^a-zA-Z0-9-]/g, "-");
    return path.join(OUT_DIR, `backend-${slug}.log`);
  }
  const slug = text.replace(/[^a-zA-Z0-9-]/g, "-") || "runner";
  return path.join(OUT_DIR, `${slug}.log`);
}

// ── PER-GATE OUTCOMES (WO-GATE-ROSTER) ──────────────────────────────────────
//
// The folding logic lives in `gate-results.mjs` — pure, roster-parameterised
// and therefore directly testable. It cannot be exercised from here: running
// this file grades a real target, which boots a server on :8002 and cannot be
// done beside a live cell.
export const ROSTER = loadRoster(rosterArg);
export const MATCHER = makeMatcher(ROSTER);

// Does this pass need the pregate's browser PAGE part at all? It runs when the
// pass's SCOPE (layer ∪ checks — the same `gateInScope` membership rule the
// verdict uses) puts any conformance page-part gate in scope; a pass whose scope
// names no page check must not open a page. The pregate reads this from its own
// env because it runs as a child of this process.
env.BENCH_PAGE_NEEDED = pagePartNeeded(ROSTER, SCOPE) ? "1" : "0";
// How far the board is built, for the pieces phase: the highest piece with a check in scope (P2xx is piece 2's).
// It looks for no part of a later piece, so an unfinished page is never waited on or judged by what isn't asked yet.
// A grade of everything (no scope, as the image's own proof runs it) looks at every piece.
env.BENCH_PIECE = SCOPE == null ? "99" : String(Math.max(0, ...ROSTER.gates
  .filter((g) => g.phase === "pieces" && gateInScope(g, SCOPE))
  .map((g) => Number(/^P(\d)\d\d$/.exec(g.id ?? "")?.[1] ?? 0))));

// A LAYER RUN NEEDS LAYERS. Without them every phase is unplaceable, so a
// pass would either grade nothing or grade everything under a header claiming
// otherwise — both are a confident verdict about a scope nobody chose. Refuse
// at the door instead, with the reason on stderr.
if (LAYER != null && !ROSTER.available) {
  process.stderr.write(
    `[report] --layer requires a roster to scope the pass: ${ROSTER.reason ?? "no roster"}\n`,
  );
  process.exit(2);
}
if (LAYER != null && ROSTER.gates.some((g) => g.layer == null)) {
  process.stderr.write("[report] --layer requires a roster carrying per-gate layer (regenerate with roster.mjs); the supplied roster does not\n");
  process.exit(2);
}

// A CHECK-ID SELECTOR NEEDS GATES TO SELECT. An id nobody can resolve would
// otherwise select nothing, and a scope that selects nothing must never be
// published as a pass — `layerVerdict` refuses the empty scope, but an early,
// NAMED refusal is the honest one and it is the only place the unknown id can
// still be quoted back.
if (CHECK_SET != null) {
  if (!ROSTER.available) {
    process.stderr.write(
      `[report] the check-id selector requires a roster to resolve ids: ${ROSTER.reason ?? "no roster"}\n`,
    );
    process.exit(2);
  }
  const unknown = [...CHECK_SET].filter(
    (token) => !ROSTER.gates.some((g) => g.id === token || g.key === token),
  );
  if (unknown.length > 0) {
    process.stderr.write(
      `[report] the check-id selector names gate(s) this roster does not carry: ${unknown.join(", ")} — `
        + "a check-id selector never falls back to a full grade\n",
    );
    process.exit(2);
  }
}

/**
 * Announce the gate set a phase is about to execute.
 *
 * PER-PHASE-SET, NOT PER-TEST. `spawnPhase` below re-emits a child's output
 * only after the runner has ENDED (the live stream goes to the per-phase log
 * file, not to this stderr), so per-test hooks inside the runners would
 * arrive as a burst at phase end, which is not a live signal at all. This
 * line is written by THIS process before the child starts, so it streams
 * immediately, exactly like the existing `[report] phase=` marker that the
 * harness already republishes.
 *
 * It carries a COUNT, not 47 ids: gate identity already lives in the roster the
 * board reads, and republishing long slug ids (which contain spaces) through a
 * whitespace-delimited log line would corrupt them. The count is the one fact
 * the roster cannot supply — the runner attesting how many gates it is about to
 * execute, which is what makes roster/runner drift detectable at all.
 */
export function announceGateSet(phase) {
  if (!ROSTER.available) return;
  const count = ROSTER.gates.filter((g) => g.phase === phase).length;
  process.stderr.write(`[report] gateset phase=${phase} count=${count}\n`);
}

/**
 * Announce a phase, then run its one command.
 *
 * `[report] phase=<name> …` IS A WIRE FORMAT. The python adapter
 * (`harness/adapters/challenge.py`) parses these lines out of stderr and
 * turns them into the board's live `gate-phase-start` / `gate-phase-end`
 * events: a line WITHOUT `status=` opens the phase, one WITH it closes it.
 * A second opener for the same phase would tell the board a new phase had
 * begun, so anything spawning more than one process per phase must use
 * `spawnRunner` and keep exactly one open/close pair around the whole set.
 */
export async function spawnPhase(phase, cmd, args) {
  process.stderr.write(`\n[report] phase=${phase} target=${TARGET}\n`);
  return await spawnRunner(phase, cmd, args);
}

/**
 * Run one command inside an ALREADY-ANNOUNCED phase.
 *
 * Logs under `[report] runner=…`, which the adapter ignores — deliberately.
 * The phase boundary belongs to the caller.
 */
// ── EVERY RUNNER HAS A DEADLINE ─────────────────────────────────────────────
//
// Measured on run 1789076475: the candidate's `maxPlies` computed its used-die
// bit with `dice.indexOf(m.die)`, which returns the FIRST index of that value —
// so on doubles `[3,3,3,3]` every move set bit 0, the used mask never advanced,
// and the search never terminated. E01 spun forever.
//
// Nothing could stop it. Vitest's own `testTimeout` cannot fire against a
// SYNCHRONOUS loop — the candidate's recursion never yields, so the timer that
// would cancel it never runs (the same defect class the harness's watchdog
// comment already records). `spawnSync` then blocks with no deadline of its
// own, so the phase never returned, and the harness's 3600s whole-gate
// watchdog was the only thing left to fire. It killed the process group with
// the suite one file in.
//
// THE COST WAS THE WHOLE MEASUREMENT. Not "E01 failed" — no report was written
// at all. 118 gates, one bad function, zero scored, and the repair loop had
// nothing to tell the model because no attempt report existed.
//
// A per-runner deadline makes the blast radius one FILE. The other runners
// still execute, their gates still score, and the gates behind the wall come
// back `not_run` with a cause that names the timeout instead of vanishing.
//
// The cap is per runner, not per suite, and deliberately generous: the golden
// grades every backend file in seconds, so ten minutes is not a slow machine,
// it is code that does not return. `BENCH_RUNNER_TIMEOUT_MS` overrides it for
// a genuinely slow host.
// ── THE NUMBER, AND WHY IT IS THIS NUMBER ───────────────────────────────────
//
// A cap that can fire on a SLOW BUT CORRECT candidate manufactures a failure,
// which is worse than the hang it prevents. So it is set above the worst case a
// candidate can legitimately reach, computed from the configured per-test
// limits and the fact that everything runs serially (`workers: 1`,
// `fileParallelism: false`, `singleFork`):
//
//   conformance     65 tests, work in beforeAll, 30s   ->  ~60s
//   gates-01-08      8 tests x 60s (vitest testTimeout) ->  480s
//   gates-09-12     14 tests x 60s                      ->  840s   <- the max
//   gates-13-16      5 tests x 60s (the server gates)    ->  300s (360s with the allowance)
//   gates-14-30      3 tests x 60s (the engine, self-play) -> 180s
//   backend/edge     9 tests x 60s                      ->  540s
//   frontend        15 tests x 30s (playwright default) ->  465s
//
// Measured for scale: the golden grades all six in 14.4s; a real failing
// candidate (run 1788804359, 96/118) took 129s, because every failing assertion
// waits out its own timeout — a worse candidate is a slower suite.
//
// 900s clears the 840s worst case with room and is 7x the worst real candidate.
// Nothing legitimate reaches it; only code that does not return does.
const RUNNER_TIMEOUT_MS = (() => {
  const raw = Number(process.env.BENCH_RUNNER_TIMEOUT_MS);
  return Number.isFinite(raw) && raw > 0 ? raw : 900_000;
})();

// ── THE SUITE ALWAYS PRODUCES A REPORT ──────────────────────────────────────
//
// This is the property that was actually lost on run 1789076475, and it matters
// more than any individual gate: the harness's own 3600s watchdog killed the
// process group, so NO attempt report was written at all. Not "E01 failed" —
// nothing. 118 gates unscored, and the repair loop had nothing to tell the
// model because there was no report to read.
//
// So the suite owns a budget BELOW the harness's, and every runner's deadline
// is clamped to whatever remains of it. The arithmetic guarantee: the last
// runner cannot outlive the budget, so `report.mjs` always reaches its own
// write. The watchdog stops being the thing that ends grading.
//
// Runners that never start because the budget is gone are reported as skipped,
// with their gates `not_run` — an honest absence, never a pass and never a
// candidate failure.
const SUITE_BUDGET_MS = (() => {
  const raw = Number(process.env.BENCH_SUITE_BUDGET_MS);
  return Number.isFinite(raw) && raw > 0 ? raw : 3_300_000;
})();

const SUITE_STARTED_AT = Date.now();
const suiteRemainingMs = () => SUITE_BUDGET_MS - (Date.now() - SUITE_STARTED_AT);

// ── A BUDGET THE SIZE OF THE WORK ───────────────────────────────────────────
//
// One flat 900s for every file is the right ceiling and the wrong budget.
// `backend/gates-01-08.test.ts` takes 3ms against the golden, so 900s is
// 285,000x the reference — a candidate whose engine does not return sits there
// for fifteen minutes before anyone says so. Measured: a `for (let from = 1;
// from <= 24; from--)` typo in one candidate's `singleMoves` loops forever, and
// the suite waited out the full flat timeout to find out.
//
// So each file gets STARTUP_ALLOWANCE + its golden time x MULTIPLIER, clamped
// to the flat timeout. The allowance covers npx/vitest boot (~0.5s here, more
// on a loaded host) and is deliberately far larger than that; the multiplier
// covers a candidate that is correct but slow.
//
// CALIBRATION, against real candidates rather than taste. The worst measured
// legitimate slowdowns are in the tens: gates-13-16 went 1.63s -> 74.9s on the
// 2026-08-17 minimax-m3 cell (~46x), and G14's two gates took 87s and 151s on
// another. 1000x clears every one of those by more than an order of magnitude.
// The floor matters more than the multiplier for the fast files: it is what
// keeps a 3ms file from being handed a 3-second budget.
//
// A FILE WITH NO REFERENCE TIME KEEPS THE FLAT TIMEOUT. Never stricter than
// the behaviour before these numbers existed, so a new gate file cannot be
// failed by an omission in golden-timings.json.
const RUNNER_STARTUP_ALLOWANCE_MS = 60_000;
const RUNNER_GOLDEN_MULTIPLIER = 1000;

const GOLDEN_TIMINGS = (() => {
  try {
    const raw = fs.readFileSync(path.join(GATES_DIR, "golden-timings.json"), "utf8");
    return JSON.parse(raw)?.files ?? {};
  } catch {
    // Absent or unreadable: every file falls back to the flat timeout.
    return {};
  }
})();

// ── A FILE CANNOT LEGITIMATELY TAKE LONGER THAN ITS TESTS' OWN LIMITS ───────
//
// Every test has the vitest `testTimeout` (60s), and the file runs serially, so
// a file of N tests cannot take longer than the startup allowance plus N x 60s
// without a test being stuck past its own limit. That is the ceiling for the
// file, and it is far below the flat 900s for a small file: gates-14-30 (the
// engine's self-play, the gates that hang) holds 3 tests, 240s; gates-13-16
// holds 5, 360s. gates-09-12 holds 14, so it keeps its full 840s + allowance
// (still clamped to the flat ceiling). Counted from the file itself, so a gate
// added to a file raises its own ceiling and nothing has to be kept in step.
const VITEST_TEST_TIMEOUT_MS = 60_000;

function testCountOf(file) {
  try {
    const src = fs.readFileSync(path.join(GATES_DIR, file), "utf8");
    const n = (src.match(/\b(?:it|test)\(\s*["'`]/g) ?? []).length;
    return n > 0 ? n : null;
  } catch {
    return null;
  }
}

// ── THE ONE RUNNER THAT ISN'T A GOLDEN FILE ─────────────────────────────────
//
// Conformance is a single monolithic playwright run (workers:1), not a set of
// file-scoped vitest files, so golden-timings.json (backend/**/*.test.ts only)
// has no entry for it and `testCountOf("conformance")` would read a directory.
// Give it an explicit budget instead: a startup allowance for the spawn and the
// target boot (startServer waits ≤6 s for /health), plus a ceiling for the
// pregate work (the browser page part is itself deadlined at 26 s inside
// pregate.ts), still clamped to the flat timeout.
//
// Measured on the host: ~1 s API-only, ~2 s with the page part. But in the corpus
// re-grades (the grader's container, 16 grades at once) a healthy conformance runs
// much longer: since the pregate's own page deadline (947a897), 12 of 174 grades took
// over 60 s — a cluster at ~71.5 s, one at 104 s, two at 376 s and 642 s — and every
// one of them finished and graded. A 60 s deadline (12-11) blanked three of them
// (sweep-20261211-r37: KILLED ON A DEADLINE at 60 s). A blanked grade twice ends a
// run; a slow one only costs time. So the allowance covers the slowest healthy run
// seen with room to spare; the pregate's 26 s page deadline is what stops a page
// from eating the budget.
const CONFORMANCE_STARTUP_ALLOWANCE_MS = 20_000;
const CONFORMANCE_CEILING_MS = 880_000;
const CONFORMANCE_BUDGET_MS = Math.min(
  RUNNER_TIMEOUT_MS,
  CONFORMANCE_STARTUP_ALLOWANCE_MS + CONFORMANCE_CEILING_MS,
);

/** The deadline for one runner, from the reference time of the file it runs. */
export function runnerBudgetMs(label) {
  const s = String(label ?? "");
  if (s === "conformance") return CONFORMANCE_BUDGET_MS;
  if (s === "pieces") return RUNNER_TIMEOUT_MS;
  for (const [file, goldenMs] of Object.entries(GOLDEN_TIMINGS)) {
    if (!s.includes(file)) continue;
    const scaled = RUNNER_STARTUP_ALLOWANCE_MS + Number(goldenMs) * RUNNER_GOLDEN_MULTIPLIER;
    if (!Number.isFinite(scaled) || scaled <= 0) break;
    const n = testCountOf(file);
    const ceiling = n === null ? RUNNER_TIMEOUT_MS : RUNNER_STARTUP_ALLOWANCE_MS + n * VITEST_TEST_TIMEOUT_MS;
    return Math.min(RUNNER_TIMEOUT_MS, ceiling, Math.round(scaled));
  }
  return RUNNER_TIMEOUT_MS;
}

export async function spawnRunner(label, cmd, args) {
  process.stderr.write(
    `[report] runner=${label} cmd=${cmd} ${args.join(" ")}\n`,
  );

  // CLAMPED TO WHAT IS LEFT. A runner starting late with a full 900s of its own
  // could outlive the suite budget and hand the ending back to the harness
  // watchdog — the exact outcome this exists to prevent.
  const remaining = suiteRemainingMs();
  if (remaining <= 0) {
    process.stderr.write(
      `[report] runner=${label} SKIPPED — the ${Math.round(SUITE_BUDGET_MS / 1000)}s suite `
        + "budget is spent. Its gates are recorded not_run; a report is still written.\n",
    );
    return {
      ok: false,
      status: null,
      signal: null,
      error: null,
      timedOut: false,
      skipped: true,
      elapsedMs: 0,
      stdout: "",
      stderr: "",
    };
  }
  const deadlineMs = Math.min(runnerBudgetMs(label), remaining);

  // ASYNC SPAWN + PROCESS-GROUP KILL (lib/runner.mjs). The old `spawnSync`
  // timeout killed only the DIRECT `npx` child; a surviving descendant (the
  // vitest/playwright worker executing candidate code) held the inherited
  // stdio pipe, so `spawnSync` never returned, `writeReport` never ran, and
  // the report was lost. The helper spawns detached and SIGKILLs the whole
  // group on the deadline, streaming output to a per-phase log as it goes.
  const run = await spawnWithDeadline({
    cmd,
    args,
    cwd: GATES_DIR,
    env,
    deadlineMs,
    logPath: phaseLogPath(label),
  });
  const elapsedMs = run.elapsedMs;

  // A timeout is recorded as its own fact rather than folded into "the runner
  // failed": a file that was KILLED for not returning and a file that exited
  // nonzero on a broken test are different findings, and the gradability
  // reason has to be able to say which.
  // EVERY runner reports its wall time, not just the ones that blow the cap.
  // The cap is only defensible against real numbers, and the numbers have to be
  // visible in the log of the run that is being judged — not rediscovered later
  // on a different machine.
  process.stderr.write(
    `[report] runner=${label} finished elapsed_ms=${elapsedMs} `
      + `limit_ms=${deadlineMs} headroom=${(deadlineMs / Math.max(elapsedMs, 1)).toFixed(1)}x `
      + `suite_remaining_ms=${Math.max(suiteRemainingMs(), 0)}\n`,
  );

  if (run.timedOut) {
    process.stderr.write(
      `[report] runner=${label} TIMED OUT after ${elapsedMs}ms `
        + `(limit ${deadlineMs}ms); killed. Its gates cannot be measured; `
        + "the remaining runners continue.\n",
    );
  }

  const stdout = String(run.stdout ?? "");
  const stderr = String(run.stderr ?? "");

  if (stdout) {
    process.stderr.write(stdout.endsWith("\n") ? stdout : `${stdout}\n`);
  }
  if (stderr) {
    process.stderr.write(stderr.endsWith("\n") ? stderr : `${stderr}\n`);
  }
  if (run.error) {
    // `label`, not `phase` — `phase` is not in scope here and never was. It
    // stayed latent because `run.error` was only ever set by a genuine spawn
    // failure; adding a deadline made ETIMEDOUT set it too, and the
    // ReferenceError took down the whole grader on the first timeout.
    process.stderr.write(`[report] runner=${label} spawn_error=${run.error.message}\n`);
  }

  // The helper already returns the exact field contract this function used to
  // build by hand: { ok, status, signal, error, timedOut, skipped, elapsedMs,
  // stdout, stderr }. A RUNNER THAT WAS KILLED IS NOT A RUNNER THAT FAILED —
  // `signal` carries the terminating signal so "vitest was killed mid-suite"
  // and "vitest exited 1 on a broken test" never reach the report as the same
  // nonzero status.
  return run;
}

// ── RESOURCES, BEFORE ANY PHASE ─────────────────────────────────────────────
//
// Replaces the host-Node floor check, which existed only while grading could
// run on an uncontrolled machine. The runtime is now the image's, so there is
// nothing to assert about it.
//
// What DOES still have to be asserted is room to work. Starting a grading pass
// that cannot fit a single browser ends in an OOM kill part-way through, and an
// OOM kill is recorded as gates failing — a machine that was busy, certified as
// a candidate that was wrong. Sized against FREE memory, because the operator
// may already have containers running.
const shortfall = insufficientResources();
if (shortfall) {
  process.stderr.write(`[report] ABORT — ${shortfall}\n`);
  process.exit(2);
}
process.stderr.write(`[report] ${describeWorkers()}\n`);

function writeReport(outPath, payload) {
  fs.mkdirSync(path.dirname(outPath), { recursive: true });
  fs.writeFileSync(outPath, `${JSON.stringify(payload, null, 2)}\n`);
}

/**
 * GRADABLE, OR NOT A SCORE.
 *
 * ── WHY AN ATTEMPT NEEDS THIS ───────────────────────────────────────────────
 *
 * `not_run` is honest about a single gate: it was not measured. What the report
 * could not say is that the ATTEMPT as a whole stopped being a measurement.
 *
 * On the 2026-08-17 minimax-m3 cell a stalled worker cost six of seven backend
 * files. The report published `16/71 pass` and pushed `backend:runner` into
 * `failed_gates` — so a harness abort arrived at the board as a gate the MODEL
 * failed, inside a ratio that read like a score. Re-grading that worktree gives
 * 69/71. Nothing in the artifact marked the number as unusable.
 *
 * A runner that aborts leaves gates unmeasured FOR HARNESS REASONS. The pass
 * count that survives is a lower bound on an unknown, not a result, and it must
 * never be compared against a run that completed. This states that in the
 * artifact so a consumer can refuse it rather than average it in.
 *
 * THE VERDICT IS UNTOUCHED. A cell that genuinely failed a gate still reads
 * FAIL — gradability answers "was this measured", not "did it pass", and
 * collapsing the two would let a broken harness launder a real failure.
 */
function gradability({ backend, frontend, conformance, pieces, folded }) {
  const aborted = [
    ...(backend.abortedFiles ?? []).map((f) => `backend ${f}`),
    ...(frontend.aborted ? ["frontend"] : []),
    ...(pieces.aborted ? ["pieces"] : []),
    // A conformance phase that FAILED and produced nothing readable is in the
    // same class: the gates did not fail, the instrument did. It used to
    // manufacture a `conformance:boot` problem and publish as gradable, which
    // is how a phase with 11 real failings passed for a single boot complaint.
    ...(conformance?.unreadable ? ["conformance"] : []),
  ];

  if (aborted.length === 0) {
    return {
      gradable: true,
      ungradable_reason: null,
      aborted_runners: [],
      timed_out_runners: [],
      skipped_runners: [],
    };
  }

  // A DEADLINE IS ITS OWN FINDING. Folding it into "did not finish" loses the
  // one fact that points at the cause: the runner was killed because the code
  // under test never returned, which is the candidate's engine, not the
  // instrument. Measured on run 1789076475 (`maxPlies` recursing forever on
  // doubles), where the absence of any per-runner deadline cost all 118 gates.
  const timedOut = [
    ...(backend.timedOutFiles ?? []).map((f) => `backend ${f}`),
    ...(frontend.timedOut ? ["frontend"] : []),
    ...(pieces.timedOut ? ["pieces"] : []),
    ...(conformance?.timedOut ? ["conformance"] : []),
  ];
  const skipped = [
    ...(backend.skippedFiles ?? []).map((f) => `backend ${f}`),
    ...(frontend.skipped ? ["frontend"] : []),
    ...(pieces.skipped ? ["pieces"] : []),
    ...(conformance?.skipped ? ["conformance"] : []),
  ];

  const unmeasured = (folded.gate_results ?? []).filter((g) => g.status === "not_run").length;
  return {
    gradable: false,
    ungradable_reason:
      `${aborted.join(", ")} did not finish, leaving ${unmeasured} `
      + "gate(s) unmeasured — the pass count below is a lower bound on an unknown, not a score, "
      + "and must not be compared against a completed run"
      + (timedOut.length
        ? `. ${timedOut.join(", ")} was KILLED ON A DEADLINE: the code under test did not `
          + "return, so those gates could not be measured at all. Every other runner still ran."
        : "")
      + (skipped.length
        ? `. ${skipped.join(", ")} never started — the suite budget was already spent, so `
          + "those gates are unmeasured for instrument reasons and are not the candidate's."
        : ""),
    aborted_runners: aborted,
    timed_out_runners: timedOut,
    skipped_runners: skipped,
  };
}

/**
 * RENDER-BLOCKED: WHY THE BOARD NEVER APPEARED.
 *
 * When an attempt dies before the "resolution point" — before any checker
 * carries a numeric data-loc — every downstream frontend gate throws the same
 * "numeric data-loc" complaint and the model cannot iterate on it. This
 * collapses the aggregated problems[] into WHICH cause happened, stated as one
 * structured fact (null, or {reason, evidence, gates}) in `render_blocked`.
 * A fourth cause sits PAST the resolution point: the checkers placed, but no
 * point ever rendered a visible triangle (geometry-not-drawn).
 *
 * ONE CAUSE IS THE TOLD LINE ITSELF: when the board DREW every checker but
 * none carries `data-testid="checker"`, the pregate's finding is
 * REQ-TESTID/checker and there is nothing truer to add — checker-untagged
 * therefore synthesizes no blank-board line (see deriveRenderBlocked).
 *
 * The model-facing line is then spoken in TWO VOICES (see main()):
 *   - TEAM voice (REQ-STATE/*) names the technical CAUSE the integration team
 *     hit — server-not-answering / state-empty.
 *   - PLAYER voice (REQ-RENDER/*) names the visible SYMPTOM the player saw —
 *     blank-board (for either backend cause, OR no checker reached a numeric
 *     data-loc — no pieces to see) / geometry-not-drawn (the checkers placed
 *     but the board geometry never drew).
 * Both fire together when the resolution point is not reached; for
 * no-positions the team has nothing to add, so only the player speaks — and
 * geometry-not-drawn is player-only for the same reason.
 *
 * STATE-EMPTY MEANS GENUINELY EMPTY. The team cause fires only when the
 * backend ANSWERED /api/state and carried NONE of the required state fields —
 * every `REQ-STATE/state.<key>` presence problem reports observed:"missing".
 * A state that answered with SOME fields present and one (or a few) missing is
 * NOT empty: the board may draw and play fine, so it hears each missing
 * field's OWN line and never a render-blocked cause. One absent `lastRoll`
 * cannot be told as "the board cannot be rendered" (see REQUIRED_STATE_KEY_COUNT).
 *
 * PRIORITY IS LOAD-BEARING: the frontend "numeric data-loc" throw fires in ALL
 * render-blocked cases, so it can only be attributed to no-positions once
 * server-not-answering, state-empty AND checker-untagged are ruled out — the
 * last from REQ-TESTID/checker's own drawn count, never from the throw.
 * geometry-not-drawn
 * closes the ladder on its own distinct signal — gameReady's "board geometry
 * never drew" throw — which by definition only fires once a checker DID reach
 * a numeric data-loc.
 */
// ── HOW MANY ABSENCES MAKE A STATE "EMPTY" ──────────────────────────────────
//
// "Genuinely empty" means /api/state ANSWERED but carried NONE of the required
// state fields. That is observable as every `REQ-STATE/state.<key>` presence
// problem reporting observed:"missing" — one per key, and no key present.
//
// The count is `REQUIRED_STATE_KEYS.length` in grader/conformance/pregate.ts
// (21 keys as of 2026-12-02; `lastRoll` was the most recent addition), and
// tests/test_challenge_feedback_channels.py pins the two together so this
// literal cannot drift from the array it mirrors.
//
// ONE ABSENT FIELD IS NOT AN EMPTY STATE. A state that answered with some
// fields present and one (or a few) missing must hear each missing field's own
// line — the board drew and play ran, so "the board cannot be rendered" is
// false. A build whose /api/state lacked only `lastRoll` was told "empty state"
// AND "blank board" while the board was on screen and played deep.
const REQUIRED_STATE_KEY_COUNT = 21;

function deriveRenderBlocked(problems) {
  const stateProblems = problems.filter((p) => p.check.includes("REQ-STATE/state."));

  const emptyState = stateProblems.filter((p) => p.observed === "missing");
  if (emptyState.length === REQUIRED_STATE_KEY_COUNT) {
    return {
      reason: "state-empty",
      evidence:
        "the backend answered /api/state but returned an empty state — required state fields are missing",
      gates: emptyState.map((p) => p.check),
    };
  }

  const neverEvaluated = stateProblems.filter((p) => p.observed.startsWith("never evaluated"));
  if (neverEvaluated.length > 0) {
    return {
      reason: "server-not-answering",
      evidence: "the backend did not answer /api/state — the state fields were never evaluated",
      gates: neverEvaluated.map((p) => p.check),
    };
  }

  // A BOARD THAT DREW BUT CANNOT BE SELECTED. `countedElement` counts the
  // checkers it can SEE and the ones carrying the attribute separately, and
  // when every checker is drawn but none is tagged its one finding is
  // REQ-TESTID/checker with `"<tagged> (<drawn> drawn without the attribute)"`.
  // The board is on screen, so the frontend's settle wait still throws
  // "numeric data-loc" (nothing can select a checker) and the ladder below
  // would call this a blank board — which is false, the player sees 30 pieces.
  // The DRAWN count is the number IN PARENTHESES; the leading one is the
  // tagged count and is 0 here. A genuinely blank board reports
  // REQ-RENDER/checker (drawn count 0, no such phrase) and stays on the
  // no-positions path. Only a board the settle wait gave up on is blocked: one
  // piece short of its tag still settles, and its other findings stand.
  const noPositions = problems.filter((p) => p.observed.includes("numeric data-loc"));
  const untaggedChecker = problems.find((p) => {
    if (!p.check.includes("REQ-TESTID/checker")) return false;
    const drawn = Number(/\((\d+) drawn without the attribute\)/.exec(p.observed)?.[1] ?? 0);
    return drawn > 0;
  });
  if (untaggedChecker && noPositions.length > 0) {
    // This reason does NOT synthesize a line of its own: REQ-TESTID/checker is
    // already in problems and is the true told line. `gates` still names the
    // settle-wait problems so the caller's splice drops them.
    return {
      reason: "checker-untagged",
      evidence:
        "the board drew its checkers but none carries data-testid=\"checker\" — nothing can select them",
      gates: noPositions.map((p) => p.check),
    };
  }

  if (noPositions.length > 0) {
    return {
      reason: "no-positions",
      evidence:
        "no checker reached a numeric data-loc — the board never settled past the first placed checker",
      gates: noPositions.map((p) => p.check),
    };
  }

  const geometryNotDrawn = problems.filter((p) => p.observed.includes("board geometry never drew"));
  if (geometryNotDrawn.length > 0) {
    // Placed is not shown: the player's line says "I can see the pieces" only
    // when gameReady counted some on screen (its "(N pieces showing)").
    const piecesShowing = Math.max(
      0,
      ...geometryNotDrawn.map((p) => Number(/\((\d+) pieces showing\)/.exec(p.observed)?.[1] ?? 0)),
    );
    return {
      reason: "geometry-not-drawn",
      evidence:
        "no point rendered a visible triangle — the checkers placed but the board geometry never drew",
      gates: geometryNotDrawn.map((p) => p.check),
      piecesShowing,
    };
  }

  return null;
}

// Per-gate live streaming is not wired — the phase runners speak on this
// stderr only when they complete — so the phase is the smallest honest unit of
// wall clock: one notice after each phase completes, carrying its duration.
function buildPhaseDetail(phase, attempt, durationMs) {
  const detail = { phase, duration_ms: durationMs };
  if (attempt !== null) {
    detail.attempt = attempt;
  }
  return detail;
}

async function runPhase(phase, fn) {
  const before = Date.now();
  const result = await fn();
  const durationMs = Date.now() - before;
  notice("gates", "gate_phase_duration", {
    level: "info",
    detail: buildPhaseDetail(phase, ATTEMPT, durationMs),
  });
  return result;
}

/**
 * Does this phase hold any gate the requested selector covers?
 *
 * A phase whose gates are ALL out of scope has nothing to measure, so running
 * it would spend the board's time to produce rows that are reported
 * `not_graded` regardless. The layer case the map makes honest: `--layer 2`
 * must not boot the backend (its only low gate is G40, stamped layer 1; the
 * other 39 sit at layer 3), and a `--checks REQ-BIND/boot` pass must not boot
 * the backend or the browser at all. Membership decides it, never a phase name.
 */
function phaseSelected(phase) {
  if (SCOPE == null) return true;
  return ROSTER.gates.some((g) => g.phase === phase && gateInScope(g, SCOPE));
}

/**
 * A phase this pass did not select. It never ran, so every field is neutral.
 *
 * THE SHAPE MIRRORS THE THREE RUNNERS' (lib/conformance.mjs,
 * lib/backend.mjs, lib/frontend.mjs) because `main()` and `gradability()` read
 * these fields directly: nothing aborted, nothing timed out, nothing was lost to
 * the suite budget, and `passed` is true — the phase did not fail, it was not
 * asked. No `[report] phase=` line is emitted for it, so the adapter opens no
 * phase the board would then wait to see close.
 */
function skippedPhase(phase) {
  const reason = CHECK_SET != null
    ? "no gate in the requested check set"
    : `no gate selected at layer ${LAYER}`;
  process.stderr.write(`[report] skip phase=${phase} reason=${reason}\n`);
  return {
    passed: true,
    problems: [],
    failedGates: [],
    gateResults: [],
    unreadable: false,
    timedOut: false,
    skipped: false,
    aborted: false,
    abortedFiles: [],
    timedOutFiles: [],
    skippedFiles: [],
    unmeasured: [],
  };
}

// ── BOARD CAPTURE — best-effort artifact, never a gate ──────────────────────
//
// Runs AFTER writeReport and after the verdict is decided, so there is nothing
// left for it to change: exit code, stdout and problems are all discarded, and
// nothing here reaches results, problems, failed_gates, gate_results or
// gate_totals. It saves attempt-N-board.png beside the report it illustrates
// (capture/board-capture.spec.ts under playwright.capture.config.ts — a config
// deliberately NOT among roster.mjs's three --list commands, so the gate
// roster is untouched).
//
// The deadline is the same mechanism every runner uses (spawnWithDeadline,
// lib/runner.mjs: detached spawn, SIGKILL of the whole process group), so a
// wedged browser cannot hang the grade. 120s is generous for npx boot + one
// server boot + a single test under Playwright's 30s default + a screenshot,
// and it still fits inside the margin to the harness's 3600s watchdog even
// when the 3300s suite budget was fully spent. The try/catch is the last wall:
// a capture bug must never throw out of main() and replace a written
// PASS/FAIL report with the fallback FAIL.
const CAPTURE_TIMEOUT_MS = 120_000;

async function captureBoard() {
  const attempt = String(ATTEMPT ?? 1);
  const pngPath = path.join(OUT_DIR, `attempt-${attempt}-board.png`);
  try {
    process.stderr.write(`[report] capture=board attempt=${attempt} dir=${OUT_DIR}\n`);
    const run = await spawnWithDeadline({
      cmd: "npx",
      args: [
        "playwright",
        "test",
        "--config",
        "playwright.capture.config.ts",
        "--project=chromium",
        "--reporter=json",
      ],
      cwd: GATES_DIR,
      env: {
        ...env,
        BENCH_ATTEMPT: attempt,
        BENCH_CAPTURE_DIR: OUT_DIR,
      },
      deadlineMs: CAPTURE_TIMEOUT_MS,
      logPath: path.join(OUT_DIR, "capture.log"),
    });
    // Observability only — the run's ok/status/problems are ignored by design.
    process.stderr.write(
      `[report] capture=board finished elapsed_ms=${run.elapsedMs} `
        + `png_exists=${fs.existsSync(pngPath)}\n`,
    );
  } catch {
    // Best-effort: a capture failure is invisible to the grade.
  }
}

async function main() {
  const conformance = phaseSelected("conformance")
    ? await runPhase("conformance", runConformancePhase)
    : skippedPhase("conformance");
  const backend = phaseSelected("backend")
    ? await runPhase("backend", runBackendPhase)
    : skippedPhase("backend");
  const frontend = phaseSelected("frontend")
    ? await runPhase("frontend", runFrontendPhase)
    : skippedPhase("frontend");
  const pieces = phaseSelected("pieces")
    ? await runPhase("pieces", runPiecesPhase)
    : skippedPhase("pieces");
  const skippedPhases = ["conformance", "backend", "frontend", "pieces"].filter((p) => !phaseSelected(p));

  const results = {
    conformance: conformance.passed,
    backend: backend.passed,
    frontend: frontend.passed,
    pieces: pieces.passed,
  };

  // A SCOPED RUN TELLS ONLY ITS SCOPE. The verdict is scoped by the fold; the
  // problem list is what the harness turns into told lines, so it is scoped the
  // same way, by the same predicate. A layer-1 pass of the golden listed
  // REQ-RENDER/die-reload (layer 3) as "never evaluated", which would reach a
  // model building only the board — and a `--checks G01` pass must not tell
  // every other gate's line either.
  const problems = dedupeProblems([
    ...conformance.problems,
    ...backend.problems,
    ...frontend.problems,
    ...pieces.problems,
  ]).filter((p) => checkInScope(p.check));
  // Scoped like the problems: run 1794248721's layer-1 grade counted 60 failed
  // gates, 52 of them layer-2/3 gates this pass never graded (8 truly failed).
  const failedGates = dedupeStrings([
    ...conformance.failedGates,
    ...backend.failedGates,
    ...frontend.failedGates,
    ...pieces.failedGates,
  ]).filter((check) => checkInScope(check));

  // ── ONE REFUSED SEAM IS ONE LINE ────────────────────────────────────────
  // A build that refuses the debug seam fails every gate riding on it with
  // the same SETUP REFUSED marker. The ONE true thing is the seam line; the
  // gates that could not run are not graded, never failed.
  const seamCollapse = collapseSeamRefusals(problems, failedGates);

  // ── THE PAGE PART OVER BUDGET IS ONE LINE ───────────────────────────────
  // The pregate's page part runs under a deadline; when it expires it records
  // one problem carrying PAGE_BUDGET_MARKER. The page checks it never reached
  // are NOT GRADED — the instrument ran out of time, they did not fail — so the
  // fold stamps every page-part gate not_run/not_graded instead of scoring it.
  const pageBudgetCollapse = collapsePageBudget(problems, failedGates);

  // RENDER-BLOCKED: one structured fact for the report, plus synthetic
  // problems in TWO VOICES so the model hears both what the integration team
  // hit and what the player actually saw. problems ONLY — failedGates is
  // deliberately untouched: these rows tell the cause, they are not scored
  // failures.
  const renderBlocked = deriveRenderBlocked(problems);
  if (renderBlocked) {
    const reason = renderBlocked.reason;
    // TELL THE CAUSE, NOT ITS SYMPTOMS. Every gate in renderBlocked.gates
    // died on the same render-blocked throw before reaching its own subject,
    // so its own line ("the triangles point outward", "the buttons aren't
    // labelled", "console errors") states something nobody observed — run
    // 1793876536 told a player 30 such lines about triangles that never drew.
    // REQ-RENDER/checker's "incorrect number of pieces" is the same collapse
    // (nothing drew, so the count is 0). These gates still score in
    // gate_results and failedGates; only the TOLD problem set drops them, and
    // the one cause line below stands for all of them. Runs after
    // deriveRenderBlocked so the classification is undisturbed. `problems` is
    // const, so splice in place, descending, to keep indices valid.
    const blockedChecks = new Set(renderBlocked.gates);
    for (let i = problems.length - 1; i >= 0; i -= 1) {
      if (
        blockedChecks.has(problems[i].check) ||
        problems[i].check.includes("REQ-RENDER/checker")
      ) {
        problems.splice(i, 1);
      }
    }
    // TEAM voice — the integration cause (only the two backend causes have
    // one; for no-positions and geometry-not-drawn the API answered fine and
    // the team has nothing to add).
    if (reason === "server-not-answering" || reason === "state-empty") {
      problems.push({
        check: `conformance:REQ-STATE/${reason} — the board cannot be rendered`,
        expected: "the board renders a placed checker",
        observed: reason,
      });
    }
    // PLAYER voice — the visible symptom (geometry-not-drawn for the
    // API-is-fine-and-checkers-placed cause; blank-board for the rest).
    const piecesShown = reason === "geometry-not-drawn" && renderBlocked.piecesShowing > 0;
    // checker-untagged is the ONE blocked cause whose player line is already
    // in problems: the board drew every checker and the pregate's one finding
    // is REQ-TESTID/checker ("30 drawn without the attribute"). Pushing
    // "the board comes up blank" over it would replace a true line with a
    // false one, so nothing is synthesized here.
    if (reason !== "checker-untagged") {
      const symptom = piecesShown ? reason : "blank-board";
      problems.push({
        check: `conformance:REQ-RENDER/${symptom} — the board cannot be rendered`,
        expected: "the board renders a placed checker",
        observed: reason,
      });
    }
    // geometry-not-drawn means pieces WERE placed (that is how it is told
    // apart). On a layer-1 pass, pieces are themselves a finding — the board
    // and buttons come first — and F91, which says so, died on the same
    // settle as every other blocked gate. Run 1794300137's first layer-1 grade
    // drew 30 pieces and no triangles and was told only the triangles.
    if (piecesShown && LAYER === 1) {
      problems.push({
        check: "[F91] REQ-RENDER — no pieces before the pieces layer",
        expected: "no pieces at layer 1",
        observed: "at layer 1 pieces are drawn on the board while the board itself never drew",
      });
    }
  }

  // A phase "ran" when its runner produced at least one per-test result. That
  // distinguishes "the phase executed and this gate still has no result" from
  // "the phase never got far enough to execute anything", which are different
  // reasons for the same not_run and must not be collapsed (invariant I-2).
  const phaseRan = {
    conformance: conformance.gateResults.length > 0,
    backend: backend.gateResults.length > 0,
    frontend: frontend.gateResults.length > 0,
    pieces: pieces.gateResults.length > 0,
  };
  const folded = foldGateResults({
    roster: ROSTER,
    matcher: MATCHER,
    observed: [
      ...conformance.gateResults,
      ...backend.gateResults,
      ...frontend.gateResults,
      ...pieces.gateResults,
    ],
    phaseRan,
    timedOutFiles: new Set(backend.timedOutFiles ?? []),
    layer: LAYER,
    checks: CHECK_SET,
    refusedGates: seamCollapse.refusedGateIds,
    pageBudgetGates: pageBudgetCollapse.pageBudgetGateIds,
  });

  // THE VERDICT IS DECIDED AFTER THE FOLD, because only the fold knows which
  // gates this pass was asked to grade. Unscoped it stays exactly the phase
  // conjunction it always was; scoped it is the conjunction over the selected
  // gates (layers 1..N and/or the named check set), where everything out of
  // scope came back `not_graded` and is out of the denominator rather than
  // failing it.
  const verdict =
    SCOPE == null
      ? (Object.values(results).every(Boolean) ? "PASS" : "FAIL")
      : (layerVerdict(folded.gate_results, SCOPE) ? "PASS" : "FAIL");

  const report = {
    target: TARGET,
    timestamp: nowIso,
    results,
    verdict,
    conformed: results.conformance,
    problems,
    // UNCHANGED, deliberately: every existing consumer of the gate report reads
    // this key and it keeps its exact prior meaning and shape.
    failed_gates: failedGates,
    // WO-GATE-ROSTER additions. Purely additive — nothing above is altered.
    ...folded,
    // WHICH PASS THIS WAS. Only present on a scoped run (`--layer` and/or
    // `--checks`): an unscoped report keeps its exact prior shape, and a scoped
    // one states the selectors it ran under and the phases that therefore never
    // booted — so a reader can tell "not measured" from "not asked for" without
    // diffing two reports. `checks` is the list the scope was built from (the
    // bare tokens, before roster resolution), never null on a set run.
    ...(SCOPE == null
      ? {}
      : {
          layer: LAYER,
          checks: CHECK_SET == null ? null : [...CHECK_SET],
          skipped_phases: skippedPhases,
        }),
    // ── IS THIS ATTEMPT A MEASUREMENT AT ALL? ────────────────────────────
    ...gradability({ backend, frontend, conformance, pieces, folded }),
    // Of the checks this pass asked for only: a look that could not be measured, and whose fault it is is nobody's business here.
    unmeasured: (pieces.unmeasured ?? []).filter((c) => checkInScope(`[${c.check}]`)),
    // AFTER both spreads, deliberately: nothing may shadow this field.
    render_blocked: renderBlocked,
  };

  writeReport(OUT_FILE, report);
  // ONE STREAM. A grading run writes only to stderr, and the report reaches
  // every reader as the file above. It used to repeat itself on stdout, and the
  // harness reads both streams through one pipe: the docker CLI copies each in
  // its own chunks, so the stdout line landed at an arbitrary byte of the
  // stderr log — mid-word in one attempt ("filBG_GATE_REPORT_JSON"), and inside
  // an em dash in the next, which is invalid UTF-8 and killed the cell (run
  // 1790355908, attempt 2).
  process.stderr.write(`[report] out=${OUT_FILE}\n`);

  // The report is on disk and the verdict is decided; the capture below is a
  // side effect that can neither change them nor throw (see captureBoard).
  // The board capture is a best-effort artifact, never a gate. The fault suite
  // sets BENCH_SKIP_CAPTURE=1: it grades the told line, not the screenshot, and
  // the per-row chromium + server launch accumulates under a full run to stall
  // the conformance phase. A plain grader run still captures, exactly as before.
  if (process.env.BENCH_SKIP_CAPTURE !== "1") {
    await captureBoard();
  }

  process.exit(verdict === "PASS" ? 0 : 1);
}

main().catch((error) => {
  const fatalObserved = truncate(
    stripAnsi(error instanceof Error ? `${error.message}\n${error.stack || ""}` : String(error)),
    400,
  );
  const fallback = {
    target: TARGET,
    timestamp: nowIso,
    results: {
      conformance: false,
      backend: false,
      frontend: false,
      pieces: false,
    },
    verdict: "FAIL",
    conformed: false,
    problems: [
      {
        check: "runner:exception",
        expected: "report runner executes without uncaught exceptions",
        observed: fatalObserved,
      },
    ],
    failed_gates: ["runner:exception"],
    // The runner threw. Nothing was measured, so there is no score to publish.
    gradable: false,
    ungradable_reason:
      "the gate runner threw before it could grade — no phase produced results, so this attempt "
      + "is not a measurement of the code under test",
    aborted_runners: [],
    timed_out_runners: [],
    skipped_runners: [],
    // The runner died. NOTHING was measured, so every roster gate is not_run —
    // never fail (the gates did not fail, the harness did) and never absent
    // (absence reads as pass). Invariants I-3 and I-4.
    ...foldGateResults({
      roster: ROSTER,
      matcher: MATCHER,
      observed: [],
      phaseRan: { conformance: false, backend: false, frontend: false, pieces: false },
      layer: LAYER,
      checks: CHECK_SET,
    }),
    // The runner threw: nothing was measured, so no render-blocked cause can
    // be claimed.
    render_blocked: null,
    unmeasured: [],
  };

  try {
    writeReport(OUT_FILE, fallback);
    process.stderr.write(`[report] out=${OUT_FILE}\n`);
  } catch (err) {
    // No report file: the harness stops on the missing report and names it.
    process.stderr.write(`[report] could not write ${OUT_FILE}: ${err?.message ?? err}\n`);
  }

  process.exit(1);
});
