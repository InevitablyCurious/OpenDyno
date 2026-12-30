// Every cell of the tree, by its address: runs of several models go side by side,
// and each folder has a cell 0 of its own (control/board/lib/tree-cells.mjs).

import test from "node:test";
import assert from "node:assert/strict";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { treeCells } from "./lib/tree-cells.mjs";

const run = (model, over = {}) => ({ run_dir: `t/${model}`, sequence_index: 0, model, variant: "a", ...over });
const short = (cells) => cells.map((c) => [c.run_dir, c.live ? "live" : "ended", (c.live ?? c.ended)?.model ?? null, c.verdict?.problems ?? null]);

async function withRoot(fn) {
  const root = await mkdtemp(join(tmpdir(), "tree-cells-"));
  try {
    await fn(root, async (dir, runs) => {
      await mkdir(join(root, dir), { recursive: true });
      await writeFile(join(root, dir, "manifest.json"), JSON.stringify({ created_at: "2026-12-30T00:00:00Z" }));
      const rows = [];
      for (const { sequence_index, problems } of runs) {
        await mkdir(join(root, dir, "variantA", `cell-${String(sequence_index).padStart(4, "0")}`), { recursive: true });
        rows.push(JSON.stringify({ type: "attempt", sequence_index, attempt: 1, verdict: "FAIL", progress: { problems_before: problems } }));
      }
      await writeFile(join(root, dir, "manifest.status.jsonl"), rows.join("\n"));
    });
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

test("TREE CELLS: a run that ended keeps its place and its name while another model's cell 0 goes on", async () => {
  await withRoot(async (root) => {
    const { runDir, cells } = await treeCells(root, { runs: [run("b"), run("c")], ended: [run("a", { ended: { reason: "exit 0" } })] });
    assert.deepEqual(short(cells), [["t/b", "live", "b", null], ["t/c", "live", "c", null], ["t/a", "ended", "a", null]]);
    assert.equal(cells[2].ended.ended.reason, "exit 0");
    assert.equal(runDir, "t/b");
  });
});

test("TREE CELLS: a verdict belongs to its own folder's cell, never to another model's cell of the same number", async () => {
  await withRoot(async (root, batch) => {
    await batch("t/a", [{ sequence_index: 0, problems: 7 }, { sequence_index: 1, problems: 3 }]);
    const { cells } = await treeCells(root, { runs: [run("b")], ended: [run("a")] });
    assert.deepEqual(short(cells), [["t/b", "live", "b", null], ["t/a", "ended", "a", 7], ["t/a", "ended", null, 3]], "a scored cell with no launch record is listed too");
  });
});

test("TREE CELLS: cells of one batch, live or ended, are listed once each", async () => {
  await withRoot(async (root, batch) => {
    await batch("t/a", [0, 1, 2].map((sequence_index) => ({ sequence_index, problems: sequence_index })));
    const { cells } = await treeCells(root, { runs: [run("a", { sequence_index: 1 })], ended: [run("a"), run("a", { sequence_index: 2 })] });
    assert.deepEqual(cells.map((c) => [c.sequence_index, c.live !== null, c.verdict.problems]), [[1, true, 1], [0, false, 0], [2, false, 2]]);
  });
});
