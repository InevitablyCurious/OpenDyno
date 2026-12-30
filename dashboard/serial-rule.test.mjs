// ─────────────────────────────────────────────────────────────────────────────
// THE SERIAL RULE IS RENDERED — so it must be asserted.
//
// One run per model at a time: a cell in flight blocks its own model's launches
// and no other's (control/models-ledger.mjs), and the board says so in two
// places. Both used to say that everything was blocked, which was not so once
// several models could go side by side. The baselines card carries the chip
// (panels/ledger.js serialChip(), drawn by head()); the provenance strip states
// the contract line (panels/chrome.js renderProvenance()). Both strings were
// rendered with zero tests asserting them — a rewording, a lost em-dash, or a
// chip that stopped rendering at all would pass the suite silently.
// ─────────────────────────────────────────────────────────────────────────────

import { test } from "node:test";
import assert from "node:assert/strict";

import { renderLedger } from "./panels/ledger.js";
import { renderProvenance } from "./panels/chrome.js";

// Copied byte-for-byte from panels/ledger.js and panels/chrome.js.
const IDLE = "IDLE \u2014 NO CELL IN FLIGHT";
const RUNNING = "RUNNING \u2014 OTHER MODELS CAN START";
const PROVENANCE_SERIAL = "one run per model at a time \u2014 different models go side by side";

const board = (over = {}) => ({
  control: { roster: null },
  models_ledger: {
    baseline_rows: [],
    counts: { complete: 0, running: 0, void: 0 },
    startable: [],
    run_in_flight: false,
    ...over,
  },
});

test("the ledger chip reads IDLE when no cell is in flight", () => {
  const html = renderLedger(board());
  assert.ok(html.includes(IDLE), `expected the idle chip, got:\n${html}`);
  assert.ok(!html.includes(RUNNING), "the running chip must not render while idle");
});

test("the ledger chip says other models can start while a cell is in flight", () => {
  const html = renderLedger(board({ run_in_flight: true }));
  assert.ok(html.includes(RUNNING), `expected the in-flight chip, got:\n${html}`);
  assert.ok(!html.includes(IDLE), "the idle chip must not render while a cell is in flight");
});

test("the provenance strip states the rule: one run per model, models side by side", () => {
  const html = renderProvenance({});
  assert.ok(html.includes(PROVENANCE_SERIAL), `expected the rule, got:\n${html}`);
});
