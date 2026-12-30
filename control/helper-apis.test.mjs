// HELPER-AWARE TERMINAL/STREAM APIS — ?helper=<id> scopes /api/events,
// /api/stream's TUI mirror, and /api/tui to one helper's stream. The helper's
// id IS its session_id, so every read is a session_id filter. route files that
// are not import-safe (events.mjs, board.mjs) are pinned by source; run.mjs's
// /api/tui is called directly on a not-running cell so no capture spawns.

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, relative } from "node:path";

// state.mjs reads the bench root once at import: point it at a temp dir first,
// so nothing here touches the real runs root.
process.env.BENCH_CONTROL_BENCH_ROOT = mkdtempSync(join(tmpdir(), "helper-apis-"));
process.env.BENCH_CONTROL_PORT = "8998";

const { readAgentEvents, agentEventsPath, appendAgentEvents } = await import("./agent-events.mjs");
const { groupTuiSubscribers } = await import("./board/lib/tui.mjs");
const { routes } = await import("./routes/run.mjs");
const { RUNS_ROOT } = await import("./state.mjs");

const HERE = new URL(".", import.meta.url).pathname;
const EVENTS_SRC = readFileSync(join(HERE, "routes", "events.mjs"), "utf8");
const BOARD_SRC = readFileSync(join(HERE, "routes", "board.mjs"), "utf8");

test("readAgentEvents({ helper }) filters to the helper's session, never the lead's", async () => {
  const root = mkdtempSync(join(tmpdir(), "helper-apis-ae-"));
  try {
    const runDir = "helper-run";
    const J = (o) => `${JSON.stringify(o)}\n`;
    const rows = [
      { id: "e1", kind: "tool", type: "message.part.updated:tool", at: 1, session_id: "ses_lead", seq: 1 },
      { id: "e2", kind: "tool", type: "message.part.updated:tool", at: 2, session_id: "ses_h1", seq: 2 },
      { id: "e3", kind: "error", type: "session.error", at: 3, session_id: "ses_h1", seq: 3 },
      { id: "e4", kind: "tool", type: "message.part.updated:tool", at: 4, session_id: "ses_lead", seq: 4 },
    ];
    await appendAgentEvents(agentEventsPath(root, runDir), rows);

    // The lead's session id comes from the cell.start record at the cell dir head.
    const cellDir = join(root, runDir, "variantA", "cell-0000");
    mkdirSync(cellDir, { recursive: true });
    writeFileSync(
      join(cellDir, "live.jsonl"),
      J({ v: 1, ts: 1, kind: "cell.start", session_id: "ses_lead", cell_seq: 0, serve_url: "http://127.0.0.1:8100" }),
    );

    const helper = await readAgentEvents({ runsRoot: root, runDir, helper: "ses_h1" });
    assert.equal(helper.rows.length, 2);
    assert.ok(helper.rows.every((r) => r.session_id === "ses_h1"));
    assert.deepEqual(helper.rows.map((r) => r.id), ["e2", "e3"]);
    assert.equal(helper.counts.tool, 1, "counts reflect the filtered rows");
    assert.equal(helper.counts.error, 1);

    const lead = await readAgentEvents({ runsRoot: root, runDir, sequenceIndex: 0 });
    assert.equal(lead.rows.length, 2);
    assert.ok(lead.rows.every((r) => r.session_id === "ses_lead"));
    assert.deepEqual(lead.rows.map((r) => r.id), ["e1", "e4"]);

    // A helper wins even when sequenceIndex is also passed (the helper's session
    // is not the cell's lead session).
    const both = await readAgentEvents({ runsRoot: root, runDir, sequenceIndex: 0, helper: "ses_h1" });
    assert.deepEqual(both.rows.map((r) => r.id), ["e2", "e3"]);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("groupTuiSubscribers groups by cell + helper composite; no helper keeps the bare cell key", () => {
  const cell = "r/x::0";
  const lead = { benchWantsTui: true, benchTuiCell: cell };
  const lead2 = { benchWantsTui: true, benchTuiCell: cell, benchTuiHelper: null };
  const h1 = { benchWantsTui: true, benchTuiCell: cell, benchTuiHelper: "ses_h1" };
  const h2 = { benchWantsTui: true, benchTuiCell: cell, benchTuiHelper: "ses_h2" };

  const groups = groupTuiSubscribers([lead, lead2, h1, h2]);
  assert.equal(groups.size, 3);
  assert.deepEqual(groups.get(cell), [lead, lead2], "no helper groups under the bare cell key");
  assert.deepEqual(groups.get(`${cell}::ses_h1`), [h1]);
  assert.deepEqual(groups.get(`${cell}::ses_h2`), [h2]);
});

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

test("GET /api/tui?cell=<not running>&helper=<id> → 200 mirrored on the helper's session", async () => {
  mkdirSync(RUNS_ROOT, { recursive: true });
  const runDir = relative(RUNS_ROOT, mkdtempSync(join(RUNS_ROOT, "helper-tui-")));
  const cell = `${runDir}::0`;

  const helperRes = fakeRes();
  await tuiRoute().handle({}, helperRes, new URL(`http://x/api/tui?cell=${encodeURIComponent(cell)}&helper=ses_h1`));
  assert.equal(helperRes.status, 200);
  assert.equal(helperRes.body.helper, "ses_h1");
  assert.equal(helperRes.body.session_id, "ses_h1", "helper id IS the attached session id");
  assert.equal(helperRes.body.cell, cell, "response is keyed on the cell address, not the composite");
  assert.equal(helperRes.body.running, false);

  const leadRes = fakeRes();
  await tuiRoute().handle({}, leadRes, new URL(`http://x/api/tui?cell=${encodeURIComponent(cell)}`));
  assert.equal(leadRes.status, 200);
  assert.equal(leadRes.body.helper, null);
  assert.equal(leadRes.body.session_id, null, "no cell.start record → no lead session");
  assert.equal(leadRes.body.cell, cell);

  const badRes = fakeRes();
  await tuiRoute().handle({}, badRes, new URL("http://x/api/tui?helper=ses_h1"));
  assert.equal(badRes.status, 400, "helper without a cell is still a 400");
});

test("SOURCE-PIN: /api/stream reads helper into benchTuiHelper", () => {
  assert.match(BOARD_SRC, /benchTuiHelper = url\.searchParams\.get\("helper"\)/);
});

test("SOURCE-PIN: /api/events reads helper and filters both branches", () => {
  assert.match(EVENTS_SRC, /searchParams\.get\("helper"\)/);
  assert.match(EVENTS_SRC, /session: helper/);
  // The persisted branch passes helper to readAgentEvents without dropping
  // sequenceIndex (the existing source pin requires sequenceIndex in the call).
  assert.match(EVENTS_SRC, /readAgentEvents\(\{[^)]*sequenceIndex[^)]*helper/);
});
