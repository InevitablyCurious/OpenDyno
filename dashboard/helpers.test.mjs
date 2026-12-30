// HELPERS: the thin bars under a run's bar, the list beside its terminal, and which
// agent's screen and messages the page asks for.

import { test } from "node:test";
import assert from "node:assert/strict";

import { cellView, followActiveCell, setTuiCell, streamUrl, tuiHelper } from "./board.js";
import { blockFacts, progressModel, renderProgress } from "./panels/progress.js";
import { listed, pickHelper, pickedHelper, renderCrew } from "./panels/helpers.js";
import { renderTuiBody } from "./panels/tui.js";

const T0 = 1700000000000;
const NOW = T0 + 2400 * 1000;
const CELL = "1/m::0";
const helper = (id, from, to, over = {}) => ({
  id, by: null, name: `Part ${id}`, kind: "general", spans: [{ from, to }],
  state: to === null ? "working" : "finished", now: 10, most: 20, why: null, ...over,
});
const timeline = (helpers, over = {}) => ({
  started: T0, ended: null, end: null, waited_ms: 0, outcome: null, reason: null, total: 14, line: 70, window: 1000,
  phases: [{ n: 1, name: "The engine" }, { n: 2, name: "The buttons" }],
  tries: [
    { phase: 1, kind: "build", from: 0, to: 600, failed: 0, passed: true },
    { phase: 2, kind: "build", from: 600, to: 1800, failed: 3, passed: false },
  ],
  open: { phase: 2, kind: "fix", from: 1800 },
  waits: [], waiting_since: null, context: [[0, 5], [1800, 45], [2300, 48]], cuts: [],
  lead_waiting: null, helpers, ...over,
});
const board = (t, state = "running") => ({
  runs: { list: [{ run_dir: "1/m", sequence_index: 0, status: state === "running" ? "live" : "complete", model: "m" }] },
  by_cell: { [CELL]: { run: { state }, timeline: t, sources: [{ id: "timeline" }] } },
});
const view = (t, state) => cellView(board(t, state));
const count = (h, cls) => h.split(`class="${cls}`).length - 1;
const words = (h) => [...h.matchAll(/>([^<>]+)</g)].map((m) => m[1].trim()).filter(Boolean);

test("a run without helpers looks as it did: no bars, no list, no word", () => {
  for (const none of [undefined, []]) {
    const v = view(timeline(none));
    const h = renderProgress(v, NOW);
    assert.equal(h.includes("prog-help"), false);
    assert.equal(h.includes("--help"), false);
    assert.equal(/\bhelper/.test(h), false);
    assert.equal(renderCrew(v, CELL, NOW), "");
  }
});

test("every stretch a helper worked is a bar; two at once never share a line, one after another does", () => {
  const twice = helper("d", 700, 800, { spans: [{ from: 700, to: 800 }, { from: 1500, to: 1600 }] });
  const m = progressModel(view(timeline([helper("a", 100, 400), helper("b", 150, 300), helper("c", 450, 500), twice])), NOW);
  assert.deepEqual(m.helpers.map((x) => [x.h.id, x.line]), [["a", 0], ["b", 1], ["c", 0], ["d", 0], ["d", 0]]);
  for (const [i, x] of m.helpers.entries()) for (const y of m.helpers.slice(i + 1)) {
    if (x.line === y.line) assert.ok(x.to <= y.from || y.to <= x.from, "two bars on one line overlap");
  }
  assert.equal(count(renderProgress(view(timeline([helper("a", 100, 400), twice])), NOW), "prog-help-bar"), 3);
});

test("a bar has the colour of the try it began in, and one still at work reaches now, dashed", () => {
  const m = progressModel(view(timeline([helper("a", 700, 900), helper("b", 1900, null)])), NOW);
  assert.deepEqual(m.helpers.map((x) => [x.build, x.open]), [[true, false], [false, true]]);
  assert.equal(m.helpers[1].to, m.end);
  assert.equal(count(renderProgress(view(timeline([helper("b", 1900, null)])), NOW), "prog-help-bar is-fix is-open"), 1);
});

test("the headline counts who works now; when the run is over, who there was", () => {
  const some = [helper("a", 700, 900), helper("b", 1900, null), helper("c", 1950, null)];
  assert.ok(words(renderProgress(view(timeline(some)), NOW)).includes("2 helpers"));
  assert.ok(words(renderProgress(view(timeline(some.slice(0, 2))), NOW)).includes("1 helper"));
  assert.equal(words(renderProgress(view(timeline(some.slice(0, 1))), NOW)).some((w) => /helper/.test(w)), false, "none at work: nothing to say");
  const over = timeline(some.map((h) => ({ ...h, state: "finished", spans: [{ from: h.spans[0].from, to: 2000 }] })), { ended: T0 + 2e6, end: 2000, outcome: "stopped", open: null });
  assert.ok(words(renderProgress(view(over, "complete"), NOW)).includes("3 helpers"));
});

test("many at once stay inside a fixed height: the lines get thinner instead", () => {
  const many = Array.from({ length: 24 }, (_, i) => helper(`h${i}`, 1900 + i, null));
  const height = (hs) => Number(/class="prog-help" style="height:(\d+)px"/.exec(renderProgress(view(timeline(hs)), NOW))[1]);
  assert.equal(height(many.slice(0, 1)), height(many.slice(0, 3)), "a second and a third helper move nothing");
  assert.ok(height(many) <= 64);
  // A dashed frame round a bar two pixels high is only stripes: below a few it goes.
  const thin = (n) => count(renderProgress(view(timeline(many.slice(0, n))), NOW), "prog-help-bar is-fix is-open is-thin");
  assert.deepEqual([thin(3), thin(12), thin(24)], [0, 0, 24]);
});

test("pointing at a try names its helpers, and counts the ones it has no room for", () => {
  const m = progressModel(view(timeline(Array.from({ length: 6 }, (_, i) => helper(`${i}`, 700, 760 + 60 * i)))), NOW);
  const rows = Object.fromEntries(blockFacts(m, 1).rows);
  assert.equal(rows["Part 5"], undefined);
  assert.equal(rows["Part 1"], "2 min");
  assert.equal(rows["more helpers"], "2");
  assert.equal(blockFacts(m, 0).rows.some(([k]) => /Part|helper/.test(k)), false, "another try's helpers are not its own");
});

test("the list: the lead first, then who works, then who ended in this try; earlier ones are not there", () => {
  const t = timeline([helper("old", 100, 300), helper("done", 1850, 1900), helper("b", 1900, null), helper("late", 1850, 2100)]);
  assert.deepEqual(listed(t).map((h) => h.id), ["b", "late", "done"]);
  const h = renderCrew(view(t), CELL, NOW);
  assert.deepEqual([...h.matchAll(/data-helper="([^"]*)"/g)].map((x) => x[1]), ["", "b", "late", "done"]);
  assert.deepEqual(words(h).slice(0, 3), ["Lead", "48%", "10 min"]);
  assert.ok(words(renderCrew(view({ ...t, lead_waiting: true }), CELL, NOW)).includes("waiting for its helpers"));
});

test("how one ended is said in plain words, and why it failed is in its tooltip", () => {
  const over = (state, why = null) => helper(state, 1850, 2030, { name: "Its part", state, why });
  const h = renderCrew(view(timeline([over("error", "Its model gave no <answer>"), over("aborted"), over("unknown"), over("finished")])), CELL, NOW);
  assert.deepEqual(words(h).filter((w) => /3 min/.test(w)), ["failed, 3 min", "stopped, 3 min", "ended, 3 min", "3 min"]);
  assert.ok(h.includes('title="Its model gave no &lt;answer&gt;\nmost context 20%"'));
  assert.equal(/\b(error|aborted|unknown)</.test(h), false, "the contract's own words stay off the page");
});

test("pointing at one says its model and what it used, each only when known", () => {
  const tokens = { input: 9472, output: 415, reasoning: 159, cache_read: 23849, cache_write: 0, turns: 5 };
  const h = renderCrew(view(timeline([helper("x", 1900, null, { model: "openrouter/anthropic/claude-haiku", tokens })])), CELL, NOW);
  assert.ok(h.includes('title="anthropic/claude-haiku\n34K tokens\nmost context 20%"'), h);
  const none = renderCrew(view(timeline([helper("x", 1900, null, { model: null, tokens: { input: 0, output: 0, turns: 0 } })])), CELL, NOW);
  assert.ok(none.includes('title="most context 20%"'));
});

test("what nobody reported is left out, never shown as zero", () => {
  const h = renderCrew(view(timeline([helper("x", 1900, null, { name: null, now: null, most: null })])), CELL, NOW);
  assert.ok(words(h).includes("general"), "without a name, its kind");
  assert.equal(/0%<|null|undefined|NaN/.test(h.replace(/--p:0%/g, "")), false);
  assert.ok(words(renderCrew(view(timeline([helper("x", 1900, null, { name: null, kind: null })])), CELL, NOW)).includes("Helper 1"));
});

test("the pick belongs to its run, and goes back to the lead when that helper is gone", () => {
  const t = timeline([helper("b", 1900, null)]);
  pickHelper(CELL, "b");
  assert.equal(pickedHelper(CELL, t), "b");
  assert.equal(pickedHelper("2/m::0", t), null, "another run's pick");
  assert.equal(pickedHelper(CELL, timeline([helper("b", 100, 300)])), null, "it ended two tries ago");
  assert.match(renderCrew(view(t), CELL, NOW), /class="crew-row on" data-helper="b" aria-pressed="true"/);
  pickHelper(CELL, "");
  assert.equal(pickedHelper(CELL, t), null);
});

test("the page asks for the picked agent's screen, and for the lead's by saying nothing", () => {
  assert.equal(streamUrl(5, true, CELL), "/api/stream?since=5&tui=1&cell=1%2Fm%3A%3A0");
  assert.equal(streamUrl(5, true, CELL, "ses_1"), "/api/stream?since=5&tui=1&cell=1%2Fm%3A%3A0&helper=ses_1");
  const b = board(timeline([helper("b", 1900, null)]));
  try {
    pickHelper(CELL, "b");
    followActiveCell(b, () => {});
    assert.equal(tuiHelper(), "b");
    // Its screen isn't there yet: said in a line, not with the start-up of a run.
    const h = renderTuiBody({ ...cellView(b), tui: { status: "starting", frame: null } });
    assert.ok(h.includes("Opening its screen"));
    assert.equal(h.includes("BLOCKING"), false);
    pickHelper(CELL, "");
    followActiveCell(b, () => {});
    assert.equal(tuiHelper(), null);
  } finally {
    pickHelper(CELL, "");
    setTuiCell(null);
  }
});
