// ─────────────────────────────────────────────────────────────────────────────
// opencode-serve — the board source must attribute the run to the run's OWN
// (lead) session id from the cell's cell.start record, never to the newest
// session on the serve: with helpers in flight the newest session is often a
// helper, and its tokens would stand on the run's card. A helper view names
// its own id via ctx.helper; an unknown id is a stated absence, not a fallback.
// ─────────────────────────────────────────────────────────────────────────────

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// node --test runs each file in its own process: point the bench root at a temp
// dir FIRST so nothing here touches the real runs root.
process.env.BENCH_CONTROL_BENCH_ROOT = mkdtempSync(join(tmpdir(), "opencode-serve-bench-"));
const { readCell } = await import("./sources/opencode-serve.mjs");

const runsRoot = mkdtempSync(join(tmpdir(), "opencode-serve-runs-"));
const runDir = "run-A";

// The cell's own live.jsonl, headed by its cell.start record: the LEAD's
// session id and the cell's serve address both live on this one record.
mkdirSync(join(runsRoot, runDir, "variantA", "cell-0000"), { recursive: true });
writeFileSync(
  join(runsRoot, runDir, "variantA", "cell-0000", "live.jsonl"),
  JSON.stringify({ kind: "cell.start", cell_seq: 0, session_id: "ses_lead", serve_url: "http://127.0.0.1:1" }) + "\n",
);

// The serve's /session list: the LEAD is OLD, a HELPER is NEW. Picking the
// newest session would put the helper's tokens on the run's card.
const SESSIONS = [
  {
    id: "ses_lead",
    time: { created: 1000, updated: 1000 },
    tokens: { input: 10, output: 2, reasoning: 0, cache: { read: 0, write: 0 } },
  },
  {
    id: "ses_h1",
    time: { created: 2000, updated: 9000 },
    tokens: { input: 9999, output: 9999, reasoning: 9999, cache: { read: 9999, write: 9999 } },
  },
];

const realFetch = globalThis.fetch;
globalThis.fetch = async (url) => {
  if (String(url) !== "http://127.0.0.1:1/session") throw new Error(`unexpected fetch ${url}`);
  return { ok: true, status: 200, json: async () => SESSIONS };
};

test.after(() => {
  globalThis.fetch = realFetch;
});

const cell = { run_dir: runDir, sequence_index: 0, running: true };

// Two more cells: one whose cell.start names NO session id, one whose id is
// absent from the serve's list. Both must state an absence — never fall back.
for (const [dir, start] of [
  ["run-no-id", { kind: "cell.start", cell_seq: 0, serve_url: "http://127.0.0.1:1" }],
  ["run-ghost", { kind: "cell.start", cell_seq: 0, session_id: "ses_ghost", serve_url: "http://127.0.0.1:1" }],
]) {
  mkdirSync(join(runsRoot, dir, "variantA", "cell-0000"), { recursive: true });
  writeFileSync(join(runsRoot, dir, "variantA", "cell-0000", "live.jsonl"), JSON.stringify(start) + "\n");
}

test("readCell attributes the run to the LEAD session from cell.start, not the newest session", async () => {
  const out = await readCell({ runsRoot, cell });
  assert.equal(out.ok, true);
  assert.equal(out.patch.run.session_id, "ses_lead");
  assert.equal(out.patch.run.tokens.input, 10);
});

test("readCell attributes to the helper's own id when ctx.helper names it", async () => {
  const out = await readCell({ runsRoot, cell, helper: "ses_h1" });
  assert.equal(out.ok, true);
  assert.equal(out.patch.run.session_id, "ses_h1");
  assert.equal(out.patch.run.tokens.input, 9999);
});

test("readCell states an absence when the cell names no session id (no newest fallback)", async () => {
  const out = await readCell({ runsRoot, cell: { run_dir: "run-no-id", sequence_index: 0, running: true } });
  assert.equal(out.ok, false);
  assert.match(out.reason, /no session id known for this cell/);
});

test("readCell states an absence when the run's session is not in the serve's list", async () => {
  const out = await readCell({ runsRoot, cell: { run_dir: "run-ghost", sequence_index: 0, running: true } });
  assert.equal(out.ok, false);
  assert.match(out.reason, /not in the serve's session list/);
});
