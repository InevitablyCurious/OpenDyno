// GET /api/tui — keyed on the cell's ADDRESS, `<run_dir>::<sequence_index>`:
// the key every per-cell read uses, and one that survives a control-plane
// restart (the ledger's run_id did not). No cell is a 400 — there is no
// "newest cell" to fall back to — and a cell whose cell.start record is absent
// answers 200 with "no session observed yet", spawning no capture.

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, relative } from "node:path";

// state.mjs reads the bench root once at import: point it at a temp dir first,
// so nothing here touches the real runs root. (node --test runs each file in
// its own process: this never leaks elsewhere.)
process.env.BENCH_CONTROL_BENCH_ROOT = mkdtempSync(join(tmpdir(), "tui-route-bench-"));
const { routes } = await import("../routes/run.mjs");
const { RUNS_ROOT } = await import("../state.mjs");

function tuiRoute() {
  const r = routes.find((r) => r.method === "GET" && r.path === "/api/tui");
  assert.ok(r, "GET /api/tui route exists");
  return r;
}

function fakeRes() {
  return {
    status: null,
    body: null,
    writeHead(code) { this.status = code; },
    end(text) { this.body = JSON.parse(text); },
  };
}

test("GET /api/tui with no cell, or a malformed one → 400, never a newest-cell fallback", async () => {
  for (const q of ["", "?cell=", "?cell=no-separator", "?cell=r%2Fx%3A%3A-1"]) {
    const res = fakeRes();
    await tuiRoute().handle({}, res, new URL(`http://x/api/tui${q}`));
    assert.equal(res.status, 400, q);
    assert.match(res.body.error, /cell required/);
  }
});

test("GET /api/tui?cell=<a cell that is not running> → 200 keyed on the cell, nothing attached", async () => {
  mkdirSync(RUNS_ROOT, { recursive: true });
  const runDir = relative(RUNS_ROOT, mkdtempSync(join(RUNS_ROOT, "tui-route-")));
  const cell = `${runDir}::0`;
  const res = fakeRes();
  await tuiRoute().handle({}, res, new URL(`http://x/api/tui?cell=${encodeURIComponent(cell)}`));

  assert.equal(res.status, 200);
  assert.equal(res.body.cell, cell, "response is keyed on the cell address");
  assert.equal(res.body.running, false);
  assert.equal(res.body.session_id, null);
  // Not a running run: nothing to attach to, so no capture is started (an
  // attach to a dead serve address failed and retried five times — the
  // operator, 2026-10-18).
  assert.match(res.body.reason, /not running/);
});

test("GET /api/tui?cell=<a no-screen cell> → 200 says there is no screen, never 'serve address not published'", async () => {
  mkdirSync(RUNS_ROOT, { recursive: true });
  const runDir = relative(RUNS_ROOT, mkdtempSync(join(RUNS_ROOT, "tui-route-noscreen-")));
  const cellDir = join(RUNS_ROOT, runDir, "variantA", "cell-0000");
  mkdirSync(cellDir, { recursive: true });
  writeFileSync(
    join(cellDir, "live.jsonl"),
    JSON.stringify({ v: 1, ts: 1, kind: "cell.start", cell_seq: 0, session_id: "ses_pi", helper_view: "none" }) + "\n",
  );
  const cell = `${runDir}::0`;
  const res = fakeRes();
  await tuiRoute().handle({}, res, new URL(`http://x/api/tui?cell=${encodeURIComponent(cell)}`));

  assert.equal(res.status, 200);
  assert.equal(res.body.cell, cell);
  assert.equal(res.body.helper, null);
  assert.equal(res.body.session_id, "ses_pi");
  assert.equal(res.body.frame, null);
  assert.equal(res.body.screen, false, "the data states there is no screen");
  assert.equal(res.body.helper_view, "none");
  assert.equal(res.body.running, false, "liveness is the actual cell state");
  assert.match(res.body.reason, /has no screen to mirror/);
  assert.doesNotMatch(res.body.reason, /serve address|serve password|no session observed/);
});

test("GET /api/tui?cell=<a text-only cell> → 200 takes the no-screen path, never the mirror path", async () => {
  mkdirSync(RUNS_ROOT, { recursive: true });
  const runDir = relative(RUNS_ROOT, mkdtempSync(join(RUNS_ROOT, "tui-route-text-")));
  const cellDir = join(RUNS_ROOT, runDir, "variantA", "cell-0000");
  mkdirSync(cellDir, { recursive: true });
  writeFileSync(
    join(cellDir, "live.jsonl"),
    JSON.stringify({ v: 1, ts: 1, kind: "cell.start", cell_seq: 0, session_id: "ses_hermes", helper_view: "text" }) + "\n",
  );
  const cell = `${runDir}::0`;
  const res = fakeRes();
  await tuiRoute().handle({}, res, new URL(`http://x/api/tui?cell=${encodeURIComponent(cell)}`));

  assert.equal(res.status, 200);
  assert.equal(res.body.cell, cell);
  assert.equal(res.body.helper, null);
  assert.equal(res.body.session_id, "ses_hermes");
  assert.equal(res.body.frame, null);
  assert.equal(res.body.screen, false, "a text-only helper is not a screen");
  assert.equal(res.body.helper_view, "text");
  assert.equal(res.body.running, false, "liveness is the actual cell state");
  assert.match(res.body.reason, /has no screen to mirror/);
  assert.doesNotMatch(res.body.reason, /serve address|serve password|no session observed/);
});
