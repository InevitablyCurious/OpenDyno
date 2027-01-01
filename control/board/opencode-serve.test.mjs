// ─────────────────────────────────────────────────────────────────────────────
// opencode-serve — the board source must attribute the run to the run's OWN
// (lead) session id from the cell's cell.start record, never to the newest
// session on the serve: with helpers in flight the newest session is often a
// helper, and its tokens would stand on the run's card. A helper view names
// its own id via ctx.helper; an unknown id is a stated absence, not a fallback.
//
// 2.7.0 door: GET /api/session with HTTP Basic (user `opencode`, per-cell
// password from the side file <cell dir>/serve-password), JSON content-type,
// { data: [Session.Info], cursor } wrapper. A 200 HTML page from the HTML-200
// door is rejected, never parsed as JSON.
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
const PASSWORD = "test-serve-secret";

// The cell's own live.jsonl, headed by its cell.start record: the LEAD's
// session id and the cell's serve address both live on this one record.
// The serve password is a SIDE file beside it, never on cell.start.
mkdirSync(join(runsRoot, runDir, "variantA", "cell-0000"), { recursive: true });
writeFileSync(
  join(runsRoot, runDir, "variantA", "cell-0000", "live.jsonl"),
  JSON.stringify({ kind: "cell.start", cell_seq: 0, session_id: "ses_lead", serve_url: "http://127.0.0.1:1", helper_view: "screen" }) + "\n",
);
writeFileSync(join(runsRoot, runDir, "variantA", "cell-0000", "serve-password"), PASSWORD + "\n");

// The serve's /api/session list: the LEAD is OLD, a HELPER is NEW. Picking the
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

const seen = [];
const realFetch = globalThis.fetch;
globalThis.fetch = async (url, init) => {
  const href = String(url);
  seen.push({ url: href, headers: init?.headers ?? {} });
  if (href === "http://127.0.0.1:2/api/session") {
    // The HTML-200 door answers 200 with an HTML page — must never parse.
    return {
      ok: true,
      status: 200,
      headers: { get: (k) => (String(k).toLowerCase() === "content-type" ? "text/html; charset=utf-8" : null) },
      json: async () => {
        throw new Error("HTML body must never be parsed as JSON");
      },
    };
  }
  if (href !== "http://127.0.0.1:1/api/session") throw new Error(`unexpected fetch ${href}`);
  return {
    ok: true,
    status: 200,
    headers: { get: (k) => (String(k).toLowerCase() === "content-type" ? "application/json" : null) },
    json: async () => ({ data: SESSIONS, cursor: { previous: null, next: null } }),
  };
};

test.after(() => {
  globalThis.fetch = realFetch;
});

const cell = { run_dir: runDir, sequence_index: 0, running: true };

// More cells: no session id, a ghost id, an HTML-200 door, and no serve
// password file. Each must state an absence — never fall back.
for (const [dir, start, password] of [
  ["run-no-id", { kind: "cell.start", cell_seq: 0, serve_url: "http://127.0.0.1:1" }, PASSWORD],
  ["run-ghost", { kind: "cell.start", cell_seq: 0, session_id: "ses_ghost", serve_url: "http://127.0.0.1:1" }, PASSWORD],
  ["run-html", { kind: "cell.start", cell_seq: 0, session_id: "ses_lead", serve_url: "http://127.0.0.1:2" }, PASSWORD],
  ["run-no-pass", { kind: "cell.start", cell_seq: 0, session_id: "ses_lead", serve_url: "http://127.0.0.1:1" }, null],
  ["run-no-screen", { kind: "cell.start", cell_seq: 0, session_id: "ses_lead", helper_view: "none" }, PASSWORD],
  ["run-no-screen-text", { kind: "cell.start", cell_seq: 0, session_id: "ses_lead", helper_view: "text" }, PASSWORD],
]) {
  mkdirSync(join(runsRoot, dir, "variantA", "cell-0000"), { recursive: true });
  writeFileSync(join(runsRoot, dir, "variantA", "cell-0000", "live.jsonl"), JSON.stringify(start) + "\n");
  if (password !== null) {
    writeFileSync(join(runsRoot, dir, "variantA", "cell-0000", "serve-password"), password + "\n");
  }
}

test("readCell calls /api/session with Basic auth and unwraps {data}, attributing the LEAD session from cell.start", async () => {
  const out = await readCell({ runsRoot, cell });
  assert.equal(out.ok, true);
  assert.equal(out.patch.run.session_id, "ses_lead");
  assert.equal(out.patch.run.tokens.input, 10);
  assert.equal(out.provenance.path, "http://127.0.0.1:1/api/session");
  const last = seen.at(-1);
  assert.equal(last.url, "http://127.0.0.1:1/api/session");
  assert.equal(last.headers.authorization, "Basic " + Buffer.from(`opencode:${PASSWORD}`).toString("base64"));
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

test("readCell rejects an HTML 200 from the HTML-200 door (non-JSON content-type)", async () => {
  const out = await readCell({ runsRoot, cell: { run_dir: "run-html", sequence_index: 0, running: true } });
  assert.equal(out.ok, false);
  assert.match(out.reason, /non-JSON/);
  assert.match(out.reason, /text\/html/);
});

test("readCell states an absence when no serve password file exists", async () => {
  const out = await readCell({ runsRoot, cell: { run_dir: "run-no-pass", sequence_index: 0, running: true } });
  assert.equal(out.ok, false);
  assert.match(out.reason, /no serve password known for this cell/);
});

test("readCell states a no-screen cell has no opencode serve — never that its address is unpublished", async () => {
  const out = await readCell({ runsRoot, cell: { run_dir: "run-no-screen", sequence_index: 0, running: true } });
  assert.equal(out.ok, false);
  assert.match(out.reason, /no screen/);
  assert.doesNotMatch(out.reason, /serve address|serve password/);
});

test("readCell states a text-only (no screen) cell has no opencode serve — never that its address is unpublished", async () => {
  const out = await readCell({ runsRoot, cell: { run_dir: "run-no-screen-text", sequence_index: 0, running: true } });
  assert.equal(out.ok, false);
  assert.match(out.reason, /no screen/);
  assert.doesNotMatch(out.reason, /serve address|serve password/);
});
