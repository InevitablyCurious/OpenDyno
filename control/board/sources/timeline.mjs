// SOURCE: timeline — ONE CELL's whole run on one axis, for the PROGRESS panel:
// every try in order, how full the context was at every step, every compaction,
// every wait, and how it ended.
//
// Two files, both written as things happen: the cell's live.jsonl (tries,
// compactions, waits, the end) and the run's agent-events.jsonl (the context
// each step left behind — control/events.mjs contextOf). Both only grow, so each
// poll reads the bytes they gained and folds them into what is already known.
//
// THE AXIS IS WORKING TIME, in seconds from the run's first record. A pause that
// waits on the operator takes no width: a run held overnight would be one long
// gap with the work squeezed beside it. The waits are listed, so the panel can
// mark them, and the clock times of both ends are given as they are.
//
// What nobody recorded is null, or an empty list — never a guess. A run from
// before the context was recorded has `context: []`.

import { open } from "node:fs/promises";
import { dirname, join } from "node:path";

import { int, str } from "../contract.mjs";
import { agentEventsPath } from "../../agent-events.mjs";
import { cellLiveStreamPath, readJson, statOrNull } from "./_runtime.mjs";

export const id = "timeline";
/** What readCell adds to one cell's view. */
export const cellFields = ["timeline"];
export function describe() {
  return "one run on one axis — every try, the context at every step, compactions, waits, the end";
}

/** The kinds the fold reads; the rest of a 6 MB stream is skipped before JSON.parse. */
const LIVE_KINDS = ['"run.start"', '"cell.start"', '"phase.start"', '"attempt.end"', '"pause.', '"compaction"', '"cell.end"'];
const STEP_KINDS = ['"message.part.updated:step-', '"session.compacted"'];

/** Runs kept folded in memory; an evicted one is read again from the top. */
const MAX_RUNS = 64;
const folded = new Map(); // live.jsonl path -> run

// ── reading ──────────────────────────────────────────────────────────────────

/** A file that only grows: `more()` gives the whole lines it gained since last time. */
class Growing {
  constructor(path) {
    this.path = path;
    this.at = 0;
  }

  /** null when the file is another one than last time (it got shorter): read it anew. */
  async more() {
    const st = await statOrNull(this.path);
    if (!st?.isFile()) return [];
    if (st.size < this.at) return null;
    if (st.size === this.at) return [];
    const fh = await open(this.path, "r");
    try {
      const buf = Buffer.alloc(st.size - this.at);
      const { bytesRead } = await fh.read(buf, 0, buf.length, this.at);
      // Up to the last newline: the line after it may still be being written.
      const end = buf.subarray(0, bytesRead).lastIndexOf(10);
      if (end < 0) return [];
      this.at += end + 1;
      return buf.toString("utf8", 0, end).split("\n");
    } finally {
      await fh.close();
    }
  }
}

function parsed(lines, wanted) {
  const out = [];
  for (const line of lines) {
    if (!wanted.some((w) => line.includes(w))) continue;
    try {
      const r = JSON.parse(line);
      if (r && typeof r === "object") out.push(r);
    } catch {
      // a torn line: whoever wrote it died mid-write
    }
  }
  return out;
}

// ── folding ──────────────────────────────────────────────────────────────────

function newRun(livePath, eventsPath) {
  return {
    live: new Growing(livePath),
    events: new Growing(eventsPath),
    started: null, ended: null, outcome: null, reason: null,
    window: null, line: null, total: null,
    sessions: new Set(),
    names: new Map(), // phase number -> name
    tries: [], // graded tries, in order
    open: null, // the try being worked on
    waits: [], waiting: null,
    cuts: [], // compactions, as they were written down
    made: [], // the steps that made them
    steps: [], stepStart: new Map(), // session -> when its current step began
    strays: [], // steps of a session the stream has not named yet
    challenge: null,
    stated: false, // fingerprint.json has been read
    planned: null, plannedAt: 0, // the plan's phase count, and how many names it was checked against
    busy: Promise.resolve(),
  };
}

/** The first try of a phase builds it; every later one fixes what failed. */
const KIND = { build: "build", troubleshooting: "fix" };

function foldLive(run, r) {
  const ts = int(r.ts);
  if (ts === null) return;
  run.started ??= ts;
  const session = str(r.session_id);
  if (session) run.sessions.add(session);
  const phase = int(r.phase_index);
  if (phase !== null && str(r.phase_name)) run.names.set(phase, str(r.phase_name));
  run.window = int(r.context_window) ?? run.window;

  switch (r.kind) {
    case "phase.start": {
      run.total = int(r.phase_total) ?? run.total;
      const kind = KIND[r.phase_kind] ?? null;
      // Handed over again before it was graded: still the same try.
      if (run.open && run.open.phase === phase && run.open.kind === kind) return;
      run.open = { phase, kind, start: ts };
      return;
    }
    case "attempt.end": {
      run.tries.push({
        phase: phase ?? run.open?.phase ?? null,
        kind: KIND[r.phase_kind] ?? run.open?.kind ?? null,
        // A resumed run is graded before it works: that try began where the run did.
        start: run.open?.start ?? run.tries.at(-1)?.end ?? run.started,
        end: ts,
        failed: int(r.failed),
        passed: r.verdict === "PASS",
      });
      run.open = null;
      return;
    }
    case "pause.start":
      run.waiting ??= ts;
      return;
    case "pause.end":
      if (run.waiting !== null) run.waits.push({ start: run.waiting, end: ts });
      run.waiting = null;
      return;
    case "compaction": {
      // Written when it is done, with how long it took; before that change,
      // written as it began and with no length.
      run.line = int(r.line) ?? run.line;
      run.cuts.push({
        ts,
        took: int(r.duration_ms),
        before: int(r.size_before) ?? int(r.tokens_before),
        failed: r.status === "failed",
        who: str(r.who),
      });
      return;
    }
    case "cell.end":
      run.ended = ts;
      run.outcome = str(r.outcome);
      run.reason = str(r.terminal_reason);
      return;
    default:
  }
}

function foldStep(run, row) {
  if (row.type === "session.compacted") {
    // A compaction is a step of its own: the one that just ended read the whole
    // context in order to shorten it. Not work, so not on the line.
    const own = run.steps.findLastIndex((s) => s.session === row.session_id);
    if (own < 0) return;
    const [{ start, end }] = run.steps.splice(own, 1);
    const read = run.steps.findLast((s) => s.session === row.session_id);
    run.made.push({ start, end, size: read?.used ?? null });
    return;
  }
  const at = int(row.at);
  if (at === null) return;
  if (String(row.type).endsWith("step-start")) {
    run.stepStart.set(row.session_id, at);
    return;
  }
  const used = int(row.context?.used);
  if (used === null) return;
  run.steps.push({ session: row.session_id, start: run.stepStart.get(row.session_id) ?? at, end: at, sent: int(row.context.sent) ?? used, used });
}

/** The rule the run compacts by and the window it counts in: "70% of 262144", or "off". */
function foldRule(run, text) {
  const m = /^(\d+)% of (\d+)$/.exec(text ?? "");
  if (!m) return;
  run.line ??= Number(m[1]);
  run.window ??= Number(m[2]);
}

/**
 * How many phases the challenge plans. Only for runs from before phase.start
 * said it, and only when the plan still names the phases this run named: the
 * plan on disk may be a later one.
 */
async function plannedTotal(benchRoot, challenge, names) {
  if (!challenge || !names.size) return null;
  for (const root of ["task", "challenges"]) {
    const plan = await readJson(join(benchRoot, root, challenge, "prompts", "phase-plan.json"));
    const phases = plan?.phases;
    if (!Array.isArray(phases)) continue;
    const same = [...names].every(([n, name]) => phases.some((p) => p.index === n && p.name === name));
    return same ? phases.length : null;
  }
  return null;
}

async function catchUp(run, ctx, livePath) {
  const lines = await run.live.more();
  if (lines === null) return false; // replaced under the same name: start over
  for (const r of parsed(lines, LIVE_KINDS)) foldLive(run, r);

  const rows = parsed((await run.events.more()) ?? [], STEP_KINDS);
  const mine = [];
  const strays = [];
  // Cells of one campaign share the event file; the session says whose step it is.
  for (const row of [...run.strays, ...rows]) (run.sessions.has(row.session_id) ? mine : strays).push(row);
  for (const row of mine) foldStep(run, row);
  // Kept only while a new session may still be named; a run that ended names no more.
  run.strays = run.ended === null ? strays.slice(-200) : [];

  if (!run.stated) {
    const print = await readJson(join(dirname(livePath), "fingerprint.json"));
    if (print) {
      foldRule(run, str(print.values?.compaction));
      run.challenge = str(print.values?.challenge);
      run.stated = true;
    }
  }
  return true;
}

// ── the axis ─────────────────────────────────────────────────────────────────

/** Clock time -> seconds of work: every wait before it is taken out. */
function workClock(run) {
  const waits = run.waiting === null ? run.waits : [...run.waits, { start: run.waiting, end: Infinity }];
  return (ts) => {
    let ms = ts - run.started;
    for (const w of waits) if (ts > w.start) ms -= Math.min(ts, w.end) - w.start;
    return Math.max(0, Math.round(ms / 100) / 10);
  };
}

/** A run as the panel draws it. Pure over the folded run. */
export function timelineOf(run, total) {
  const sec = workClock(run);
  const pct = (n) => (n === null || !run.window ? null : Math.round((1000 * n) / run.window) / 10);

  // Two points a step: what it was given, and what it had grown to.
  const points = [];
  if (run.window) {
    for (const s of run.steps) points.push([sec(s.start), pct(s.sent)], [sec(s.end), pct(s.used)]);
  }
  // A flat stretch needs its two ends only.
  const context = points.filter((p, i) => !(i > 0 && i < points.length - 1 && points[i - 1][1] === p[1] && points[i + 1][1] === p[1]));

  const cuts = run.cuts.map((c) => {
    // OpenDyno writes its own down at once. One the agent makes inside a turn is
    // written when the turn ends, 40 to 86 s late: the step that made it, known by
    // the size it shortened, says when it was done.
    const by = c.before === null ? undefined : run.made.findLast((s) => s.size === c.before && s.end <= c.ts + 1000);
    const done = by?.end ?? c.ts;
    const began = c.took === null ? by?.start ?? c.ts : done - c.took;
    const last = run.steps.findLast((s) => s.end <= began);
    const next = run.steps.find((s) => s.start >= done);
    return {
      at: sec(began),
      took: c.took === null ? null : Math.round(c.took / 1000),
      before: pct(c.before ?? last?.used ?? null),
      after: pct(next?.sent ?? null),
      failed: c.failed,
      who: c.who, // "opendyno" by its rule, "harness" when the agent did it itself; null in older records
    };
  });

  return {
    started: run.started,
    ended: run.ended,
    // Seconds of work: when it ended, or null. While it runs, the panel counts
    // on from `started` itself, less `waited_ms`.
    end: run.ended === null ? null : sec(run.ended),
    waited_ms: run.waits.reduce((ms, w) => ms + w.end - w.start, 0),
    outcome: run.outcome,
    reason: run.reason,
    total,
    line: run.line,
    // null until a record or the fingerprint says it; the context waits for it.
    window: run.window,
    phases: [...run.names].sort((a, b) => a[0] - b[0]).map(([n, name]) => ({ n, name })),
    tries: run.tries.map((t) => ({ phase: t.phase, kind: t.kind, from: sec(t.start), to: sec(t.end), failed: t.failed, passed: t.passed })),
    open: run.open ? { phase: run.open.phase, kind: run.open.kind, from: sec(run.open.start) } : null,
    waits: run.waits.map((w) => ({ at: sec(w.start), waited: Math.round((w.end - w.start) / 1000) })),
    waiting_since: run.waiting,
    context,
    cuts,
  };
}

export async function readCell(ctx) {
  const path = await cellLiveStreamPath(ctx.runsRoot, ctx.cell);
  if (!path || !(await statOrNull(path))?.isFile()) {
    return { ok: false, reason: "no live.jsonl yet — written from cell start" };
  }

  const anew = () => {
    const r = newRun(path, agentEventsPath(ctx.runsRoot, ctx.cell.run_dir));
    folded.delete(path);
    folded.set(path, r);
    if (folded.size > MAX_RUNS) folded.delete(folded.keys().next().value);
    return r;
  };
  let run = folded.get(path) ?? anew();
  // One reader at a time per run: the board's poll and a run-view request may overlap.
  const turn = run.busy.then(async () => {
    if (!(await catchUp(run, ctx, path))) {
      run = anew();
      await catchUp(run, ctx, path);
    }
  });
  run.busy = turn.catch(() => {});
  await turn;

  if (run.started === null) return { ok: false, reason: "live.jsonl holds no record of the run yet" };
  if (run.total === null && run.plannedAt !== run.names.size) {
    run.planned = await plannedTotal(ctx.benchRoot, run.challenge, run.names);
    run.plannedAt = run.names.size;
  }
  return { ok: true, patch: { timeline: timelineOf(run, run.total ?? run.planned) } };
}
