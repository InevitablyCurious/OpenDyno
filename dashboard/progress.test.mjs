// PROGRESS: what it says, what it draws, and what a block tells when pointed at.
// The run it draws is a slice of a real one, read by the real source
// (control/board/fixtures/real-run): this panel's predecessor passed every test on
// made-up samples and drew "not observed" over every real run.

import { test } from "node:test";
import assert from "node:assert/strict";
import { cp, mkdir, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { readCell } from "../control/board/sources/timeline.mjs";
import { cellView } from "./board.js";
import { blockAt, blockFacts, progressModel, renderProgress, sentence } from "./panels/progress.js";
import { rowHeight } from "./panels/fit.js";

const HERE = dirname(fileURLToPath(import.meta.url));

async function realTimeline() {
  const root = await mkdtemp(join(tmpdir(), "progress-"));
  try {
    const cell = join(root, "1/m/variantA/cell-0000");
    await mkdir(cell, { recursive: true });
    await cp(join(HERE, "../control/board/fixtures/real-run/live.jsonl"), join(cell, "live.jsonl"));
    await cp(join(HERE, "../control/board/fixtures/real-run/agent-events.jsonl"), join(root, "1/m/agent-events.jsonl"));
    return (await readCell({ runsRoot: root, benchRoot: join(HERE, ".."), cell: { run_dir: "1/m", sequence_index: 0 } })).patch.timeline;
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}
const REAL = await realTimeline();

const T0 = 1700000000000;
/** A small run: phase 1 passed on its third try, phase 2 being fixed. */
const small = (over = {}) => ({
  started: T0, ended: null, end: null, waited_ms: 0, outcome: null, reason: null, total: 14, line: 70, window: 1000,
  phases: [{ n: 1, name: "Backend 1 — engine" }, { n: 2, name: "The buttons" }],
  tries: [
    { phase: 1, kind: "build", from: 0, to: 600, failed: 11, passed: false },
    { phase: 1, kind: "fix", from: 600, to: 900, failed: 4, passed: false },
    { phase: 1, kind: "fix", from: 900, to: 1200, failed: 0, passed: true },
    { phase: 2, kind: "build", from: 1230, to: 1800, failed: 3, passed: false },
  ],
  open: { phase: 2, kind: "fix", from: 1800 },
  waits: [], waiting_since: null,
  context: [[0, 5], [600, 30], [640, 9], [1200, 40], [1230, 12], [1800, 45]],
  cuts: [{ at: 610, took: 20, before: 30, after: 9, failed: false, who: "opendyno" }],
  ...over,
});
const view = (timeline, state = "running", over = {}) => ({ runs: { list: [{}] }, run: { state }, cell_sources: [{ id: "timeline" }], timeline, ...over });
const NOW = T0 + 2400 * 1000;
const html = (t, state, over, now = NOW) => renderProgress(view(t, state, over), now);
/** The words a reader sees, in order. */
const words = (h) => [...h.replace(/<svg[\s\S]*?<\/svg>/g, "").matchAll(/>([^<>]+)</g)].map((m) => m[1].trim()).filter(Boolean);
const count = (h, cls) => h.split(`class="${cls}`).length - 1;

test("PROGRESS, a real run: every try is a block, every pass a tick, every compaction a cut", () => {
  const h = html({ ...REAL, ended: REAL.started + 700000, end: 690, outcome: "stopped" }, "complete");
  assert.equal(count(h, "prog-block"), REAL.tries.length + 1);
  assert.equal(count(h, "prog-pass"), 2);
  assert.equal(count(h, "prog-cut"), 2);
  assert.ok(count(h, "prog-line") >= 3, "the line starts anew after each compaction");
  assert.doesNotMatch(h, /NaN|undefined|null|not recorded/);
});

test("PROGRESS says it in one line and hardly another word", () => {
  const w = words(html(small()));
  assert.deepEqual(w.slice(0, 4), ["PROGRESS", "Fixing phase 2 of 14", "3 checks failing", "40 min"]);
  assert.ok(w.length <= 11, `the operator asked for almost no text; this is ${w.length}: ${w.join(" | ")}`);
  assert.doesNotMatch(/prog-bar">([\s\S]*?)<\/div>/.exec(html(small()))[1], />[^<]/, "and none of it on the bar");
  assert.deepEqual(w.filter((x) => /Engine|The buttons/.test(x)), ["The buttons"], "only the phase it is in is named");
  assert.equal(count(html(small()), "prog-here"), 1, "and set apart from the ones before it");
  assert.equal(count(html(small({ tries: [], open: { phase: 1, kind: "build", from: 2.5 } })), "prog-here is-all"), 1, "with none before it, there is nothing to set it apart from");
});

test("PROGRESS: the line of words, for every way a run can stand", () => {
  const say = (t, state, over) => words(html(t, state, over))[1];
  const ended = (outcome) => small({ ended: NOW, end: 2400, outcome });
  assert.equal(say(small({ open: { phase: 2, kind: "build", from: 1800 } })), "Building phase 2 of 14");
  assert.equal(say(small({ total: null })), "Fixing phase 2", "a total nobody stated is left out");
  assert.equal(say(small(), "running", { run: { state: "running", phase: "backend" } }), "Checking phase 2 of 14");
  assert.equal(say(small(), "stalled"), "No sign of life in phase 2 of 14");
  assert.deepEqual(words(html(small({ waiting_since: NOW - 1000 }))).slice(1, 3), ["Waiting on you", "phase 2 of 14"]);
  assert.deepEqual(words(html(small({ waiting_since: NOW - 1000, waiting_for: "service" }))).slice(1, 3), ["Model's service is off", "phase 2 of 14"]);
  assert.equal(say(ended("stopped"), "complete"), "Stopped in phase 2 of 14");
  assert.equal(say(ended("crashed"), "failed"), "Crashed in phase 2 of 14");
  assert.equal(say(ended("error_cap"), "complete"), "Ended in phase 2 of 14");
  assert.equal(say({ ...ended("failed"), reason: "spend_limit" }, "complete"), "Spend limit, phase 2 of 14");
  assert.equal(say(ended("passed"), "complete"), "All 14 phases passed");
  assert.equal(say(small({ tries: small().tries.slice(0, 3), open: null })), "Passed phase 1 of 14");
  assert.equal(say(small({ open: null })), "Fixing phase 2 of 14", "its checks failed: the next thing is the fix, not a pass");
  assert.equal(say(small({ phases: [], tries: [], open: null, context: [], cuts: [] })), "Starting");
});

test("PROGRESS: a review in progress is said in a pill, over the phase's own words", () => {
  const m = progressModel(view(small({ reviewing: true })), NOW);
  assert.equal(m.reviewing, true);
  assert.deepEqual(sentence(m), { pill: "Learning", words: "phase 2 of 14" });
  const off = progressModel(view(small()), NOW);
  assert.equal(off.reviewing, false);
  assert.equal("pill" in sentence(off), false, "no pill when no review is running");
  assert.equal(progressModel(view(small())).reviewing, false, "an unsaid review flag is not reviewing");
  assert.match(html(small({ reviewing: true })), /<b class="prog-pill">Learning<\/b><span>phase 2 of 14<\/span>/);
});

test("PROGRESS: the arrow says which way the failing checks went since the phase's first try", () => {
  const tries = (a, b) => small({ tries: [{ phase: 1, kind: "build", from: 0, to: 9, failed: a, passed: false }, { phase: 1, kind: "fix", from: 9, to: 20, failed: b, passed: false }], open: null });
  assert.match(html(tries(43, 49)), /prog-arrow is-up/);
  assert.match(html(tries(3, 1)), /prog-arrow is-down/);
  assert.doesNotMatch(html(tries(3, 3)), /prog-arrow/);
  assert.match(html(tries(3, 1)), /1 check failing/);
});

test("PROGRESS: before there is any data the bar is already there, full length and empty", () => {
  for (const h of [renderProgress({ runs: { list: [] } }, NOW), html(small({ phases: [], tries: [], open: null, context: [], cuts: [] }))]) {
    assert.equal(count(h, "prog-block is-empty"), 1);
    assert.equal(count(h, "prog-block"), 1);
  }
  assert.equal(count(html(small()), "prog-block is-empty"), 0);
});

test("PROGRESS: with no picture it says why, in a few words", () => {
  const say = (v) => words(renderProgress(v, NOW))[1];
  assert.equal(say({ runs: { list: [] } }), "No run yet");
  assert.equal(say(view(null, "running")), "Starting");
  assert.equal(say(view(null, "complete")), "This run left no record");
  // A live card is a just-started run even while its control-plane state is
  // still null and its timeline has no line yet.
  assert.equal(say(view(null, null, { active_live: true })), "Starting");
  assert.equal(say(view(null, "complete", { active_live: false })), "This run left no record");
  assert.equal(say(view(null, null, { run_view: { state: "loading" } })), "Loading this run");
  assert.equal(say(view(undefined, "complete", { cell_sources: [{ id: "cost" }] })), "Refresh the control plane to see this");
});

test("PROGRESS: the bar is full length from the first minute, and stays full as the run goes on", () => {
  /** Where the bar's last block ends, in percent of the whole length. */
  const reach = (t, min, state = "running") => {
    const m = progressModel(view(t, state), T0 + min * 60000);
    return [m.share(m.blocks[0].from), m.share(m.blocks.at(-1).to)];
  };
  // A run takes a few seconds to set up before its first phase: they leave no gap at the left.
  const young = small({ tries: [], open: { phase: 1, kind: "build", from: 2.5 }, context: [], cuts: [] });
  for (const min of [0, 0.1, 1, 30, 300]) assert.deepEqual(reach(young, min), [0, 100], `one block, ${min} min in`);
  for (const min of [31, 40, 58, 61, 600]) assert.deepEqual(reach(small(), min), [0, 100], `five blocks, ${min} min in`);
  // Between two tries nothing is being worked on: it rests at the last one's end, and the clock goes on.
  const between = small({ open: null, cuts: [{ at: 1850, took: 20, before: 45, after: null, failed: false, who: "opendyno" }] });
  assert.deepEqual(reach(between, 32), [0, 100]);
  assert.equal(progressModel(view(between), T0 + 32 * 60000).upTo, 1920);
  assert.equal(count(html(between), "prog-cut"), 0, "what came after its end waits for the next try");
  assert.deepEqual(reach(small({ ended: NOW, end: 2400, outcome: "stopped" }), 9999, "complete"), [0, 100], "and as it ended, whenever it is looked at");
  // The older blocks make the room: the same try takes a smaller share later on.
  const width = (min) => progressModel(view(small()), T0 + min * 60000).share(600);
  assert.ok(width(40) > width(60));
  assert.doesNotMatch(html(small()), /NaN/);
});

test("PROGRESS: a wait stops the clock, and only a long one leaves a mark", () => {
  const held = small({ waiting_since: T0 + 2000 * 1000, waited_ms: 100 * 1000 });
  assert.equal(progressModel(view(held), NOW).upTo, 1900);
  assert.equal(count(html(small({ waits: [{ at: 600, waited: 6 }, { at: 900, waited: 7200 }] })), "prog-wait"), 1);
});

test("PROGRESS: the rule's line is drawn for a run that has the rule, and for no other", () => {
  assert.ok(words(html(small())).includes("70%"));
  const none = html(small({ line: null }));
  assert.equal(count(none, "prog-rule"), 0);
  assert.ok(!words(none).includes("70%"));
});

test("PROGRESS: how full it is now is said beside the line's end, never on the bar or on the rule's number", () => {
  const top = (pct, line = 70) => Number(/prog-full" style="top:([\d.-]+)px/.exec(html(small({ line, context: [[0, 5], [1800, pct]] })))[1]);
  for (const line of [70, null]) for (let pct = 0; pct <= 100; pct += 1) {
    const from = top(pct, line);
    assert.ok(from >= 0 && from + 16 <= 61, `${pct}% is said at ${from}px, inside the 58 of the context and the 3 under it`);
    if (line) assert.ok(from + 3 >= 17.4, `${pct}% stays under the 70% line's own number`);
  }
  assert.equal(count(html(small({ ended: NOW, end: 2400, outcome: "stopped" }), "complete"), "prog-full"), 0, "a run that ended is not at any level now");
});

test("PROGRESS: a context nobody recorded is said, and one not known yet is not called missing", () => {
  const bare = (over) => words(html(small({ context: [], ...over })));
  assert.ok(bare({}).includes("context not recorded"));
  assert.equal(count(html(small({ context: [] })), "prog-cut"), 0, "no line, so nothing to cut");
  assert.ok(bare({ window: null }).includes("context"));
});

test("PROGRESS: a block tells its own facts when it is pointed at", () => {
  const m = progressModel(view(small()), NOW);
  assert.deepEqual(blockFacts(m, 1), {
    title: "Engine, try 2",
    rows: [["fixing", "5 min"], ["checks failing", "4"], ["context", "30% to 30%"], ["compacted", "30% to 9%"]],
  });
  assert.deepEqual(blockFacts(m, 2).rows[1], ["checks failing", "none, passed"]);
  assert.deepEqual(blockFacts(m, 4).rows[1], ["checks", "not run yet"]);
  assert.equal(blockFacts(m, 9), null);
  const own = progressModel(view(small({ cuts: [{ at: 700, took: 3, before: 80, after: 20, failed: false, who: "harness" }, { at: 800, took: 3, before: 82, after: null, failed: true, who: "opendyno" }] })), NOW);
  assert.deepEqual(blockFacts(own, 1).rows.slice(3), [["agent compacted", "80% to 20%"], ["compaction", "failed"]]);
  const after = progressModel(view(small({ cuts: [{ at: 1210, took: 9, before: 72, after: 12, failed: false, who: "opendyno" }] })), NOW);
  assert.deepEqual(blockFacts(after, 2).rows.at(-1), ["compacted", "72% to 12%"], "one made between two tries is told by the try it followed");
  assert.equal(blockFacts(after, 3).rows.some(([k]) => k === "compacted"), false);
  // One line each: the card is 27 characters wide.
  const rows = [m, own, after].flatMap((x) => x.blocks.flatMap((_, i) => blockFacts(x, i).rows));
  for (const [k, v] of rows) assert.ok(`${k} ${v}`.length <= 27, `${k} ${v}`);
});

test("PROGRESS: the pointer finds the nearest block", () => {
  const m = progressModel(view(small()), NOW);
  assert.equal(blockAt(m, 700), 1);
  assert.equal(blockAt(m, 1215), 2, "the gap between two phases belongs to the nearer one");
  assert.equal(blockAt(null, 5), null);
});

test("PROGRESS: phases are told apart from the tries inside them, and come back as new", () => {
  const again = small({ tries: [...small().tries, { phase: 1, kind: "fix", from: 1800, to: 1900, failed: 0, passed: true }, { phase: 2, kind: "build", from: 1910, to: 2000, failed: 2, passed: false }], open: null });
  const m = progressModel(view(again), NOW);
  assert.deepEqual(m.blocks.map((b) => [b.phase, b.try]), [[1, 1], [1, 2], [1, 3], [2, 1], [1, 1], [2, 1]]);
  assert.equal(m.hereFrom, 1910, "a phase it went back to starts where it came back in");
});

test("PROGRESS: a phase's name is escaped", () => {
  assert.match(html(small({ phases: [{ n: 2, name: "<img src=x>" }] })), /&lt;img src=x&gt;/);
});

test("PROGRESS gets the selected run's own timeline, never another's", () => {
  const card = { run_dir: "1/m", sequence_index: 0, status: "live" };
  const b = { runs: { list: [card] }, by_cell: { "1/m::0": { timeline: REAL, sources: [] } } };
  assert.equal(cellView(b).timeline, REAL);
  assert.equal(cellView({ ...b, by_cell: {} }).timeline, null);
});

test("cellView exposes the active card's liveness for PROGRESS to say Starting", () => {
  assert.equal(cellView({ runs: { list: [{ status: "live" }] } }).active_live, true);
  assert.equal(cellView({ runs: { list: [{ status: "scored" }] } }).active_live, false);
  assert.equal(cellView({ runs: { list: [] } }).active_live, false);
});

test("FIT: the row under PROGRESS takes what the window has left, within reason", () => {
  assert.equal(rowHeight(1050, 436), 600);
  assert.equal(rowHeight(760, 436), 320, "a low window scrolls rather than squeeze the terminal");
  assert.equal(rowHeight(1600, 436), 780);
});
