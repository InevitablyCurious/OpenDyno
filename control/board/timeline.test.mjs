// The PROGRESS panel's one source. The first half reads a slice of a REAL run
// (fixtures/real-run: run 1798284829, phases 11 and 12, as recorded): the panel this
// one replaced had drawn "not observed" over every finished run for seven weeks,
// because its samples were made up and the real records had another shape.

import test from "node:test";
import assert from "node:assert/strict";
import { appendFile, copyFile, mkdir, mkdtemp, readFile, rename, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { mapEvent } from "../events.mjs";
import { readCell } from "./sources/timeline.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const REAL = join(HERE, "fixtures/real-run");
const BENCH = join(HERE, "../..");

/** A runs root holding one cell; `fn` gets writers for its two files and a reader. */
async function withRun(fn, { benchRoot = BENCH, seq = 0 } = {}) {
  const runsRoot = await mkdtemp(join(tmpdir(), "timeline-"));
  const run_dir = "1700000000/local/model";
  const cell = join(runsRoot, run_dir, "variantA", `cell-${String(seq).padStart(4, "0")}`);
  await mkdir(cell, { recursive: true });
  const lines = (rows) => rows.map((r) => JSON.stringify(r)).join("\n") + "\n";
  const read = async (sequence_index = seq) => readCell({ runsRoot, benchRoot, cell: { run_dir, sequence_index } });
  try {
    await fn({
      cell,
      events: join(runsRoot, run_dir, "agent-events.jsonl"),
      live: (rows) => appendFile(join(cell, "live.jsonl"), lines(rows)),
      steps: (rows) => appendFile(join(runsRoot, run_dir, "agent-events.jsonl"), lines(rows)),
      print: (values) => writeFile(join(cell, "fingerprint.json"), JSON.stringify({ values })),
      read,
      timeline: async (s) => (await read(s)).patch.timeline,
    });
  } finally {
    await rm(runsRoot, { recursive: true, force: true });
  }
}

const T0 = 1700000000000;
const at = (s) => T0 + s * 1000;
const START = [
  { kind: "run.start", ts: at(0) },
  { kind: "cell.start", ts: at(0), session_id: "ses_a" },
];
const phase = (s, n, kind, name = `Phase ${n}`, more = {}) => ({ kind: "phase.start", ts: at(s), phase_index: n, phase_name: name, phase_kind: kind, ...more });
const grade = (s, n, kind, failed, more = {}) => ({ kind: "attempt.end", ts: at(s), session_id: "ses_a", phase_index: n, phase_name: `Phase ${n}`, phase_kind: kind, failed, verdict: failed ? "FAIL" : "PASS", context_window: 1000, ...more });
const step = (from, to, sent, used, session_id = "ses_a") => [
  { type: "session.step.started", at: at(from), session_id },
  { type: "session.step.ended", at: at(to), session_id, context: { sent, used } },
];

// ── the real run ─────────────────────────────────────────────────────────────

async function realRun(fn) {
  await withRun(async (r) => {
    await copyFile(join(REAL, "live.jsonl"), join(r.cell, "live.jsonl"));
    await copyFile(join(REAL, "agent-events.jsonl"), r.events);
    await fn(r);
  });
}

test("TIMELINE, real run: every try, in order, with what still failed after it", async () => {
  await realRun(async ({ timeline }) => {
    const t = await timeline();
    assert.deepEqual(
      t.tries.map((x) => [x.phase, x.kind, x.failed, x.passed]),
      [
        [11, "build", 1, false], [11, "fix", 1, false], [11, "fix", 0, true],
        [12, "build", 2, false], [12, "fix", 0, true],
      ],
    );
    assert.equal(t.open.phase, 13, "and the one it had just begun");
    assert.deepEqual(t.phases.map((p) => p.name), ["Tall stacks", "Checkers on the bar and off", "Layer 3 — gameplay"]);
    assert.ok(t.tries.every((x, i) => x.to > x.from && (i === 0 || x.from >= t.tries[i - 1].to)), "tries never overlap");
  });
});

test("TIMELINE, real run: the highest point of a try is the harness's own peak for it", async () => {
  await realRun(async ({ timeline }) => {
    const t = await timeline();
    const own = (await readFile(join(REAL, "live.jsonl"), "utf8")).split("\n").filter((l) => l.includes('"attempt.end"')).map((l) => JSON.parse(l));
    own.forEach((a, i) => {
      const { from, to } = t.tries[i];
      const peak = Math.max(...t.context.filter(([s]) => s >= from && s <= to).map((p) => p[1]));
      assert.equal(peak, Math.round((1000 * a.context_peak) / a.context_window) / 10, `try ${i + 1}`);
    });
  });
});

test("TIMELINE, real run: a compaction's own reading of the context is not on the line", async () => {
  await realRun(async ({ timeline }) => {
    const t = await timeline();
    assert.equal(t.cuts.length, 2);
    for (const c of t.cuts) {
      assert.ok(c.after < c.before, `it freed room: ${c.before} → ${c.after}`);
      const next = t.context.find(([s]) => s > c.at);
      assert.equal(next[1], c.after, "the line goes on from what the compaction left");
    }
  });
});

test("TIMELINE, real run: read as it grows, it ends the same as read whole", async () => {
  let whole;
  await realRun(async ({ timeline }) => { whole = await timeline(); });
  await withRun(async (r) => {
    const live = await readFile(join(REAL, "live.jsonl"));
    const steps = await readFile(join(REAL, "agent-events.jsonl"));
    // Uneven pieces, cut mid-line: what a poll meets while two writers are at work.
    for (let i = 0; i < 7; i += 1) {
      const cut = (b, k) => Math.floor((b.length * k) / 7);
      await appendFile(join(r.cell, "live.jsonl"), live.subarray(cut(live, i), cut(live, i + 1)));
      await appendFile(r.events, steps.subarray(cut(steps, i), cut(steps, i + 1)));
      if (i < 6) await r.read();
    }
    assert.deepEqual(await r.timeline(), whole);
  });
});

// ── the recorder ─────────────────────────────────────────────────────────────

test("RECORDER: a finished step keeps how full the context was, the cached part included", () => {
  const ev = (tokens) => mapEvent({ type: "session.step.ended", data: { sessionID: "s", tokens } });
  // A real step (run 1798284829): the row used to say "in 1245" of a context that held 73,109.
  assert.deepEqual(ev({ input: 1245, output: 147, reasoning: 6181, cache: { write: 0, read: 65536 } }).context, { sent: 66781, used: 73109 });
  assert.deepEqual(ev({ input: 10, output: 5, cache: { read: 100, write: 1 } }).context, { sent: 111, used: 116 });
  // An aborted step states nothing, and nothing is made of it.
  assert.equal(ev({ input: 0, output: 0, reasoning: 0, cache: { read: 0, write: 0 } }).context, null);
  assert.equal(ev(undefined).context, null);
});

// ── the rules ────────────────────────────────────────────────────────────────

test("TIMELINE: waiting on the operator takes no width, and an open wait is stated", async () => {
  await withRun(async (r) => {
    await r.live([...START, phase(0, 1, "build"), grade(100, 1, "build", 3), { kind: "pause.start", ts: at(100) }]);
    let t = await r.timeline();
    assert.equal(t.waiting_since, at(100));
    await r.live([{ kind: "pause.end", ts: at(7300) }, phase(7300, 1, "troubleshooting"), grade(7400, 1, "troubleshooting", 0)]);
    t = await r.timeline();
    assert.equal(t.waiting_since, null);
    assert.deepEqual(t.waits, [{ at: 100, waited: 7200 }]);
    assert.deepEqual([t.waited_ms, t.end], [7200000, null]);
    assert.deepEqual([t.tries[1].from, t.tries[1].to], [100, 200], "two hours held, a hundred seconds worked");
  });
});

test("TIMELINE: a service that goes off in the middle of a try takes no width from it either, and is named", async () => {
  await withRun(async (r) => {
    await r.live([...START, phase(0, 1, "build"), { kind: "pause.start", ts: at(40), pause_kind: "service" }]);
    let t = await r.timeline();
    assert.deepEqual([t.waiting_since, t.waiting_for], [at(40), "service"]);
    await r.live([{ kind: "pause.end", ts: at(64840), pause_kind: "service" }, grade(64900, 1, "build", 3)]);
    t = await r.timeline();
    assert.deepEqual([t.waiting_since, t.waiting_for, t.waits], [null, null, [{ at: 40, waited: 64800 }]]);
    assert.deepEqual([t.tries[0].from, t.tries[0].to], [0, 100], "eighteen hours off, a hundred seconds worked");
    await r.live([{ kind: "pause.start", ts: at(64900), pause_kind: "round" }]);
    assert.equal((await r.timeline()).waiting_for, "round");
  });
});

test("TIMELINE: a compaction is placed where it began, in the record's new shape and in the old one", async () => {
  await withRun(async (r) => {
    await r.live([...START, phase(0, 1, "build"), grade(200, 1, "build", 1),
      { kind: "compaction", ts: at(330), who: "opendyno", status: "done", size_before: 720, line: 70, duration_ms: 30000 },
      { kind: "compaction", ts: at(400), who: "harness", status: "failed", size_before: null, line: null, duration_ms: 5000 },
      { kind: "compaction", ts: at(500), tokens_before: 300 }]);
    await r.steps([...step(210, 300, 500, 720), ...step(340, 390, 100, 250), ...step(510, 520, 90, 95)]);
    const t = await r.timeline();
    assert.deepEqual(t.cuts, [
      { at: 300, took: 30, before: 72, after: 10, failed: false, who: "opendyno" },
      { at: 395, took: 5, before: 25, after: 9, failed: true, who: "harness" },
      { at: 500, took: null, before: 30, after: 9, failed: false, who: null },
    ]);
    assert.equal(t.line, 70, "a record with no line does not wipe the rule");
  });
});

test("TIMELINE: a compaction the agent made inside a turn is placed when it happened, not when it was written down", async () => {
  const compacted = [["started", 110], ["ended", 130]].map(([what, s]) => ({ type: `session.compaction.${what}`, at: at(s), session_id: "ses_a" }));
  for (const [duration_ms, cut] of [[30000, { at: 100, took: 30 }], [undefined, { at: 110, took: null }]]) {
    await withRun(async (r) => {
      // It reads the 900 and is done at 130; the turn goes on, and it is written at 200.
      await r.live([...START, phase(0, 1, "build"), { kind: "compaction", ts: at(200), who: "harness", status: "done", size_before: 900, line: 70, duration_ms }, grade(210, 1, "build", 1)]);
      await r.steps([...step(5, 100, 300, 900), ...compacted, ...step(131, 150, 60, 100), ...step(151, 199, 100, 240)]);
      const t = await r.timeline();
      assert.deepEqual(t.cuts, [{ ...cut, before: 90, after: 6, failed: false, who: "harness" }]);
      assert.deepEqual(t.context.map((p) => p[1]), [30, 90, 6, 10, 10, 24], "and the step before it stays on the line");
    });
  }
});

test("TIMELINE: the rule and the window are known from the fingerprint, before anything is graded", async () => {
  await withRun(async (r) => {
    await r.print({ challenge: "backgammon", compaction: "70% of 1000" });
    await r.live([...START, phase(0, 1, "build")]);
    await r.steps(step(5, 20, 90, 150));
    const t = await r.timeline();
    assert.equal(t.line, 70);
    assert.deepEqual(t.context, [[5, 9], [20, 15]]);
  });
  await withRun(async (r) => {
    await r.print({ challenge: "backgammon", compaction: "new phases, and above 60% of 1000" });
    await r.live([...START, phase(0, 1, "build")]);
    await r.steps(step(5, 20, 90, 150));
    const t = await r.timeline();
    assert.deepEqual([t.line, t.context], [60, [[5, 9], [20, 15]]], "the rule as it is written since 2026-12-28");
  });
  await withRun(async (r) => {
    await r.print({ compaction: "off" });
    await r.live([...START, phase(0, 1, "build"), grade(9, 1, "build", 0)]);
    assert.equal((await r.timeline()).line, null, "no rule, no line");
  });
});

test("TIMELINE: a run from before the context was recorded says so with an empty line", async () => {
  await withRun(async (r) => {
    await r.live([...START, phase(0, 1, "build"), grade(60, 1, "build", 2)]);
    await r.steps([{ type: "session.step.started", at: at(1), session_id: "ses_a" },
      { type: "session.step.ended", at: at(9), session_id: "ses_a", detail: "in 5 · out 112 · reason 0" }]);
    const t = await r.timeline();
    assert.deepEqual(t.context, []);
    assert.equal(t.tries.length, 1);
  });
});

test("TIMELINE: another cell's steps in the same file are left out", async () => {
  await withRun(async (r) => {
    await r.live([...START, phase(0, 1, "build"), grade(60, 1, "build", 2)]);
    await r.steps([...step(1, 9, 100, 200), ...step(2, 8, 700, 900, "ses_b")]);
    assert.deepEqual((await r.timeline()).context, [[1, 10], [9, 20]]);
  });
});

test("TIMELINE: a resumed run is graded first, and a build handed over again is one try", async () => {
  await withRun(async (r) => {
    await r.live([...START, grade(30, 3, "build", 4), phase(31, 3, "troubleshooting"), grade(90, 3, "troubleshooting", 0),
      phase(91, 4, "build"), phase(150, 4, "build")]);
    const t = await r.timeline();
    assert.deepEqual(t.tries.map((x) => [x.kind, x.from, x.to]), [["build", 0, 30], ["fix", 31, 90]]);
    assert.deepEqual(t.open, { phase: 4, kind: "build", from: 91 });
  });
});

// ── a run resumed from a save ────────────────────────────────────────────────

const SUBJECT = "openrouter/anthropic-claude/run-1";
/** Several runs under one root, each a tree of its own: `cells[tree]` writes it, `read(tree)` is its timeline. */
async function withRuns(fn) {
  const runsRoot = await mkdtemp(join(tmpdir(), "timeline-"));
  const lines = (rows) => rows.map((r) => JSON.stringify(r)).join("\n") + "\n";
  const dirOf = (tree, seq = 0) => join(runsRoot, tree, SUBJECT, "variantA", `cell-000${seq}`);
  const write = async (tree, live, { steps = [], from = null, attempt = null, seq = 0, saves = {} } = {}) => {
    const cell = dirOf(tree, seq);
    await mkdir(cell, { recursive: true });
    await appendFile(join(cell, "live.jsonl"), lines(live));
    if (steps.length) await appendFile(join(runsRoot, tree, SUBJECT, "agent-events.jsonl"), lines(steps));
    if (from) await writeFile(join(cell, "resume.json"), JSON.stringify({ resumed_from: from, checkpoint_attempt: attempt }));
    for (const [cp, wall_ts] of Object.entries(saves)) {
      await mkdir(join(cell, "checkpoints", cp), { recursive: true });
      await writeFile(join(cell, "checkpoints", cp, "cp.json"), JSON.stringify({ attempt: Number(cp.slice(3)), wall_ts }));
    }
  };
  const read = async (tree, seq = 0) =>
    (await readCell({ runsRoot, benchRoot: BENCH, cell: { run_dir: `${tree}/${SUBJECT}`, sequence_index: seq } })).patch.timeline;
  const save = (tree, cp, seq = 0) => join(dirOf(tree, seq), "checkpoints", cp);
  try {
    await fn({ runsRoot, write, read, save, move: (tree, to) => mkdir(join(runsRoot, to), { recursive: true }).then(() => rename(join(runsRoot, tree), join(runsRoot, to, tree))) });
  } finally {
    await rm(runsRoot, { recursive: true, force: true });
  }
}
const try_ = (n, s, p, kind, failed, more = {}) => grade(s, p, kind, failed, { attempt: n, ...more });
/** Phase 1 passes on its second try; phase 2 is tried three times, the last one after the save. */
const FIRST = [
  ...START,
  phase(0, 1, "build"), try_(1, 100, 1, "build", 5), phase(100, 1, "troubleshooting"), try_(2, 160, 1, "troubleshooting", 0),
  phase(160, 2, "build"), { kind: "compaction", ts: at(200), size_before: 800, duration_ms: 10_000, line: 70, status: "done", who: "opendyno" },
  try_(3, 300, 2, "build", 4), { kind: "pause.start", ts: at(300) }, { kind: "pause.end", ts: at(330) },
  phase(330, 2, "troubleshooting"), try_(4, 400, 2, "troubleshooting", 3), { kind: "cell.end", ts: at(420), outcome: "stopped", terminal_reason: "stopped" },
];
const FIRST_STEPS = [...step(10, 90, 100, 300), ...step(110, 190, 400, 800), ...step(210, 290, 100, 200), ...step(340, 390, 210, 250)];
/** An hour later: the save graded again, then two tries. */
const AGAIN = [
  { kind: "run.start", ts: at(4000) }, { kind: "cell.start", ts: at(4000), session_id: "ses_b" },
  phase(4005, 2, "build"), try_(1, 4020, 2, "build", 2, { session_id: "ses_b" }), { kind: "pause.start", ts: at(4020) }, { kind: "pause.end", ts: at(4030) },
  phase(4030, 2, "troubleshooting"), try_(2, 4130, 2, "troubleshooting", 1, { session_id: "ses_b" }), phase(4130, 2, "troubleshooting"),
];

test("RESUMED: the run it came from stands in front, up to the save, and its first grade is the save's", async () => {
  await withRuns(async ({ write, read, save }) => {
    await write("1700000000", FIRST, { steps: FIRST_STEPS });
    await write("1700004000", AGAIN, { from: save("1700000000", "cp-03"), attempt: 3, steps: step(4040, 4120, 50, 150, "ses_b") });
    const t = await read("1700004000");
    assert.deepEqual(
      t.tries.map((x) => [x.phase, x.kind, x.from, x.to, x.failed]),
      // Try 4 was made after the save and thrown away with it; the save's 4 failing are 2 by the grade it got again.
      [[1, "build", 0, 100, 5], [1, "fix", 100, 160, 0], [2, "build", 160, 300, 2], [2, "fix", 300, 400, 1]],
    );
    assert.deepEqual(t.open, { phase: 2, kind: "fix", from: 400 });
    assert.equal(t.started, at(0));
    assert.deepEqual(t.waits, [{ at: 300, waited: 3720 }, { at: 300, waited: 10 }], "where it was taken up again is a wait");
    // The clock the panel counts on: now, less the start, less what was no work.
    assert.equal((at(4150) - t.started - t.waited_ms) / 1000, 420);
    assert.deepEqual(t.context.at(-1), [390, 15]);
    assert.deepEqual(t.context.filter(([s]) => s === 300), [[300, 20], [300, 5]], "the new session starts where the save was made");
    assert.ok(t.context.every(([s], i) => i === 0 || s >= t.context[i - 1][0]) && !t.context.some(([, p]) => p === 25), "nothing from after the save");
    assert.deepEqual(t.cuts.map((c) => [c.at, c.before]), [[190, 80]]);
    assert.equal(t.outcome, null, "how the run before ended is not how this one did");
    assert.deepEqual(t.phases.map((p) => p.n), [1, 2]);
  });
});

test("RESUMED: until its save is graded again it rests where the save was made", async () => {
  await withRuns(async ({ write, read, save }) => {
    await write("1700000000", FIRST);
    await write("1700004000", AGAIN.slice(0, 3), { from: save("1700000000", "cp-03"), attempt: 3 });
    const before = await read("1700004000");
    assert.deepEqual([before.tries.length, before.tries.at(-1).failed, before.open], [3, 4, null]);
    await write("1700004000", AGAIN.slice(3));
    assert.equal((await read("1700004000")).tries.length, 4, "and it goes on by itself");
  });
});

test("RESUMED: a run resumed from a resumed run carries them all, wherever a reset has moved them", async () => {
  await withRuns(async ({ write, read, save, move }) => {
    await write("1700000000", FIRST);
    await write("1700004000", AGAIN, { from: save("1700000000", "cp-03"), attempt: 3 });
    const third = [{ kind: "run.start", ts: at(9000) }, phase(9000, 2, "build"), try_(1, 9010, 2, "build", 0), phase(9010, 3, "build"), try_(2, 9110, 3, "build", 7)];
    await write("1700009000", third, { from: save("1700004000", "cp-02"), attempt: 2 });
    await move("1700000000", "backups/1700004000");
    await move("1700004000", "backups/1700009000");
    const t = await read("1700009000");
    assert.deepEqual(t.tries.map((x) => [x.phase, x.to, x.failed]), [[1, 100, 5], [1, 160, 0], [2, 300, 2], [2, 400, 0], [3, 500, 7]]);
    assert.ok(t.tries[3].passed, "the save passed when it was graded again");
  });
});

test("RESUMED: from the cell beside it, and still so once both have moved", async () => {
  await withRuns(async ({ write, read, save, move, runsRoot }) => {
    await write("1700000000", FIRST);
    await write("1700000000", AGAIN, { from: save("1700000000", "cp-03"), attempt: 3, seq: 1 });
    assert.equal((await read("1700000000", 1)).tries.length, 4);
    await move("1700000000", "backups/1700005000");
    const { patch } = await readCell({ runsRoot, benchRoot: BENCH, cell: { run_dir: `backups/1700005000/1700000000/${SUBJECT}`, sequence_index: 1 } });
    assert.equal(patch.timeline.tries.length, 4);
  });
});

test("RESUMED: a run that broke off before its last grade was written down ends with the save", async () => {
  await withRuns(async ({ write, read, save }) => {
    const broken = [...FIRST.slice(0, 6), phase(160, 2, "build"), { kind: "cell.end", ts: at(330), outcome: "crashed" }];
    await write("1700000000", broken, { saves: { "cp-03": at(290) } });
    await write("1700004000", AGAIN, { from: save("1700000000", "cp-03"), attempt: 3 });
    const t = await read("1700004000");
    assert.deepEqual(t.tries.map((x) => [x.phase, x.from, x.to, x.failed]), [[1, 0, 100, 5], [1, 100, 160, 0], [2, 160, 290, 2], [2, 290, 390, 1]]);
  });
});

test("RESUMED: from a run that is gone, or round in a circle, it is its own run alone", async () => {
  await withRuns(async ({ write, read, save }) => {
    await write("1700004000", AGAIN, { from: save("1700000000", "cp-03"), attempt: 3 });
    assert.deepEqual([(await read("1700004000")).tries.length, (await read("1700004000")).started], [2, at(4000)]);
    await write("1700006000", FIRST, { from: save("1700007000", "cp-01"), attempt: 1 });
    await write("1700007000", FIRST, { from: save("1700006000", "cp-01"), attempt: 1 });
    assert.ok((await read("1700006000")).tries.length >= 4);
  });
});

test("TIMELINE: the number of phases is the run's own word, else a plan that still names its phases", async () => {
  await withRun(async (r) => {
    await r.live([...START, phase(0, 1, "build", "One", { phase_total: 9 })]);
    assert.equal((await r.timeline()).total, 9);
  });
  const bench = await mkdtemp(join(tmpdir(), "timeline-bench-"));
  try {
    await mkdir(join(bench, "task/chess/prompts"), { recursive: true });
    await writeFile(join(bench, "task/chess/prompts/phase-plan.json"), JSON.stringify({ phases: [{ index: 1, name: "One" }, { index: 2, name: "Two" }] }));
    for (const [name, want] of [["One", 2], ["Another plan's phase", null]]) {
      await withRun(async (r) => {
        await r.print({ challenge: "chess" });
        await r.live([...START, phase(0, 1, "build", name)]);
        assert.equal((await r.timeline()).total, want, name);
      }, { benchRoot: bench });
    }
  } finally {
    await rm(bench, { recursive: true, force: true });
  }
});

test("TIMELINE: how a run ended is carried as the harness said it; no stream is a stated absence", async () => {
  await withRun(async (r) => {
    assert.equal((await r.read()).ok, false);
    await r.live([...START, phase(0, 1, "build"), { kind: "cell.end", ts: at(50), outcome: "stopped", terminal_reason: "stopped" }]);
    const t = await r.timeline();
    assert.deepEqual([t.outcome, t.ended - t.started, t.end], ["stopped", 50000, 50]);
  });
});

// ── helpers ──────────────────────────────────────────────────────────────────

/** One helper line as the harness writes it: `session_id` is the LEAD's, null fields are absent. */
const helper = (s, h = "ses_h1", more = {}) => ({
  kind: "helper", ts: at(s), session_id: "ses_a", helper_id: h, round: 1,
  name: "Write the rules", agent: "general", state: "working", started_at: at(s), ...more,
});

test("HELPERS: a finished helper folds to one whole shape", async () => {
  await withRun(async (r) => {
    await r.live([...START,
      helper(10, "ses_h1", { used: 5000, size: 100000, lead_waiting: true }),
      helper(20, "ses_h1", { started_at: at(10), state: "finished", ended_at: at(20), used: 8000, size: 100000, lead_waiting: false })]);
    const t = await r.timeline();
    assert.deepEqual(t.helpers, [{
      id: "ses_h1", by: null, name: "Write the rules", kind: "general",
      model: null, level: null,
      spans: [{ from: 10, to: 20 }], state: "finished", now: 8, most: 8, why: null,
      used: 8000, size: 100000, tokens: null,
    }]);
    assert.equal(t.lead_waiting, false);
  });
});

test("HELPERS: tokens, used and size are carried raw beside now and most", async () => {
  await withRun(async (r) => {
    const tokens = { input: 1200, output: 340, reasoning: 80, cache_read: 9000, cache_write: 150, turns: 4, cost_usd: 0.0123 };
    const plain = { input: 1, output: 2, reasoning: 0, cache_read: 3, cache_write: 4, turns: 1 };
    await r.live([...START,
      helper(10, "ses_h1", { used: 5000, size: 100000, tokens }),
      helper(20, "ses_h1", { started_at: at(10), state: "finished", ended_at: at(20), used: 8000, size: 100000, tokens }),
      helper(30, "ses_h2", { tokens: plain })]);
    const t = await r.timeline();
    const [h1, h2] = t.helpers;
    assert.deepEqual([h1.used, h1.size], [8000, 100000], "raw tokens of the newest request and its window");
    assert.deepEqual(h1.tokens, tokens);
    assert.deepEqual([h1.now, h1.most], [8, 8], "now and most stay percentages");
    assert.deepEqual(h2.tokens, plain);
    assert.equal("cost_usd" in h2.tokens, false, "cost_usd only when the wire had a real number");
    assert.deepEqual([h2.used, h2.size, h2.now, h2.most], [null, null, null, null]);
  });
});

test("HELPERS: a line without tokens keeps the last known counts, and never invents zeros", async () => {
  await withRun(async (r) => {
    const tokens = { input: 10, output: 5, reasoning: 0, cache_read: 100, cache_write: 1, turns: 2 };
    await r.live([...START,
      helper(10, "ses_h1", { tokens }),
      helper(20, "ses_h1", { started_at: at(10), state: "finished", ended_at: at(20) }),
      helper(30, "ses_h2", { used: 500, size: 1000 })]);
    const [h1, h2] = (await r.timeline()).helpers;
    assert.deepEqual(h1.tokens, tokens, "a later line with no metrics does not erase what was known");
    assert.deepEqual([h1.used, h1.size], [null, null], "used and size are unknown");
    assert.deepEqual([h2.used, h2.size, h2.tokens], [500, 1000, null], "a helper with no tokens says null");
  });
});

test("HELPERS: a working helper has no end, and now is of its own size, not the lead's window", async () => {
  await withRun(async (r) => {
    await r.print({ compaction: "70% of 1000" });
    await r.live([...START, helper(10, "ses_h1", { used: 4000, size: 10000 })]);
    const t = await r.timeline();
    const h = t.helpers[0];
    assert.deepEqual(h.spans, [{ from: 10, to: null }]);
    assert.deepEqual([h.state, h.now, h.most, h.why], ["working", 40, 40, null]);
    assert.equal(h.window, undefined, "a helper has no window of the lead's");
  });
});

test("HELPERS: rounds are spans oldest first, and most is the highest share seen in any of them", async () => {
  await withRun(async (r) => {
    await r.live([...START,
      helper(10, "ses_h1", { used: 40000, size: 100000 }),
      helper(20, "ses_h1", { started_at: at(10), state: "finished", ended_at: at(20), used: 50000, size: 100000 }),
      helper(30, "ses_h1", { round: 2, used: 7000, size: 100000 })]);
    const t = await r.timeline();
    const h = t.helpers[0];
    assert.deepEqual(h.spans, [{ from: 10, to: 20 }, { from: 30, to: null }]);
    assert.deepEqual([h.state, h.now, h.most], ["working", 7, 50]);
  });
});

test("HELPERS: a round nobody saw the end of was over when the next one began", async () => {
  await withRun(async (r) => {
    await r.live([...START, helper(10, "ses_h1"), helper(30, "ses_h1", { round: 2, started_at: at(30) })]);
    const [h] = (await r.timeline()).helpers;
    assert.deepEqual(h.spans, [{ from: 10, to: 30 }, { from: 30, to: null }], "one bar still open, not two");
  });
});

test("HELPERS: an errored helper says its state and its error word as they were written", async () => {
  await withRun(async (r) => {
    await r.live([...START,
      helper(10, "ses_h1", { used: 2000, size: 10000, state: "error", ended_at: at(12), error: "timed out after 600 s" })]);
    const h = (await r.timeline()).helpers[0];
    assert.deepEqual([h.state, h.why, h.now, h.most], ["error", "timed out after 600 s", 20, 20]);
    assert.deepEqual(h.spans, [{ from: 10, to: 12 }]);
    // A later line that states no error has none: the line is the whole truth.
    await r.live([helper(15, "ses_h1", { started_at: at(10), state: "aborted", ended_at: at(15), used: 2000, size: 10000 })]);
    assert.deepEqual([(await r.timeline()).helpers[0].state, (await r.timeline()).helpers[0].why], ["aborted", null]);
  });
});

test("HELPERS: used or size unknown leaves now and most unsaid, never zero", async () => {
  await withRun(async (r) => {
    await r.live([...START,
      helper(10, "ses_h1", { state: "finished", ended_at: at(20) }),
      helper(25, "ses_h2", { state: "finished", ended_at: at(30), used: 5000 }),
      helper(35, "ses_h3", { state: "finished", ended_at: at(40), used: 5000, size: 0 })]);
    const t = await r.timeline();
    assert.deepEqual(t.helpers.map((h) => [h.id, h.now, h.most]), [["ses_h1", null, null], ["ses_h2", null, null], ["ses_h3", null, null]]);
  });
});

test("HELPERS: lead_waiting is true, false, or unsaid — from a helper line or a heartbeat", async () => {
  await withRun(async (r) => {
    await r.live([...START, phase(0, 1, "build")]);
    assert.equal((await r.timeline()).lead_waiting, null, "nobody said");
    await r.live([helper(10, "ses_h1", { lead_waiting: true })]);
    assert.equal((await r.timeline()).lead_waiting, true);
    await r.live([{ kind: "heartbeat", ts: at(12), lead_waiting: false }]);
    assert.equal((await r.timeline()).lead_waiting, false);
    await r.live([{ kind: "heartbeat", ts: at(14) }]);
    assert.equal((await r.timeline()).lead_waiting, false, "a beat that does not say keeps the last word");
    await r.live([helper(16, "ses_h1", { started_at: at(10), state: "finished", ended_at: at(16), lead_waiting: true })]);
    assert.equal((await r.timeline()).lead_waiting, true);
  });
  await withRun(async (r) => {
    await r.live([...START, { kind: "heartbeat", ts: at(12) }]);
    assert.equal((await r.timeline()).lead_waiting, null, "a run that says nothing of it is unsaid");
  });
});

test("HELPERS: a run with no helpers has an empty list and an unsaid lead_waiting", async () => {
  await withRun(async (r) => {
    await r.live([...START, phase(0, 1, "build"), grade(60, 1, "build", 0)]);
    const t = await r.timeline();
    assert.deepEqual(t.helpers, []);
    assert.equal(t.lead_waiting, null);
  });
});

test("HELPERS: by names the parent only when it is another helper, and helpers stand oldest first", async () => {
  await withRun(async (r) => {
    await r.live([...START,
      helper(40, "ses_h2", { name: "Check the rules", parent_id: "ses_h1", used: 1000, size: 10000 }),
      helper(10, "ses_h1", { parent_id: "ses_a", used: 1000, size: 10000 }),
      helper(20, "ses_h3", { name: "Third" })]);
    const t = await r.timeline();
    assert.deepEqual(t.helpers.map((h) => [h.id, h.by, h.name]), [
      ["ses_h1", null, "Write the rules"], ["ses_h3", null, "Third"], ["ses_h2", "ses_h1", "Check the rules"],
    ]);
  });
});

test("HELPERS: model and level are carried from the helper line, null when unsaid", async () => {
  await withRun(async (r) => {
    await r.live([...START,
      helper(10, "ses_h1", { model: "deepseek/deepseek-v4.1-flash", level: 1, used: 1000, size: 10000 }),
      helper(20, "ses_h2", { parent_id: "ses_h1", model: "glm-5", level: 2, used: 1000, size: 10000 })]);
    const t = await r.timeline();
    assert.deepEqual(t.helpers.map((h) => [h.id, h.model, h.level]), [
      ["ses_h1", "deepseek/deepseek-v4.1-flash", 1],
      ["ses_h2", "glm-5", 2],
    ]);
  });
});

test("HELPERS: a helper_id is never a lead session — its steps, tries and phases stay its own", async () => {
  await withRun(async (r) => {
    await r.print({ compaction: "70% of 1000" });
    await r.live([...START, phase(0, 1, "build"), helper(10, "ses_h1", { used: 5000, size: 100000 })]);
    await r.steps(step(5, 20, 90, 150, "ses_h1"));
    let t = await r.timeline();
    assert.deepEqual(t.context, [], "a helper's session is not the lead's");
    assert.deepEqual(t.tries, []);
    assert.deepEqual(t.phases.map((p) => p.n), [1], "only the lead's phases");
    assert.deepEqual(t.helpers.map((h) => h.id), ["ses_h1"], "the helper still folds, as a helper");
    await r.steps(step(30, 40, 100, 200));
    t = await r.timeline();
    assert.deepEqual(t.context, [[30, 10], [40, 20]], "the lead's own steps still fold");
  });
});

test("RESUMED: the helpers of the run before stand in front of this run's own", async () => {
  await withRuns(async ({ write, read, save }) => {
    const firstHelpers = [
      helper(100, "ses_h1", { used: 1000, size: 10000 }),
      helper(200, "ses_h1", { started_at: at(100), state: "finished", ended_at: at(200), used: 2000, size: 10000, lead_waiting: true }),
    ];
    await write("1700000000", [...FIRST.slice(0, -1), ...firstHelpers, FIRST.at(-1)], { steps: FIRST_STEPS });
    const againHelpers = [
      helper(4040, "ses_h2", { session_id: "ses_b", used: 3000, size: 10000 }),
      helper(4060, "ses_h2", { session_id: "ses_b", started_at: at(4040), state: "finished", ended_at: at(4060), used: 3000, size: 10000 }),
    ];
    await write("1700004000", [...AGAIN, ...againHelpers], { from: save("1700000000", "cp-03"), attempt: 3, steps: step(4040, 4120, 50, 150, "ses_b") });
    const t = await read("1700004000");
    assert.deepEqual(t.helpers, [
      { id: "ses_h1", by: null, name: "Write the rules", kind: "general", model: null, level: null, spans: [{ from: 100, to: 200 }], state: "finished", now: 20, most: 20, why: null, used: 2000, size: 10000, tokens: null },
      { id: "ses_h2", by: null, name: "Write the rules", kind: "general", model: null, level: null, spans: [{ from: 310, to: 330 }], state: "finished", now: 30, most: 30, why: null, used: 3000, size: 10000, tokens: null },
    ]);
    assert.equal(t.lead_waiting, null, "the run before's lead_waiting is not this run's");
  });
});

// ── reviews ──────────────────────────────────────────────────────────────────

/** One review line as the harness writes it: `session_id` is the LEAD's, `started_at` the review's start. */
const review = (s, state, more = {}) => ({
  kind: "review", ts: at(s), session_id: "ses_a", state, started_at: at(s), ...more,
});

test("REVIEWS: a working row then a finished row folds to one span, and is no longer reviewing", async () => {
  await withRun(async (r) => {
    await r.live([...START,
      review(10, "working"),
      review(30, "finished", { started_at: at(10), ended_at: at(30) })]);
    const t = await r.timeline();
    assert.deepEqual(t.reviews, [{ from: 10, to: 30, state: "finished" }]);
    assert.equal(t.reviewing, false);
  });
});

test("REVIEWS: a lone working row is reviewing still, with no completed span", async () => {
  await withRun(async (r) => {
    await r.live([...START, review(10, "working")]);
    const t = await r.timeline();
    assert.equal(t.reviewing, true);
    assert.deepEqual(t.reviews, []);
  });
});

test("REVIEWS: a review cut by the ten-minute hold keeps state cut", async () => {
  await withRun(async (r) => {
    await r.live([...START,
      review(10, "working"),
      review(25, "cut", { started_at: at(10), ended_at: at(25) })]);
    const t = await r.timeline();
    assert.deepEqual(t.reviews, [{ from: 10, to: 25, state: "cut" }]);
    assert.equal(t.reviewing, false);
  });
});

test("REVIEWS: two reviews in a row fold to two spans, oldest first", async () => {
  await withRun(async (r) => {
    await r.live([...START,
      review(10, "working"),
      review(20, "finished", { started_at: at(10), ended_at: at(20) }),
      review(30, "working"),
      review(45, "finished", { started_at: at(30), ended_at: at(45) })]);
    const t = await r.timeline();
    assert.deepEqual(t.reviews, [
      { from: 10, to: 20, state: "finished" },
      { from: 30, to: 45, state: "finished" },
    ]);
    assert.equal(t.reviewing, false);
  });
});
