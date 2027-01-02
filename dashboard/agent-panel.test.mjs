// THE AGENT PANEL — /api/tui's `mode` decides what the window shows: a text-mode
// agent's recorded steps, a neutral note for none, and the mirror for screen.
// The crew list rides beside the window in every mode.
import { test } from "node:test";
import assert from "node:assert/strict";

import { renderTuiBody } from "./panels/tui.js";
import { renderLiveView } from "./panels/liveview.js";
import { pickHelper } from "./panels/helpers.js";
import { cellView } from "./board.js";

const CELL = "r/p/m/run-1::0";
const FRAME = [[{ t: "hello from the pty", fg: 2 }]];
const card = { run_dir: "r/p/m/run-1", sequence_index: 0, status: "live", model: "m" };

// A text-mode cell: its steps come as rows, never as a screen.
const textBoard = (over = {}) => ({
  runs: { list: [card] },
  live: { helper_view: "none", screen: false },
  tui: {
    mode: "text",
    running: false,
    screen: false,
    harness: "pi",
    helper_view: "none",
    cell: CELL,
    helper: null,
    session_id: null,
    frame: null,
    text: {
      rows: [
        { role: "user", text: "the task" },
        { role: "assistant", text: "Done." },
      ],
      available: true,
      running: false,
      lead: false,
    },
  },
  results: [{ run: CELL, harness: "pi@1.12.0" }],
  ...over,
});

// A none-mode cell: there is nothing to resolve or show.
const noneBoard = (over = {}) => ({
  runs: { list: [card] },
  live: { helper_view: null, screen: false },
  tui: {
    mode: "none",
    running: false,
    screen: false,
    harness: null,
    helper_view: null,
    cell: CELL,
    helper: null,
    session_id: null,
    frame: null,
    text: null,
    reason: "could not resolve",
  },
  ...over,
});

// A screen-mode cell: the mirror as before.
const screenBoard = (over = {}) => ({
  runs: { list: [card] },
  live: { helper_view: "screen", screen: true },
  tui: {
    mode: "screen",
    status: "live",
    frame: FRAME,
    screen: true,
    helper_view: "screen",
    harness: "opencode",
    cell: CELL,
  },
  results: [{ run: CELL, harness: "opencode@2.7.0" }],
  ...over,
});

// A timeline carrying one working helper, shaped like tui-modes.test.mjs's.
const T0 = 1700000000000;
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

// A text-mode cell with no steps yet and a working helper in its timeline.
const factsBoard = () => {
  const base = textBoard();
  return {
    ...base,
    by_cell: {
      [CELL]: {
        run: { state: "running" },
        timeline: timeline([
          helper("ses_h", 1850, null, {
            name: "gather",
            model: "anthropic/claude-haiku",
            tokens: { input: 12000, output: 8000, reasoning: 0, cache_read: 0, cache_write: 0 },
          }),
        ]),
        sources: [{ id: "timeline" }],
      },
    },
    tui: { ...base.tui, text: { ...base.tui.text, rows: [] } },
  };
};

test("a text-mode agent shows its recorded steps, never a harness-name note", () => {
  const html = renderTuiBody(textBoard());
  assert.ok(html.includes("the task"));
  assert.ok(html.includes("Done."));
  assert.ok(!html.includes("has no screen to show"));
  assert.ok(!html.includes("status unobserved"));
  assert.ok(!html.includes("BENCHMARK STARTUP"), "no start-up feed either");
  assert.ok(!html.includes('class="tui-term"'), "no terminal host to xterm into");
});

test("a text-mode agent with no steps yet says so", () => {
  const base = textBoard();
  const board = { ...base, tui: { ...base.tui, text: { ...base.tui.text, rows: [] } } };
  const html = renderTuiBody(board);
  assert.ok(html.includes("no steps recorded yet"));
  assert.ok(html.includes("ended"));
});

test("a live text-mode agent says live", () => {
  const base = textBoard();
  const board = { ...base, tui: { ...base.tui, running: true, text: { ...base.tui.text, running: true } } };
  const html = renderTuiBody(board);
  assert.ok(html.includes('class="bright">live</span>'));
  assert.ok(!html.includes("ended"));
});

test("none mode shows a neutral note, never a harness name", () => {
  const html = renderTuiBody(noneBoard());
  assert.ok(html.includes("No screen is available for this agent."));
  for (const bad of ["Pi", "Hermes", "has no screen to show", "status unobserved"]) {
    assert.ok(!html.includes(bad), `must not say ${bad}`);
  }
});

test("the AGENT panel carries the text window", () => {
  const html = renderLiveView(textBoard());
  assert.ok(html.includes('<span class="ttl">AGENT</span>'));
  assert.ok(html.includes("the task"));
});

test("a screen agent keeps the mirror and its status word", () => {
  const html = renderTuiBody(screenBoard());
  assert.match(html, /class="tui-term"/);
  assert.match(html, /live/);
  assert.ok(!html.includes("has no screen to show"));
});

test("a tui payload with no mode takes the legacy screen path", () => {
  // Payloads that predate the contract carry no mode: absent mode is a screen.
  const html = renderTuiBody({ runs: { list: [card] }, tui: { status: null, frame: null } });
  assert.match(html, /BENCHMARK STARTUP/);
});

test("an empty text window shows a working helper's recorded facts, never a harness-name note", () => {
  const board = factsBoard();
  try {
    pickHelper(CELL, "ses_h");
    const html = renderTuiBody(cellView(board));
    assert.ok(
      html.includes('<p class="note muted">working · claude-haiku · 20K tokens</p>'),
      "the helper's facts line (state · model · tokens)",
    );
    assert.ok(html.includes("working"), "the helper's state");
    assert.ok(html.includes("claude-haiku"), "the helper's model");
    assert.ok(html.includes("20K"), "what the helper used");
    assert.ok(html.includes("no steps recorded yet"));
    assert.ok(!html.includes("has no screen to show"));
    assert.ok(!html.includes("status unobserved"));
    for (const bad of ["Pi", "Hermes"]) {
      assert.ok(!html.includes(bad), `must not name ${bad}`);
    }
  } finally {
    pickHelper(CELL, "");
  }
});

test("an empty text window for the lead shows no helper-facts line", () => {
  const board = factsBoard();
  try {
    pickHelper(CELL, "");
    const html = renderTuiBody(cellView(board));
    assert.ok(html.includes("no steps recorded yet"));
    assert.ok(!html.includes("working"), "no facts line for the Lead");
  } finally {
    pickHelper(CELL, "");
  }
});

test("text mode renders the same window for any harness", () => {
  const mk = (harness, row) => {
    const base = textBoard();
    return { ...base, results: [{ run: CELL, harness: row }], tui: { ...base.tui, harness } };
  };
  const pi = renderTuiBody(mk("pi", "pi@1.12.0"));
  const hermes = renderTuiBody(mk("hermes", "hermes@1.0.0"));
  assert.equal(pi, hermes);
  for (const html of [pi, hermes]) {
    assert.ok(!html.includes("Pi"));
    assert.ok(!html.includes("Hermes"));
  }
});
