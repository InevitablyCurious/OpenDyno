// How a cell ended, as the live-stream source reads it from the cell's own stream.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { readCell } from "./sources/live-stream.mjs";

test("the stream reader reports how the cell ended", async () => {
  const root = mkdtempSync(join(tmpdir(), "ended-"));
  try {
    const campaign = join(root, "1789632137", "local", "p", "m");
    const cell = join(campaign, "variantA", "cell-0000");
    mkdirSync(cell, { recursive: true });
    writeFileSync(join(root, "active-tree.json"), JSON.stringify({ active: "1789632137" }));
    writeFileSync(join(campaign, "manifest.json"), JSON.stringify({ created_at: "2026-09-17T08:02:17Z", schedule: [] }));
    const lines = [
      { kind: "cell.start", variant: "a" },
      { kind: "attempt.end", attempt: 1, verdict: "FAIL", failed: 2 },
      { kind: "cell.end", verdict: "FAIL", terminal_reason: "context_exhausted" },
    ];
    writeFileSync(join(cell, "live.jsonl"), lines.map((l) => JSON.stringify(l)).join("\n") + "\n");
    const out = await readCell({ runsRoot: root, cell: { run_dir: "1789632137/local/p/m", sequence_index: 0 } });
    assert.equal(out.ok, true, out.reason);
    assert.equal(out.patch.live.ended.terminal_reason, "context_exhausted");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
