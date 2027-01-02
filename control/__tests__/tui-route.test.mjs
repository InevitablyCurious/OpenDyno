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
const { RUNS_ROOT, tui } = await import("../state.mjs");
const { agentEventsPath } = await import("../agent-events.mjs");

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

test("a not-running cell's /api/tui tears down its live lead and helper captures", async () => {
  mkdirSync(RUNS_ROOT, { recursive: true });
  const runDir = relative(RUNS_ROOT, mkdtempSync(join(RUNS_ROOT, "tui-route-clean-")));
  const cell = `${runDir}::0`;
  const helperKey = `${cell}::ses_h`;
  // Seed a live capture for the lead and a helper on the real TuiMirror. The
  // spec spawns `sh -c true` (harmless, exits at once) so no opencode binary,
  // cell, or serve port is needed.
  const spec = {
    target: "host",
    prepare: () => ({
      argv: ["-q", "/dev/null", "sh", "-c", "true"],
      env: process.env,
      home: null,
      cleanup: async () => {},
    }),
  };
  tui.pollFor(cell, spec, "ses_a");
  tui.pollFor(helperKey, spec, "ses_h");
  assert.ok(tui.captures.has(cell), "lead capture seeded");
  assert.ok(tui.captures.has(helperKey), "helper capture seeded");

  const res = fakeRes();
  await tuiRoute().handle({}, res, new URL(`http://x/api/tui?cell=${encodeURIComponent(cell)}`));

  assert.equal(res.status, 200);
  assert.equal(res.body.running, false);
  assert.equal(tui.captures.has(cell), false, "the lead capture was torn down");
  assert.equal(tui.captures.has(helperKey), false, "the helper capture was torn down");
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
  assert.equal(res.body.mode, "text");
  assert.equal(res.body.harness, "pi", "helper_view none falls back to the pi harness");
  assert.equal(typeof res.body.text, "object");
  assert.ok(res.body.text && typeof res.body.text === "object" && !Array.isArray(res.body.text));
  assert.ok(Array.isArray(res.body.text.rows));
  assert.equal(typeof res.body.text.available, "boolean");
  assert.equal(typeof res.body.text.running, "boolean");
  assert.equal(typeof res.body.text.lead, "boolean");
  assert.match(res.body.reason, /shown as text/);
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
  assert.equal(res.body.mode, "text");
  assert.equal(res.body.harness, "hermes", "helper_view text falls back to the hermes harness");
  assert.equal(typeof res.body.text, "object");
  assert.ok(res.body.text && typeof res.body.text === "object" && !Array.isArray(res.body.text));
  assert.ok(Array.isArray(res.body.text.rows));
  assert.match(res.body.reason, /shown as text/);
  assert.doesNotMatch(res.body.reason, /serve address|serve password|no session observed/);
});

test("an ended opencode screen cell with no recorded steps resolves to none", async () => {
  mkdirSync(RUNS_ROOT, { recursive: true });
  const runDir = relative(RUNS_ROOT, mkdtempSync(join(RUNS_ROOT, "tui-route-screen-")));
  const cellDir = join(RUNS_ROOT, runDir, "variantA", "cell-0000");
  mkdirSync(cellDir, { recursive: true });
  writeFileSync(
    join(cellDir, "live.jsonl"),
    JSON.stringify({
      v: 1,
      ts: 1,
      kind: "cell.start",
      cell_seq: 0,
      session_id: "ses_a",
      helper_view: "screen",
      serve_url: "http://127.0.0.1:9123",
    }) + "\n",
  );
  writeFileSync(join(cellDir, "serve-password"), "pw\n");
  const cell = `${runDir}::0`;
  const res = fakeRes();
  await tuiRoute().handle({}, res, new URL(`http://x/api/tui?cell=${encodeURIComponent(cell)}`));

  assert.equal(res.status, 200);
  assert.equal(res.body.cell, cell);
  assert.equal(res.body.helper, null);
  assert.equal(res.body.screen, false, "an ended cell has no screen to attach to");
  assert.equal(res.body.mode, "none", "an ended opencode cell with no recorded steps has nothing to show");
  assert.equal(res.body.harness, "opencode", "helper_view screen falls back to opencode");
  assert.equal(res.body.helper_view, "screen");
  assert.equal(res.body.session_id, "ses_a", "an ended opencode cell keeps its target session id");
  assert.equal(res.body.frame, null, "an ended cell has no frame");
  assert.equal(res.body.text, null, "the none answer carries no text rows");
  assert.equal(res.body.running, false);
  assert.match(res.body.reason, /no recorded steps/);
});

test("an ended opencode cell resolves to text (recorded steps), never the notRunning screen shape", async () => {
  mkdirSync(RUNS_ROOT, { recursive: true });
  const runDir = relative(RUNS_ROOT, mkdtempSync(join(RUNS_ROOT, "tui-route-ended-text-")));
  const cellDir = join(RUNS_ROOT, runDir, "variantA", "cell-0000");
  mkdirSync(cellDir, { recursive: true });
  writeFileSync(
    join(cellDir, "live.jsonl"),
    JSON.stringify({ v: 1, ts: 1, kind: "cell.start", cell_seq: 0, session_id: "ses_a", helper_view: "screen" }) + "\n",
  );
  writeFileSync(
    agentEventsPath(RUNS_ROOT, runDir),
    JSON.stringify({
      id: "evt_1",
      kind: "thinking",
      type: "session.reasoning.delta",
      name: "thinking",
      detail: "weighing move 1",
      text: "weighing move 1",
      at: 1798294102416,
      session_id: "ses_h",
      tool: null,
      file: null,
      truncated: false,
      seq: 1,
    }) + "\n",
  );
  const cell = `${runDir}::0`;
  const res = fakeRes();
  await tuiRoute().handle(
    {},
    res,
    new URL(`http://x/api/tui?cell=${encodeURIComponent(cell)}&helper=ses_h`),
  );

  assert.equal(res.status, 200);
  assert.equal(res.body.cell, cell);
  assert.equal(res.body.helper, "ses_h");
  assert.equal(res.body.mode, "text");
  assert.equal(res.body.harness, "opencode");
  assert.equal(res.body.running, false);
  assert.equal(res.body.frame, null, "an ended cell has no frame");
  assert.ok(res.body.text !== undefined && res.body.text !== null, "the text answer carries text rows");
  assert.ok(Array.isArray(res.body.text.rows));
  assert.ok(res.body.text.rows.length >= 1);
  assert.ok(res.body.text.rows.every((r) => (r.session_id ?? null) === "ses_h"));
  assert.match(res.body.reason, /shown as text/);
});

test("a text cell returns cached text rows", async () => {
  mkdirSync(RUNS_ROOT, { recursive: true });
  const runDir = relative(RUNS_ROOT, mkdtempSync(join(RUNS_ROOT, "tui-route-textrows-")));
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
  assert.equal(res.body.screen, false);
  assert.equal(res.body.mode, "text");
  assert.equal(res.body.harness, "pi");
  assert.equal(res.body.session_id, "ses_pi");
  assert.equal(typeof res.body.text, "object");
  assert.ok(res.body.text && typeof res.body.text === "object");
  assert.ok(Array.isArray(res.body.text.rows));
});

test("a helper text query carries the helper id", async () => {
  mkdirSync(RUNS_ROOT, { recursive: true });
  const runDir = relative(RUNS_ROOT, mkdtempSync(join(RUNS_ROOT, "tui-route-helper-")));
  const cellDir = join(RUNS_ROOT, runDir, "variantA", "cell-0000");
  mkdirSync(cellDir, { recursive: true });
  writeFileSync(
    join(cellDir, "live.jsonl"),
    JSON.stringify({ v: 1, ts: 1, kind: "cell.start", cell_seq: 0, session_id: "ses_pi", helper_view: "none" }) + "\n",
  );
  const cell = `${runDir}::0`;
  const helper = "call_1_0#0";
  const res = fakeRes();
  await tuiRoute().handle(
    {},
    res,
    new URL(`http://x/api/tui?cell=${encodeURIComponent(cell)}&helper=${encodeURIComponent(helper)}`),
  );

  assert.equal(res.status, 200);
  assert.equal(res.body.cell, cell);
  assert.equal(res.body.helper, "call_1_0#0");
  assert.equal(res.body.session_id, "call_1_0#0", "the helper id stands in for the lead session id");
  assert.equal(res.body.screen, false);
  assert.equal(res.body.mode, "text");
});

