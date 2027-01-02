// ONE CLOCK — the TUI text view and the DATA FEED rows show the same LOCAL
// wall-clock time (never UTC), from one shared formatter.
import { test } from "node:test";
import assert from "node:assert/strict";

import { fmtClock } from "./panels/clock.js";
import { evRow, bRow } from "./panels/live.js";
import { renderTuiBody } from "./panels/tui.js";

const TS = 1735689600000; // 2025-01-01T00:00:00Z
const CELL = "r/p/m/run-1::0";
const card = { run_dir: "r/p/m/run-1", sequence_index: 0, status: "live", model: "m" };

// A text-mode cell carrying one recorded step with a timestamp.
const textBoard = () => ({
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
      rows: [{ role: "assistant", text: "Done.", timestamp: TS }],
      available: true,
      running: false,
      lead: false,
    },
  },
  results: [{ run: CELL, harness: "pi@1.12.0" }],
});

/** The text of a span with class `cls` in `html` (first match). */
function spanText(html, cls) {
  const m = new RegExp(`<span class="${cls}">([^<]*)</span>`).exec(html);
  return m ? m[1] : null;
}

test("fmtClock is the data-feed formatter (local time, never UTC)", () => {
  assert.equal(fmtClock(TS), new Date(TS).toLocaleTimeString("en-GB", { hour12: false }));
  const iso = "2026-12-30T00:00:00.000Z";
  assert.equal(fmtClock(iso), new Date(iso).toLocaleTimeString("en-GB", { hour12: false }));
  assert.equal(fmtClock("not-a-date"), "");
  assert.equal(fmtClock(null), "");
});

test("the text view reuses fmtClock for step times", () => {
  const html = renderTuiBody(textBoard());
  assert.ok(html.includes(fmtClock(TS)), "text view shows the local clock time");
  assert.ok(
    !html.includes(new Date(TS).toISOString().slice(11, 19)),
    "text view must not show the UTC clock time",
  );
});

test("the data feed reuses fmtClock for its row times", () => {
  const html = evRow({ at: TS, seq: 1, kind: "tool", name: "x", detail: "d" }, false, false);
  assert.ok(html.includes(fmtClock(TS)), "event row shows the local clock time");
  const bk = bRow({ ts: TS, source: "server", kind: "x", detail: "d" });
  assert.ok(bk.includes(fmtClock(TS)), "backend row shows the local clock time");
});

test("text view and data feed show the same local time for the same timestamp", () => {
  const textTime = spanText(renderTuiBody(textBoard()), "tui-text-time");
  const feedTime = spanText(evRow({ at: TS, seq: 1, kind: "tool", name: "x", detail: "d" }, false, false), "evt");
  assert.equal(textTime, fmtClock(TS));
  assert.equal(feedTime, fmtClock(TS));
  assert.equal(textTime, feedTime);
});
