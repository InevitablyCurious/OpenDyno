// THE AGENT PANEL — a harness with no screen says so in one plain line, and a
// harness with a screen keeps the mirror exactly as before.
import { test } from "node:test";
import assert from "node:assert/strict";

import { renderTuiBody } from "./panels/tui.js";
import { renderLiveView } from "./panels/liveview.js";

const CELL = "r/p/m/run-1::0";
const FRAME = [[{ t: "hello from the pty", fg: 2 }]];
const card = { run_dir: "r/p/m/run-1", sequence_index: 0, status: "live", model: "m" };

// A Pi cell: the live stream and /api/tui both say there is no screen, and the
// results row names the harness (`name@version`).
const piBoard = (over = {}) => ({
  runs: { list: [card] },
  live: { helper_view: "none", screen: false },
  tui: {
    screen: false,
    helper_view: "none",
    reason: "this harness has no screen to mirror — its live events, helpers and results come through the board",
    frame: null,
    cell: CELL,
  },
  results: [{ run: CELL, harness: "pi@1.12.0" }],
  ...over,
});

test("a harness with no screen shows one plain line, never an empty mirror", () => {
  const html = renderTuiBody(piBoard());
  assert.match(html, /<p class="note">Pi has no screen to show<\/p>/);
  assert.ok(!html.includes("status unobserved"), "no status word for a screen that does not exist");
  assert.ok(!html.includes("BENCHMARK STARTUP"), "no start-up feed either");
  assert.ok(!html.includes("tui-term"), "no terminal host to xterm into");
});

test("the AGENT panel is what carries that line", () => {
  const html = renderLiveView(piBoard());
  assert.match(html, /<span class="ttl">AGENT<\/span>/);
  assert.match(html, /<p class="note">Pi has no screen to show<\/p>/);
});

test("without a results row the line still names no wrong harness", () => {
  const html = renderTuiBody(piBoard({ results: [] }));
  assert.match(html, /<p class="note">This harness has no screen to show<\/p>/);
});

// A Hermes cell: text/rows only (helper_view "text"), never a screen to mirror.
const textBoard = (over = {}) => ({
  runs: { list: [card] },
  live: { helper_view: "text", screen: false },
  tui: {
    screen: false,
    helper_view: "text",
    reason: "this harness has no screen to mirror — its live events, helpers and results come through the board",
    frame: null,
    cell: CELL,
  },
  results: [{ run: CELL, harness: "hermes@1.0.0" }],
  ...over,
});

test("a text-only harness (Hermes) shows one plain line, never a screen mirror", () => {
  const html = renderTuiBody(textBoard());
  assert.match(html, /<p class="note">Hermes has no screen to show<\/p>/);
  assert.ok(!html.includes("tui-term"), "no terminal host to xterm into");
});

test("a raw helper_view 'text' is no-screen even without the derived screen flag", () => {
  const html = renderTuiBody({
    runs: { list: [card] },
    live: { helper_view: "text" },
    tui: { helper_view: "text", status: "live", frame: FRAME },
    results: [{ run: CELL, harness: "hermes@1.0.0" }],
  });
  assert.match(html, /<p class="note">Hermes has no screen to show<\/p>/);
  assert.ok(!html.includes("tui-term"));
});

test("a harness with a screen keeps the mirror and its status word", () => {
  const board = {
    runs: { list: [card] },
    live: { helper_view: "screen", screen: true },
    tui: { status: "live", frame: FRAME, helper_view: "screen", screen: true },
    results: [{ run: CELL, harness: "opencode@2.7.0" }],
  };
  const html = renderTuiBody(board);
  assert.match(html, /class="tui-term"/);
  assert.match(html, /live/);
  assert.ok(!html.includes("has no screen to show"));
});

test("a tui payload with no screen signals at all takes the old start-up path", () => {
  // Existing boards/tests pass {status, frame} without screen/helper_view: the
  // gate is only on the explicit no-screen signals.
  const html = renderTuiBody({ runs: { list: [card] }, tui: { status: null, frame: null } });
  assert.match(html, /BENCHMARK STARTUP/);
});
