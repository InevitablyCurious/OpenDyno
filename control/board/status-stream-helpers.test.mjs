// ─────────────────────────────────────────────────────────────────────────────
// SOURCE: status-stream — the helpers' share apart from the whole-DB total.
//
// `run.tokens` keeps its whole-DB meaning (lead + helpers) from cost.json
// `phases.total`; `run.helpers` is the helpers' aggregate Task 2 wrote under
// `phases.total.helpers`, null when the stamp has no helpers block. readCell is
// exercised against a real tmpdir — no mocked fs.
// ─────────────────────────────────────────────────────────────────────────────

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, mkdir, writeFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { readCell } from "./sources/status-stream.mjs";

const RUN_DIR = "cumulative";
const TOTAL = {
  input_tokens: 1000,
  output_tokens: 500,
  reasoning_tokens: 200,
  cache_read_tokens: 9000,
  cache_write_tokens: 100,
  turns: 40,
  context_peak: 120000,
};
const HELPERS = {
  input_tokens: 300,
  output_tokens: 100,
  reasoning_tokens: 50,
  cache_read_tokens: 4000,
  cache_write_tokens: 0,
  turns: 6,
};

/** Lay down a temp runs root with one attempt row + one cost stamp. */
async function onRoot(total, fn) {
  const root = await mkdtemp(join(tmpdir(), "bench-dash-helpers-"));
  try {
    const dir = join(root, RUN_DIR);
    const cell = join(dir, "variantA", "cell-0000");
    await mkdir(cell, { recursive: true });
    await writeFile(
      join(dir, "manifest.status.jsonl"),
      `${JSON.stringify({
        sequence_index: 0,
        type: "attempt",
        attempt: 1,
        verdict: "PASS",
        variant: "a",
        terminal_outcome: true,
      })}\n`,
      "utf8",
    );
    await writeFile(
      join(cell, "cost.json"),
      `${JSON.stringify({ schema_version: 2, phases: { total } })}\n`,
      "utf8",
    );
    return await fn(root);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

async function readRun(root) {
  const res = await readCell({
    runsRoot: root,
    cell: { run_dir: RUN_DIR, sequence_index: 0 },
  });
  assert.equal(res.ok, true, `status-stream should read: ${res.reason ?? ""}`);
  return res.patch.run;
}

test("status-stream: run.helpers is the helpers' share apart; run.tokens stays whole-DB", async () => {
  await onRoot({ ...TOTAL, helpers: HELPERS }, async (root) => {
    const run = await readRun(root);
    assert.deepEqual(run.tokens, {
      input: 1000,
      output: 500,
      reasoning: 200,
      cache_read: 9000,
      cache_write: 100,
    });
    assert.deepEqual(run.helpers, {
      input: 300,
      output: 100,
      reasoning: 50,
      cache_read: 4000,
      cache_write: 0,
      turns: 6,
    });
  });
});

test("status-stream: a stamp without a helpers block yields run.helpers === null", async () => {
  await onRoot({ ...TOTAL }, async (root) => {
    const run = await readRun(root);
    assert.equal(run.helpers, null);
    assert.equal(run.models, null);
    assert.equal(run.tokens.input, 1000, "whole-DB tokens unaffected when helpers are absent");
  });
});

test("status-stream: run.models carries the per-model breakdown verbatim when the stamp has one", async () => {
  const MODELS = {
    "deepseek/deepseek-v4.1-flash": {
      input_tokens: 800,
      output_tokens: 400,
      reasoning_tokens: 150,
      cache_read_tokens: 7000,
      cache_write_tokens: 80,
      turns: 30,
      agents: 1,
      price: null,
    },
    "glm-5": {
      input_tokens: 200,
      output_tokens: 100,
      reasoning_tokens: 50,
      cache_read_tokens: 2000,
      cache_write_tokens: 20,
      turns: 10,
      agents: 1,
      price: null,
    },
  };
  await onRoot({ ...TOTAL, helpers: HELPERS, models: MODELS }, async (root) => {
    const run = await readRun(root);
    assert.deepEqual(run.models, MODELS);
    assert.equal(run.tokens.input, 1000, "whole-DB tokens unchanged by the per-model breakdown");
  });
});
