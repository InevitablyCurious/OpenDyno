// ENDED BEFORE THE LAST STEP, AND STILL A RESULT — a run whose session ran out of
// context (harness/context_budget.py), or that reached its owner's spend limit
// (harness/adapters/challenge/spend.py). Neither is a fault of the instrument.
import { test } from "node:test";
import assert from "node:assert/strict";
import { appendFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { readResults } from "../results.mjs";
import { writeRun } from "./_shared.mjs";

test("OUT OF ROOM: a graded run that ran out of context counts, and says how it ended", async () => {
  const root = mkdtempSync(join(tmpdir(), "ctx-"));
  try {
    writeRun(root, "cumulative-m", { model: "orcarouter/anthropic/claude-opus-5", status: {
      type: "attempt", sequence_index: 0, attempt: 1, verdict: "FAIL", terminal_reason: "context_exhausted",
      gate_totals: { pass: 99, fail: 18, error: 0, not_run: 0, total: 117 }, progress: { turns: 200, total_tokens: 900, wall_seconds: 120, problems_before: 18 },
    } });
    const [row] = await readResults(root);
    assert.equal(row.why_not, null);
    assert.equal(row.terminal_reason, "context_exhausted");
    assert.equal(row.ending, "out of context");
    assert.equal(row.passed, false);
    assert.equal(row.gates.total, 117);
    assert.equal(row.problems, 18);
    assert.deepEqual([row.provider, row.model], ["orcarouter", "anthropic/claude-opus-5"]);
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test("SPEND LIMIT: reached before anything was graded, it is a result with no step passed", async () => {
  const root = mkdtempSync(join(tmpdir(), "spend-"));
  try {
    const run = writeRun(root, "cumulative-m", { model: "openrouter/a/m" });
    appendFileSync(join(run, "variantA", "cell-0000", "live.jsonl"), JSON.stringify({ kind: "cell.end", ts: 9, verdict: "FAIL", terminal_reason: "spend_limit" }) + "\n");
    const [row] = await readResults(root);
    assert.deepEqual([row.why_not, row.ending, row.passed, row.step], [null, "spend limit reached", false, null]);
  } finally { rmSync(root, { recursive: true, force: true }); }
});
