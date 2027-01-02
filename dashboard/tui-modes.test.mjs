// TUI MODES — the crew list beside the window in every mode, the data feed
// scoped to the picked helper, and the event-feed blocking signal.
//
// The crew list renders in all three /api/tui modes (text, none, screen). The
// data feed follows the cell the strip points at and the helper picked in its
// crew list. Neither may raise a false blocking warning while the event feed is
// connected.

import { test } from "node:test";
import assert from "node:assert/strict";

import { renderTuiBody } from "./panels/tui.js";
import { pickHelper } from "./panels/helpers.js";
import { cellView } from "./board.js";
import { histKey, syncFeedToCell } from "./panels/live/history.js";
import { startupFeed } from "./panels/startup.js";
import { activeCell, setSelectedCell } from "./panels/cells.js";

const T0 = 1700000000000;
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
const card = { run_dir: "1/m", sequence_index: 0, status: "live", model: "m" };
const crewBoard = (tui) => ({
  runs: { list: [card] },
  by_cell: { [CELL]: { run: { state: "running" }, timeline: timeline([helper("h", 1850, null, { name: "gather" })]), sources: [{ id: "timeline" }] } },
  tui,
});

test("the crew list renders beside the window in text and none modes", () => {
  setSelectedCell(null);
  const modes = {
    text: { mode: "text", running: false, text: { rows: [], available: true, running: false, lead: false } },
    none: { mode: "none", running: false, screen: false, text: null, reason: "could not resolve" },
    screen: { mode: "screen", status: "live", frame: [[{ t: "x", fg: 2 }]] },
  };
  for (const [mode, tui] of Object.entries(modes)) {
    const b = crewBoard(tui);
    assert.equal(activeCell(b).run_dir, "1/m");
    const html = renderTuiBody(cellView(b));
    assert.ok(html.includes('class="crew"'), `${mode}: the crew list is drawn`);
    assert.ok(html.includes("data-helper"), `${mode}: the helpers are listed`);
  }
});

test("clicking a helper scopes the data feed to it", async () => {
  setSelectedCell(null);
  pickHelper(CELL, "");
  const t = timeline([helper("ses_h", 0, 10, { name: "gather" })], { open: null, tries: [] });
  const b = {
    control: {},
    runs: { list: [card] },
    by_cell: { [CELL]: { run: { state: "running" }, timeline: t, sources: [{ id: "timeline" }] } },
  };
  const seen = [];
  const real = globalThis.fetch;
  globalThis.fetch = async (url) => {
    seen.push(String(url));
    return { ok: true, json: async () => (String(url).includes("/api/events") ? { connected: true, total: 0, events: [] } : { rows: [], errors: [] }) };
  };
  try {
    pickHelper(CELL, "ses_h");
    syncFeedToCell(cellView(b));
    await new Promise((r) => setTimeout(r, 0));
    const eventsUrls = seen.filter((u) => u.includes("/api/events?"));
    assert.equal(eventsUrls.length, 1, "one events read was made");
    assert.match(eventsUrls[0], /&helper=ses_h/);
    assert.ok(histKey({ run_dir: CELL.split("::")[0], sequence_index: 0, helper: "ses_h" }).endsWith("::ses_h"));
  } finally {
    globalThis.fetch = real;
    pickHelper(CELL, "");
  }
});

/** A board payload with everything healthy, mirroring startup-feed.test.mjs. */
function healthyBoard(over = {}) {
  return {
    control: {
      base_url: "http://127.0.0.1:7718",
      base_url_is_loopback: true,
      run: { state: "idle", can_start: true },
      capabilities: {},
    },
    run: {},
    events: { connected: true, total: 5 },
    tui: { running: false, status: null, frame: null },
    hold: null,
    ...over,
  };
}

test("no false blocking warning when the event feed is connected", () => {
  const b = healthyBoard({
    events: { connected: true, total: 5 },
    control: { ...healthyBoard().control, run: { state: "running", can_start: false } },
    runs: { list: [card] },
  });
  const feed = startupFeed(b);
  assert.equal(feed.blocking.length, 0);
  assert.doesNotMatch(feed.verdict, /blocking a benchmark start/);
});

test("a real event-feed disconnect is bad while a cell runs", () => {
  const b = healthyBoard({
    events: { connected: false, reason: "fetch failed", total: 0 },
    control: { ...healthyBoard().control, run: { state: "running", can_start: false } },
  });
  assert.ok(startupFeed(b).blocking.some((p) => p.id === "event-feed" && p.state === "bad"));
});

test("a screen whose mirror is still attaching shows an in-progress word, never 'status unobserved'", () => {
  setSelectedCell(null);
  for (const status of [null, undefined, "unrecognized"]) {
    const b = crewBoard({ mode: "screen", status, frame: null });
    const html = renderTuiBody(cellView(b));
    assert.ok(!html.includes("status unobserved"), `no 'status unobserved' when status=${String(status)}`);
    assert.ok(html.includes("attaching"), `in-progress word when status=${String(status)}`);
  }
});
