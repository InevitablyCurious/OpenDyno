// RESULTS — one row per run, read from its folder: what it cost, how it ended, and the
// code of what it ran on.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { computeFingerprint, FINGERPRINT_INPUTS } from "../fingerprint.mjs";
import { modelParts, readResults, resultOf } from "../results.mjs";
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
    assert.equal(row.fingerprint, computeFingerprint(FIXTURE_FP));
  });
});

test("the helpers' calls count as turns, as they do in the tokens and the cost", async () => {
  await inRuns(async (root) => {
    const dir = writeRun(root, "cumulative-x", { model: "p/m", status: graded });
    writeCellCost(dir, 0, { record: { cost_usd: 1, phases: { total: { ...total, helpers: { input_tokens: 4, turns: 5 } } }, void: { is_void: false } } });
    assert.equal((await readResults(root))[0].turns, 14);
  });
});

test("a stopped run has the last step that passed, one that passed at once too", async () => {
  await inRuns(async (root) => {
    const dir = writeRun(root, "cumulative-x", { model: "p/m", status: { ...graded, verdict: "FAIL", terminal_reason: "stopped" } });
    const step = (build, mended) => ({ build: { grades: { last: { failed: build } } }, troubleshooting: mended === null ? { grades: null } : { grades: { last: { failed: mended } } } });
    const by_phase = { 1: step(0, null), 2: step(1, 0), 3: step(0, null), 4: step(2, 1), 5: { build: null, troubleshooting: null } };
    writeCellCost(dir, 0, { record: { cost_usd: 1, phases: { total, by_phase }, void: { is_void: false } } });
    assert.equal((await readResults(root))[0].step, 3);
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

test("one change anywhere is another fingerprint, a gap is an error, the order says nothing", () => {
  const code = computeFingerprint(FIXTURE_FP);
  assert.match(code, /^[0-9a-f]{64}$/);
  assert.deepEqual(FINGERPRINT_INPUTS.map((i) => i.name), Object.keys(FIXTURE_FP), "the fixture is the whole list");
  for (const { name } of FINGERPRINT_INPUTS) {
    assert.notEqual(computeFingerprint({ ...FIXTURE_FP, [name]: "another" }), code, name);
    const { [name]: _gone, ...rest } = FIXTURE_FP;
    assert.throws(() => computeFingerprint(rest), new RegExp(`missing: ${name}`));
  }
  const reversed = (o) => (o && typeof o === "object" ? Object.fromEntries(Object.entries(o).reverse().map(([k, v]) => [k, reversed(v)])) : o);
  assert.equal(computeFingerprint(reversed(FIXTURE_FP)), code);
  assert.equal(computeFingerprint({ ...FIXTURE_FP, commit: "c2" }), code, "what isn't on the list doesn't count");
});

test("the folder's name is only noted, and a record from before today's list has no code", async () => {
  await inRuns(async (root) => {
    const dir = writeRun(root, "cumulative-x", { model: "p/m", status: graded });
    writeCellFingerprint(dir, 0, { noted: { setup: "my-loop" } });
    const old = writeRun(root, "cumulative-old", { model: "p/old", status: graded });
    writeCellFingerprint(old, 0, { values: { ...FIXTURE_FP, worker_programs: undefined } });
    const rows = Object.fromEntries((await readResults(root)).map((r) => [r.model, r]));
    assert.deepEqual([rows.m.setup, rows.m.fingerprint], ["my-loop", computeFingerprint(FIXTURE_FP)]);
    assert.deepEqual([rows.old.setup, rows.old.fingerprint], [null, null]);
  });
});

test("a run on a server outside the container says which one; one on this computer says nothing", () => {
  const cellWithSetup = (setup) => ({ fingerprint: { ...FIXTURE_FP, setup } });
  assert.equal(resultOf(cellWithSetup({ digest: "d1", server: "https://mem.example.com", agents: [], cards: [] })).outside_service, "https://mem.example.com");
  assert.equal(resultOf(cellWithSetup({ digest: "d1", server: "own computer", agents: [], cards: [] })).outside_service, null);
  assert.equal(resultOf(cellWithSetup(null)).outside_service, null);
  assert.equal(resultOf(cellWithSetup({ digest: "d1" })).outside_service, null);
  const { setup: _gone, ...fpWithoutSetup } = FIXTURE_FP;
  assert.equal(resultOf({ fingerprint: fpWithoutSetup }).outside_service, null);
  assert.equal(resultOf({}).outside_service, null);
});

test("the outside server is read from the cell's recorded fingerprint", async () => {
  await inRuns(async (root) => {
    const dir = writeRun(root, "cumulative-remote", { model: "p/remote", status: graded });
    writeCellFingerprint(dir, 0, { values: { ...FIXTURE_FP, setup: { digest: "d1", server: "https://mem.example.com", agents: [], cards: [] } } });
    const local = writeRun(root, "cumulative-local", { model: "p/local", status: graded });
    writeCellFingerprint(local, 0, { values: { ...FIXTURE_FP, setup: { digest: "d1", server: "own computer", agents: [], cards: [] } } });
    const rows = Object.fromEntries((await readResults(root)).map((r) => [r.model, r]));
    assert.deepEqual([rows.remote.outside_service, rows.local.outside_service], ["https://mem.example.com", null]);
  });
});

test("a model's own name may have slashes", () => {
  assert.deepEqual(modelParts("openrouter/a/b"), { provider: "openrouter", model: "a/b" });
  assert.deepEqual(modelParts("local-llm-proxy/m"), { provider: "local-llm-proxy", model: "m" });
  assert.deepEqual(modelParts(null), { provider: null, model: null });
});
