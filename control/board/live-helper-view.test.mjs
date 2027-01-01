// The live-stream source states the cell's helper_view (and derived screen)
// from cell.start: "none" for a no-screen harness, "screen" for opencode, and
// absent defaults to "screen" (opencode / legacy).

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { readCell } from "./sources/live-stream.mjs";

async function readFixture(root, lines) {
  const campaign = join(root, "1789632137", "local", "p", "m");
  const cell = join(campaign, "variantA", "cell-0000");
  mkdirSync(cell, { recursive: true });
  writeFileSync(join(root, "active-tree.json"), JSON.stringify({ active: "1789632137" }));
  writeFileSync(join(campaign, "manifest.json"), JSON.stringify({ created_at: "2026-09-17T08:02:17Z", schedule: [] }));
  writeFileSync(join(cell, "live.jsonl"), lines.map((l) => JSON.stringify(l)).join("\n") + "\n");
  return readCell({ runsRoot: root, cell: { run_dir: "1789632137/local/p/m", sequence_index: 0 } });
}

test("live-stream carries helper_view 'none' and screen false for a no-screen cell", async () => {
  const root = mkdtempSync(join(tmpdir(), "live-helper-view-"));
  try {
    const out = await readFixture(root, [
      { kind: "cell.start", variant: "a", session_id: "ses_pi", helper_view: "none" },
      { kind: "heartbeat", ts: 1 },
    ]);
    assert.equal(out.ok, true, out.reason);
    assert.equal(out.patch.live.helper_view, "none");
    assert.equal(out.patch.live.screen, false);
    assert.equal(out.patch.live.serve_url, null, "no serve_url is invented");
    assert.equal(out.patch.live.serve_host_port, null);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("live-stream carries helper_view 'screen' and keeps serve fields for opencode", async () => {
  const root = mkdtempSync(join(tmpdir(), "live-helper-view-"));
  try {
    const out = await readFixture(root, [
      {
        kind: "cell.start",
        variant: "a",
        session_id: "ses_op",
        helper_view: "screen",
        serve_host_port: 8123,
        serve_url: "http://127.0.0.1:8123",
      },
      { kind: "heartbeat", ts: 1 },
    ]);
    assert.equal(out.ok, true, out.reason);
    assert.equal(out.patch.live.helper_view, "screen");
    assert.equal(out.patch.live.screen, true);
    assert.equal(out.patch.live.serve_host_port, 8123);
    assert.equal(out.patch.live.serve_url, "http://127.0.0.1:8123");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("live-stream carries helper_view 'text' and screen false for a text-only cell", async () => {
  const root = mkdtempSync(join(tmpdir(), "live-helper-view-"));
  try {
    const out = await readFixture(root, [
      { kind: "cell.start", variant: "a", session_id: "ses_hermes", helper_view: "text" },
      { kind: "heartbeat", ts: 1 },
    ]);
    assert.equal(out.ok, true, out.reason);
    assert.equal(out.patch.live.helper_view, "text");
    assert.equal(out.patch.live.screen, false, "text is not a screen to mirror");
    assert.equal(out.patch.live.serve_url, null, "no serve_url is invented");
    assert.equal(out.patch.live.serve_host_port, null);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("live-stream defaults helper_view to screen for a record without it", async () => {
  const root = mkdtempSync(join(tmpdir(), "live-helper-view-"));
  try {
    const out = await readFixture(root, [
      { kind: "cell.start", variant: "a", session_id: "ses_legacy" },
      { kind: "heartbeat", ts: 1 },
    ]);
    assert.equal(out.ok, true, out.reason);
    assert.equal(out.patch.live.helper_view, "screen");
    assert.equal(out.patch.live.screen, true);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
