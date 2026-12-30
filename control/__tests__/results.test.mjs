// RESULTS — one row per run, read from its folder: what it cost, how it ended, and the
// code of what it ran on.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { computeFingerprint } from "../fingerprint.mjs";
import { modelParts, readResults } from "../results.mjs";
import { FIXTURE_FP, writeCellCost, writeCellFingerprint, writeRun } from "./_shared.mjs";

const inRuns = async (fn) => {
  const root = mkdtempSync(join(tmpdir(), "results-"));
  try { await fn(root); } finally { rmSync(root, { recursive: true, force: true }); }
};
const graded = { type: "attempt", sequence_index: 0, attempt: 1, verdict: "PASS", terminal_reason: "gates_passed", gate_totals: { pass: 5, fail: 0, total: 5 }, progress: { turns: 7, problems_before: 3 } };
const total = { input_tokens: 10, output_tokens: 20, reasoning_tokens: 30, cache_read_tokens: 40, cache_write_tokens: 0, turns: 9, context_peak: 77 };

test("a finished run: cost, all five kinds of tokens, turns, peak, time without pauses, fingerprint", async () => {
  await inRuns(async (root) => {
    const dir = writeRun(root, "cumulative-x", { model: "openrouter/anthropic/claude-sonnet-5.6", status: graded });
    writeCellCost(dir, 0, { record: { cost_usd: 4.82, measured_wall_seconds: 60, phases: { total }, void: { is_void: false } } });
    const [row] = await readResults(root);
    assert.deepEqual(
      { run: row.run, provider: row.provider, model: row.model, harness: row.harness, passed: row.passed, why_not: row.why_not, running: row.running, cost_usd: row.cost_usd, tokens: row.tokens, turns: row.turns, peak: row.context_peak, seconds: row.seconds },
      { run: "cumulative-x::0", provider: "openrouter", model: "anthropic/claude-sonnet-5.6", harness: FIXTURE_FP.harness, passed: true, why_not: null, running: false, cost_usd: 4.82, tokens: 100, turns: 9, peak: 77, seconds: 60 },
    );
    assert.equal(row.fingerprint, computeFingerprint(FIXTURE_FP).hash);
  });
});

test("the helpers' calls count as turns, as they do in the tokens and the cost", async () => {
  await inRuns(async (root) => {
    const dir = writeRun(root, "cumulative-x", { model: "p/m", status: graded });
    writeCellCost(dir, 0, { record: { cost_usd: 1, phases: { total: { ...total, helpers: { input_tokens: 4, turns: 5 } } }, void: { is_void: false } } });
    assert.equal((await readResults(root))[0].turns, 14);
  });
});

test("not known is empty, never 0: no price, no cost record, no fingerprint", async () => {
  await inRuns(async (root) => {
    const dir = writeRun(root, "cumulative-x", { model: "custom/m", status: graded });
    writeCellCost(dir, 0, { record: { cost_usd: null, phases: { total }, void: { is_void: false } } });
    writeCellFingerprint(dir, 0, { values: { model: "custom/m" } });
    writeRun(root, "cumulative-y", { model: "custom/n" });
    const rows = Object.fromEntries((await readResults(root)).map((r) => [r.model, r]));
    assert.equal(rows.m.cost_usd, null);
    assert.equal(rows.m.fingerprint, null, "half a record is no fingerprint");
    assert.deepEqual([rows.n.cost_usd, rows.n.tokens, rows.n.turns, rows.n.seconds], [null, null, null, null]);
  });
});

test("a run that doesn't count says why; one that is going doesn't have to", async () => {
  await inRuns(async (root) => {
    writeRun(root, "cumulative-stopped", { model: "p/stopped", status: { ...graded, verdict: "FAIL", terminal_reason: "stopped" } });
    const dir = writeRun(root, "cumulative-void", { model: "p/void", status: graded });
    writeCellCost(dir, 0, { record: { phases: {}, void: { is_void: true, reason: "observation_lost" } } });
    writeRun(root, "cumulative-going", { model: "p/going" });
    const why = async (live) => Object.fromEntries((await readResults(root, { live })).map((r) => [r.model, [r.running, r.why_not]]));
    assert.deepEqual(await why([{ run_dir: "cumulative-going", sequence_index: 0 }]), { stopped: [false, "it was stopped"], void: [false, "observation_lost"], going: [true, null] });
    assert.deepEqual((await why([])).going, [false, "it ended without a word"]);
  });
});

test("the fingerprint changes with every input, and prices are one of them", () => {
  const code = (over) => computeFingerprint({ ...FIXTURE_FP, ...over }).hash;
  const card = (price) => ({ model_card: { base_url: "http://p/v1", context: 10, price } });
  assert.notEqual(code(card({ in: 1 })), code(card({ in: 2 })));
  assert.notEqual(code({}), code(card({ in: 1 })));
  assert.notEqual(code({}), code({ grader_hash: "x" }));
  assert.equal(code({}), computeFingerprint(Object.fromEntries(Object.entries(FIXTURE_FP).reverse())).hash, "the order it was written in doesn't matter");
  assert.equal(code({}), "4cb7eb0e0fe907dcf3cd24c9d1374ed414e93763d8843eb2412de600cd4ab56e", "a no-setup run keeps the code it had before the setup inputs existed");
});

test("a setup is part of the code, and a run without one keeps the code it had", () => {
  const base = computeFingerprint(FIXTURE_FP);
  assert.equal("setup" in base.values, false);
  const mine = { name: "my-loop", digest: "d", agents: { gather: "p/m" }, cards: [] };
  const withSetup = computeFingerprint({ ...FIXTURE_FP, setup: mine });
  assert.notEqual(withSetup.hash, base.hash);
  assert.notEqual(computeFingerprint({ ...FIXTURE_FP, setup: { ...mine, agents: { gather: "p/other" } } }).hash, withSetup.hash);
});

test("a model's own name may have slashes", () => {
  assert.deepEqual(modelParts("openrouter/a/b"), { provider: "openrouter", model: "a/b" });
  assert.deepEqual(modelParts("local-llm-proxy/m"), { provider: "local-llm-proxy", model: "m" });
  assert.deepEqual(modelParts(null), { provider: null, model: null });
});
