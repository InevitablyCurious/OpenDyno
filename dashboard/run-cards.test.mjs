// ─────────────────────────────────────────────────────────────────────────────
// RUN CARDS — the strip is a small live view of every run (panels/cells.js)
//
//     cd dashboard && node --test run-cards.test.mjs
//
// WHAT THIS PINS
//
//   1. THE STRIP ALWAYS RENDERS. One run is the board's ordinary state and zero
//      runs is a stated absence, never a missing section.
//   2. A CARD IS PROGRESS IN SMALL: the run's name, its one line of words, the
//      checks still failing, the time it worked, its bar. Nothing else on it; the
//      figures it used to list are in its tooltip, and only those recorded.
//   3. RUNS ARE TOLD APART, live or ended, whichever models go side by side.
//   4. SELECTION IS THE CELL ADDRESS. data-cell-pick carries the cellKey
//      (`<run_dir>::<seq>`).
// ─────────────────────────────────────────────────────────────────────────────

import { test } from "node:test";
import assert from "node:assert/strict";

import { renderCells, setSelectedCell, activeCell } from "./panels/cells.js";

const RD = "1790237137/local/local-llm-proxy/omlx";
const T0 = 1700000000000;
const NOW = T0 + 2400 * 1000;

/** A card in the board.runs.list contract shape (runs.mjs). */
function card(over = {}) {
  return {
    run_dir: RD, sequence_index: 0, archived: false, model: "local-llm-proxy/m-bench", variant: "a",
    status: "live",
    problems_before: 28, problems_after: 26,
    context_peak: 129000, context_window: 262144,
    turns: 312, loop_errors: 2, stalled_limit_errors: 1,
    ...over,
  };
}
/** Phase 1 passed on its second try, phase 2 being fixed. */
const timeline = (over = {}) => ({
  started: T0, ended: null, end: null, waited_ms: 0, outcome: null, total: 14, line: 70, window: 1000,
  phases: [{ n: 1, name: "Engine" }, { n: 2, name: "The buttons" }],
  tries: [
    { phase: 1, kind: "build", from: 0, to: 600, failed: 11, passed: false },
    { phase: 1, kind: "fix", from: 600, to: 1200, failed: 0, passed: true },
    { phase: 2, kind: "build", from: 1230, to: 1800, failed: 3, passed: false },
  ],
  open: { phase: 2, kind: "fix", from: 1800 },
  waits: [], waiting_since: null, context: [[0, 5], [1800, 45]], cuts: [],
  ...over,
});
/** A board whose cards each have the given timeline (none: no view of that run yet). */
const boardWith = (list, timelines = []) => ({
  runs: { list },
  by_cell: Object.fromEntries(list.map((c, i) => [`${c.run_dir}::${c.sequence_index}`, timelines[i] ? { timeline: timelines[i], run: { state: c.status === "live" ? "running" : "complete" } } : {}])),
});
const cards = (html) => html.split("<button").slice(1).map((h) => h.slice(0, h.indexOf("</button>")));
/** What a reader sees on a card, in order. */
const words = (h) => [...h.matchAll(/>([^<>]+)</g)].map((m) => m[1].trim()).filter(Boolean);
const only = (c, t) => cards(renderCells(boardWith([c], [t]), NOW))[0];

test("the strip renders with one run, and states the absence of any", () => {
  setSelectedCell(null);
  assert.equal(cards(renderCells(boardWith([card()], [timeline()]), NOW)).length, 1);
  assert.match(renderCells(boardWith([]), NOW), /no runs recorded/);
  assert.match(renderCells({}, NOW), /no runs recorded/);
});

test("a card is PROGRESS in small: name, one line, what fails, how long, and the bar", () => {
  const one = only(card(), timeline());
  assert.deepEqual(words(one), ["m", "3 failing", "Fixing phase 2 of 14", "40 min"]);
  assert.match(one, /data-tone="fix"/);
  assert.equal((one.match(/cc-block is-build/g) ?? []).length, 2);
  assert.equal((one.match(/cc-block is-fix"/g) ?? []).length, 1);
  assert.equal((one.match(/cc-block is-fix is-open/g) ?? []).length, 1, "the try being worked on");
  assert.match(one, /style="left:0%/, "full length from the first second, like the big one");
  assert.match(one, /left:75%;width:calc\(25% - 1px\)/);
});

test("the one line says how every run stands, and a run that waits on the operator shouts", () => {
  const said = (c, t) => words(only(card(c), t)).slice(1);
  assert.deepEqual(said({}, timeline({ waiting_since: NOW - 1000, open: null })), ["3 failing", "Waiting on you", "phase 2 of 14", "40 min"]);
  assert.match(only(card(), timeline({ waiting_since: NOW - 1000, open: null })), /data-tone="wait"/);
  assert.deepEqual(said({}, timeline({ tries: [], open: { phase: 1, kind: "build", from: 2 } })), ["Building phase 1 of 14", "40 min"], "nothing checked yet, so nothing fails");
  assert.deepEqual(said({ status: "void" }, timeline({ ended: NOW, end: 2400, outcome: "stopped" })), ["3 failing", "Stopped in phase 2 of 14", "40 min"]);
  assert.deepEqual(said({ status: "scored" }, timeline({ ended: NOW, end: 1200, outcome: "passed", open: null, tries: timeline().tries.slice(0, 2), context: [] })), ["All 14 phases passed", "20 min"]);
  assert.deepEqual(said({}, null), ["Starting"]);
  assert.deepEqual(said({ status: "void" }, null), ["No record"]);
});

test("a run that ended is dimmed, never hidden", () => {
  assert.match(only(card({ status: "void" }), timeline()), /class="cellcard is-over/);
  assert.match(only(card({ status: "harness_error" }), timeline()), /class="cellcard is-over/);
  assert.doesNotMatch(only(card(), timeline()), /is-over/);
});

test("the figures are in the tooltip, and only those somebody recorded", () => {
  const tip = (c) => /title="([^"]*)"/.exec(only(card(c), timeline()))[1].split("\n");
  assert.deepEqual(tip(), [`${RD}::0`, "problems 28 → 26", "most context 129k of 262k", "loop errors 2", "stalls or limits 1"]);
  assert.deepEqual(tip({ problems_after: null, context_peak: null, loop_errors: 0, stalled_limit_errors: null }), [`${RD}::0`, "loop errors 0"], "never half a pair, and a stated 0 is a figure");
});

test("selection is the cellKey; the picked card is marked, and a stale pick falls back", () => {
  const b = boardWith([card({ status: "scored" }), card({ sequence_index: 1, status: "live" }), card({ sequence_index: 2, status: "void" })]);
  setSelectedCell(null);
  assert.equal(activeCell(b).sequence_index, 1, "with no pick the strip follows the first live card (the producer sorts newest-tree-first)");

  setSelectedCell(`${RD}::2`);
  assert.equal(activeCell(b).sequence_index, 2, "a void run is selectable like any other");
  const html = renderCells(b);
  assert.equal((html.match(/aria-pressed="true"/g) ?? []).length, 1, "exactly one card is pressed");
  assert.ok(html.includes(`class="cellcard is-over on" data-cell-pick="${RD}::2"`), "and it is the picked one, still marked as ended");

  setSelectedCell("gone::9");
  assert.equal(activeCell(b).sequence_index, 1, "a pick that left the strip falls back rather than blanking the board");

  const noLive = boardWith([card({ status: "scored" }), card({ sequence_index: 1, status: "void" })]);
  setSelectedCell(null);
  assert.equal(activeCell(noLive).sequence_index, 0, "with nothing live the first card leads");
});

test("runs side by side are told apart: by their model, their folder of tools, and their number", () => {
  // Three models in one tree are three run folders, each with its own cell 0:
  // the cards all read "00001·s0000".
  setSelectedCell(null);
  const models = ["local-llm-proxy/fern-30b-a-bench", "fern-30b-b-bench", "fern-30b-c-bench"];
  const three = models.map((model, i) => card({ model, run_dir: `1799000001/local/x/${i}`, status: i ? "live" : "void" }));
  assert.deepEqual(cards(renderCells(boardWith(three, three.map(() => timeline())), NOW)).map((h) => words(h)[0]), ["fern-30b-a", "fern-30b-b", "fern-30b-c"]);
  const same = [[1, null], [2, null], [3, "my-loop"]].map(([n, setup]) => card({ run_dir: `1799000001/local/m/run-${n}`, setup }));
  assert.deepEqual(cards(renderCells(boardWith(same, same.map(() => timeline())), NOW)).map((h) => words(h).slice(0, 2)), [["m", "run 1"], ["m", "run 2"], ["m", "my-loop"]]);
  assert.match(only(card({ model: null }), timeline()), /model unobserved/);
});

test("a model's name is escaped", () => {
  assert.match(only(card({ model: "<img src=x>" }), timeline()), /&lt;img src=x&gt;/);
});
