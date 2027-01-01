// SOURCE: timeline — ONE CELL's whole run on one axis, for the PROGRESS panel:
// every try in order, how full the context was at every step, every compaction,
// every wait, and how it ended.
//
// Two files, both written as things happen: the cell's live.jsonl (tries,
// compactions, waits, the end) and the run's agent-events.jsonl (the context
// each step left behind — control/events.mjs contextOf, on `session.step.ended`).
// Both only grow, so each poll reads the bytes they gained and folds it into what
// is already known. The step context is PER-STEP tokens (input + cache read):
// cumulative occupancy is `session.usage.updated`, which the mapper ignores for
// now — acceptable until the curve needs it.
//
// THE AXIS IS WORKING TIME, in seconds from the run's first record. A pause that
// waits on the operator takes no width: a run held overnight would be one long
// gap with the work squeezed beside it. The waits are listed, so the panel can
// mark them, and the clock times of both ends are given as they are.
//
// A RUN RESUMED FROM A SAVE CARRIES THE RUN IT CAME FROM (the operator, 2026-12-27:
// "a resumed from snapshot start always loads the history from that run"). Its cell
// says which save (resume.json); the run it names is read the same way, cut where
// that save was made, and put in front, and so on back to the first. Tries made
// after the save were thrown away with it and are not shown. The first grade of a
// resumed run is of the save's own code: it is that try's result, not a new try.
//
// What nobody recorded is null, or an empty list — never a guess. A run from
// before the context was recorded has `context: []`.

import { open } from "node:fs/promises";
import { basename, dirname, join, relative } from "node:path";

import { int, str } from "../contract.mjs";
import { agentEventsPath } from "../../agent-events.mjs";
import { cellLiveStreamPath, listDir, readJson, statOrNull } from "./_runtime.mjs";

export const id = "timeline";
/** What readCell adds to one cell's view. */
export const cellFields = ["timeline"];
export function describe() {
  return "one run on one axis — every try, the context at every step, compactions, waits, the end";
}

/** The kinds the fold reads; the rest of a 6 MB stream is skipped before JSON.parse. */
const LIVE_KINDS = ['"run.start"', '"cell.start"', '"phase.start"', '"attempt.end"', '"pause.', '"compaction"', '"cell.end"', '"helper"', '"heartbeat"', '"review"'];
const STEP_KINDS = ['"session.step.started"', '"session.step.ended"', '"session.compaction.started"', '"session.compaction.ended"'];

const LIVE = "live.jsonl";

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
    waits: [], waiting: null, waiting_for: null,
    helpersById: new Map(), // helper id -> its rounds and totals
    lead_waiting: null, // true while the lead waits on its helpers; null when nobody said
    reviews: [], // completed reviews, as spans in epoch ms
    review: null, // the currently-open review's start, in epoch ms
    cuts: [], // compactions, as they were written down
    made: [], cutStart: new Map(), // when each was really made; session -> when its current one began
    steps: [], stepStart: new Map(), // session -> when its current step began
    strays: [], // steps of a session the stream has not named yet
    challenge: null,
    stated: false, // fingerprint.json has been read
    planned: null, plannedAt: 0, // the plan's phase count, and how many names it was checked against
    past: undefined, // the run it was resumed from, as history() gives it; null: it started from zero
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
  if (r.lead_waiting === true || r.lead_waiting === false) run.lead_waiting = r.lead_waiting;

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
        attempt: int(r.attempt),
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
      run.waiting_for = r.pause_kind ?? null;
      return;
    case "pause.end":
      if (run.waiting !== null) run.waits.push({ start: run.waiting, end: ts });
      run.waiting = null;
      run.waiting_for = null;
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
    case "helper":
      foldHelper(run, r);
      return;
    case "review":
      foldReview(run, r);
      return;
    default:
  }
}

/**
 * The wire `tokens` object as the board carries it: the five token kinds plus
 * `turns`, and `cost_usd` only when the wire sent a real number for it. Null
 * when the line carried no object at all.
 */
function helperTokens(v) {
  if (!v || typeof v !== "object" || Array.isArray(v)) return null;
  const t = {
    input: int(v.input),
    output: int(v.output),
    reasoning: int(v.reasoning),
    cache_read: int(v.cache_read),
    cache_write: int(v.cache_write),
    turns: int(v.turns),
  };
  const cost = typeof v.cost_usd === "number" && Number.isFinite(v.cost_usd) ? v.cost_usd : null;
  if (cost !== null) t.cost_usd = cost;
  return t;
}

/**
 * A helper's line states it whole: every field is the truth NOW, and a null
 * field is left off the line, not written as 0. `session_id` is the LEAD's id;
 * the helper's own is `helper_id` and never joins `run.sessions`.
 */
function foldHelper(run, r) {
  const id = str(r.helper_id);
  if (!id) return;
  const lead = str(r.session_id);
  const parent = str(r.parent_id);
  let h = run.helpersById.get(id);
  if (!h) {
    h = { id, by: null, name: null, kind: null, model: null, level: null, firstAt: null, most: null, tokens: null, rounds: new Map() };
    run.helpersById.set(id, h);
  }
  h.by = parent !== null && parent !== lead ? parent : null;
  h.name = str(r.name) ?? h.name;
  h.kind = str(r.agent) ?? h.kind;
  h.model = str(r.model) ?? h.model;
  h.level = int(r.level) ?? h.level;
  // Cumulative transcript metrics: keep the last known counts if a line could
  // not read them; absent on the first line is unknown, never zero.
  h.tokens = helperTokens(r.tokens) ?? h.tokens;
  const startedAt = int(r.started_at);
  if (startedAt !== null) h.firstAt = h.firstAt === null ? startedAt : Math.min(h.firstAt, startedAt);
  const round = int(r.round) ?? 1;
  let rs = h.rounds.get(round);
  if (!rs) {
    rs = { started_at: null, ended_at: null, state: null, used: null, size: null, error: null };
    h.rounds.set(round, rs);
  }
  rs.started_at = startedAt ?? rs.started_at;
  rs.ended_at = int(r.ended_at); // null: still working
  rs.state = str(r.state) ?? rs.state;
  rs.used = int(r.used) ?? rs.used;
  rs.size = int(r.size) ?? rs.size;
  rs.error = str(r.error); // null: none
  const p = hpct(rs.used, rs.size);
  if (p !== null && (h.most === null || p > h.most)) h.most = p;
}

/**
 * A review line: `working` opens a span (its first line only); `finished` or
 * `cut` closes it with the time it really ran. `session_id` is the LEAD's id.
 */
function foldReview(run, r) {
  const state = str(r.state);
  if (state === "working") {
    if (run.review === null) run.review = int(r.started_at) ?? int(r.ts);
    return;
  }
  if (state !== "finished" && state !== "cut") return;
  const from = run.review ?? int(r.started_at) ?? int(r.ts);
  if (from !== null) run.reviews.push({ from, to: int(r.ended_at) ?? int(r.ts), state });
  run.review = null;
}

function foldStep(run, row) {
  const at = int(row.at);
  if (at === null) return;
  // A compaction is no step on 2.7.0: it says itself when it began and when it was
  // done. What it shortened is what the agent's last step had grown to.
  if (row.type === "session.compaction.started") {
    run.cutStart.set(row.session_id, at);
    return;
  }
  if (row.type === "session.compaction.ended") {
    const read = run.steps.findLast((s) => s.session === row.session_id);
    run.made.push({ start: run.cutStart.get(row.session_id) ?? at, end: at, size: read?.used ?? null });
    return;
  }
  if (row.type === "session.step.started") {
    run.stepStart.set(row.session_id, at);
    return;
  }
  if (row.type !== "session.step.ended") return;
  const used = int(row.context?.used);
  if (used === null) return;
  run.steps.push({ session: row.session_id, start: run.stepStart.get(row.session_id) ?? at, end: at, sent: int(row.context.sent) ?? used, used });
}

/**
 * The rule the run compacts by and the window it counts in: "new phases, and above
 * 70% of 262144", or "off". A run from before 2026-12-28 says only "70% of 262144".
 */
function foldRule(run, text) {
  const m = /^(?:new phases, and above )?(\d+)% of (\d+)$/.exec(text ?? "");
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

/** A helper's round as % of its OWN size — never the lead's window. */
const hpct = (used, size) => (used == null || size == null || size <= 0 ? null : Math.round((1000 * used) / size) / 10);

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
    // written when the turn ends, 40 to 86 s late: opencode's own word for it, known
    // by the size it shortened, says when it was done.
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
    waiting_for: run.waiting_for,
    context,
    cuts,
    reviews: run.reviews.map((x) => ({ from: sec(x.from), to: sec(x.to), state: x.state })),
    reviewing: run.review !== null,
    lead_waiting: run.lead_waiting,
    helpers: [...run.helpersById.values()]
      .sort((a, b) => (a.firstAt ?? 0) - (b.firstAt ?? 0))
      .map((h) => {
        const rounds = [...h.rounds.entries()].sort((x, y) => x[0] - y[0]);
        const cur = rounds[rounds.length - 1]?.[1] ?? null;
        return {
          id: h.id,
          by: h.by,
          name: h.name,
          kind: h.kind,
          model: h.model ?? null,
          level: h.level ?? null,
          // A round nobody saw the end of was over when the next one began.
          spans: rounds.map(([, r], i) => {
            const over = r.ended_at ?? rounds[i + 1]?.[1].started_at ?? null;
            return { from: r.started_at === null ? null : sec(r.started_at), to: over === null ? null : sec(over) };
          }),
          state: cur?.state ?? null,
          now: cur ? hpct(cur.used, cur.size) : null,
          most: h.most,
          why: cur?.error ?? null,
          used: cur?.used ?? null,
          size: cur?.size ?? null,
          tokens: h.tokens,
        };
      }),
  };
}

// ── the run it was resumed from ──────────────────────────────────────────────

/** Where a cell named in a resume record is now: a tree reset moves whole runs into the backups. */
async function cellNow(runsRoot, said, mine) {
  const there = async (dir) => ((await statOrNull(join(dir, LIVE)))?.isFile() ? dir : null);
  // Its path under the runs: the tree (ten digits) it stood in last, and all below.
  const rel = /^(?:.*\/)?(\d{10}\/.+\/variant[AB]\/cell-\d+)$/.exec(said)?.[1] ?? null;
  // A cell resumed from its neighbour moves together with it.
  const beside = rel !== null && dirname(mine).endsWith(dirname(rel)) ? join(dirname(mine), basename(said)) : null;
  const found = (await there(said)) ?? (beside && (await there(beside))) ?? (rel && (await there(join(runsRoot, rel))));
  if (found || rel === null) return found;
  for (const ent of await listDir(join(runsRoot, "backups"))) {
    const dir = await there(join(runsRoot, "backups", ent.name, rel));
    if (dir) return dir;
  }
  return null;
}

/** The run this one was resumed from, up to the save it took: { t, at }, or null. */
async function pastOf(run, ctx, livePath, seen) {
  const said = await readJson(join(dirname(livePath), "resume.json"));
  const save = str(said?.resumed_from);
  if (save === null) return run.tries.length ? null : undefined; // not written yet, or never
  const cell = await cellNow(ctx.runsRoot, dirname(dirname(save)), dirname(livePath));
  if (cell === null) return null;
  const path = join(cell, LIVE);
  if (seen.has(path)) return null;
  const before = await history(ctx, path, relative(ctx.runsRoot, dirname(dirname(cell))), new Set([...seen, path]));
  if (before === null) return null;
  const made = await readJson(join(cell, "checkpoints", basename(save), "cp.json"));
  return before.upTo(int(said.checkpoint_attempt) ?? int(made?.attempt), int(made?.wall_ts));
}

/** `past` cut at the save, then `own`, on one axis. */
function joined(past, own, run) {
  const { t, at } = past;
  const regrade = own.tries[0] ?? null;
  // Its own work starts when the save has been graded again.
  const zero = regrade?.to ?? null;
  const on = (sec) => Math.round(10 * (at + Math.max(0, sec - (zero ?? sec)))) / 10;
  const began = regrade ? run.tries[0].end : run.started;
  const kept = t.tries.filter((x) => x.to <= at);
  if (regrade && kept.length) kept.push({ ...kept.pop(), failed: regrade.failed, passed: regrade.passed });
  const later = (xs, key) => (regrade ? xs.filter((x) => x[key] >= zero) : []);
  const before = t.context.filter(([s]) => s <= at);
  const since = regrade ? own.context.filter(([s]) => s >= zero).map(([s, p]) => [on(s), p]) : [];
  // A new session starts empty, at the save: straight down there, not a slope to its first step.
  const drop = before.length && since.length ? [[at, before.at(-1)[1]], [at, since[0][1]]] : [];
  const waits = t.waits.filter((w) => w.at < at);
  // By the clock: from the save to its grade in this run.
  const gap = Math.round((began - t.started) / 1000 - at - waits.reduce((sum, w) => sum + w.waited, 0));
  return {
    ...own,
    started: t.started,
    end: own.end === null ? null : on(own.end),
    // Everything that was no work: from the first run's start to now, less what the axis holds.
    waited_ms: began - t.started - Math.round(at * 1000) + own.waited_ms,
    total: own.total ?? t.total,
    line: own.line ?? t.line,
    window: own.window ?? t.window,
    phases: [...new Map([...t.phases, ...own.phases].map((p) => [p.n, p])).values()].sort((a, b) => a.n - b.n),
    tries: [...kept, ...own.tries.slice(1).map((x) => ({ ...x, from: on(x.from), to: on(x.to) }))],
    open: regrade && own.open ? { ...own.open, from: on(own.open.from) } : null,
    waits: [
      ...waits,
      { at, waited: Math.max(0, gap) },
      ...later(own.waits, "at").map((w) => ({ ...w, at: on(w.at) })),
    ],
    context: [...before, ...drop, ...since],
    cuts: [...t.cuts.filter((c) => c.at < at), ...later(own.cuts, "at").map((c) => ({ ...c, at: on(c.at) }))],
    helpers: [
      ...t.helpers.map((h) => ({ ...h, spans: h.spans.filter((s) => s.to !== null && s.to <= at) })),
      ...own.helpers.map((h) => ({ ...h, spans: h.spans.map((s) => ({ ...s, from: on(s.from), to: s.to === null ? null : on(s.to) })) })),
    ],
    reviews: [
      ...t.reviews.filter((r) => r.to <= at),
      ...own.reviews.map((r) => ({ ...r, from: on(r.from), to: on(r.to) })),
    ],
    reviewing: own.reviewing,
  };
}

/** A run and every run before it: `t`, and `upTo` a save of this run's own, { t, at }. */
async function history(ctx, path, runDir, seen) {
  const run = await follow(ctx, path, runDir);
  if (run.started === null) return null;
  if (run.past === undefined) run.past = await pastOf(run, ctx, path, seen);
  const own = timelineOf(run, run.total ?? run.planned);
  const past = run.past ?? null;
  const t = past ? joined(past, own, run) : own;
  const upTo = (attempt, madeAt) => {
    const i = attempt === null ? -1 : run.tries.findIndex((x) => x.attempt === attempt);
    // Joined, its first grade is the last try of the run before.
    if (i >= 0) return { t, at: (past ? t.tries[t.tries.length - run.tries.length + i] : t.tries[i]).to };
    // The save is made before the grade is written down. A run that broke off in between
    // has that try still open: it ended with the save, and the next run's grade is its result.
    if (madeAt === null || !t.open) return null;
    const at = Math.max(t.open.from, Math.round((madeAt - t.started - t.waited_ms) / 100) / 10);
    return { t: { ...t, open: null, tries: [...t.tries, { ...t.open, to: at, failed: null, passed: false }] }, at };
  };
  return { t, upTo };
}

/** One run, read up to now. */
async function follow(ctx, path, runDir) {
  const anew = () => {
    const r = newRun(path, agentEventsPath(ctx.runsRoot, runDir));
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
  if (run.started !== null && run.total === null && run.plannedAt !== run.names.size) {
    run.planned = await plannedTotal(ctx.benchRoot, run.challenge, run.names);
    run.plannedAt = run.names.size;
  }
  return run;
}

export async function readCell(ctx) {
  const path = await cellLiveStreamPath(ctx.runsRoot, ctx.cell);
  if (!path || !(await statOrNull(path))?.isFile()) {
    return { ok: false, reason: "no live.jsonl yet — written from cell start" };
  }
  const all = await history(ctx, path, ctx.cell.run_dir, new Set([path]));
  if (all === null) return { ok: false, reason: "live.jsonl holds no record of the run yet" };
  return { ok: true, patch: { timeline: all.t } };
}
