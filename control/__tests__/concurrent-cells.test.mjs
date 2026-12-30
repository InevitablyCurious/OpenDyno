// ─────────────────────────────────────────────────────────────────────────────
// LIVE-RUN SET + ONE-CLICK LAUNCH TESTS — the semantics the launcher→ledger
// migration introduced: readRunState reports EVERY live run (per-run
// can_start), the run ledger tracks N slots at once, and /api/run/start
// launches exactly ONE cell per request.
//
// server.mjs listens at import and spawn has no mock seam, so the start
// handler is pinned as SOURCE TEXT — the existing precedent
// (launch-validation.test.mjs:267, launch-argv.test.mjs:15). No cell is
// launched here.
// ─────────────────────────────────────────────────────────────────────────────

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, rmSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  evictRun,
  liveRuns,
  newRunId,
  recordCellEnded,
  registerRun,
  runCount,
} from "../run-ledger.mjs";
import { readRunState } from "../runstate.mjs";

import { HERE } from "./_shared.mjs";

/** A complete ledger record with a fresh run_id; override any field. */
function makeLauncher(overrides = {}) {
  return {
    run_id: newRunId(),
    sequence_index: 0,
    model: "m-a",
    variant: "a",
    kind: "local",
    org: null,
    context: null,
    manifest_arg: null,
    // The test process itself: pidAlive(process.pid) is true, and the tests
    // inject scan: async () => null (a failed scan is indeterminate), so every
    // injected record is live-by-default without a ps-scan seam.
    pid: process.pid,
    started_at: Date.now(),
    log_path: null,
    run_dir: null,
    finished: false,
    terminal_status: null,
    terminal_ok: null,
    ...overrides,
  };
}

/**
 * A run dir on disk plus a launch log naming it (the PROGRESS-path shape
 * runDirOf resolves), with a controlled mtime. Enumeration never reads logs —
 * the mtime is a decoy the ordering test sets AGAINST started_at, so a
 * regression to mtime ordering fails. The log name matches runstate.mjs's
 * newestLog scan pattern /^(off|on)-cell-|^cell-/.
 */
function writeLiveCell(runs, dir, logName, { ageMs = 0 } = {}) {
  mkdirSync(join(runs, dir, "sessions"), { recursive: true });
  const logPath = join(runs, logName);
  writeFileSync(
    logPath,
    `PROGRESS step=worktree-git-init path=${join(runs, dir, "sessions", "cell", "worktree")}\n`,
  );
  const t = new Date(Date.now() - ageMs);
  utimesSync(logPath, t, t);
  return logPath;
}

// ── readRunState: the per-run set ───────────────────────────────────────────

test("RUN STATE: two live runs each block THEMSELVES — can_start is per run, the top level blocks while ANY is live", async () => {
  const root = mkdtempSync(join(tmpdir(), "conc-canstart-"));
  try {
    const runs = join(root, "runs");
    const dirA = "cumulative-m-a";
    const dirB = "cumulative-m-b";
    const logA = writeLiveCell(runs, dirA, "a-cell-a.log");
    const logB = writeLiveCell(runs, dirB, "b-cell-b.log");

    const state = await readRunState({
      runsRoot: runs,
      launchers: [
        makeLauncher({ run_id: "run-alpha", model: "m-a", variant: "a", sequence_index: 7, log_path: logA, run_dir: dirA }),
        makeLauncher({ run_id: "run-beta", model: "m-b", variant: "b", sequence_index: 8, log_path: logB, run_dir: dirB }),
      ],
      scan: async () => null,
      heartbeatProbe: async () => 1000,
    });

    assert.equal(state.runs.length, 2, "both live runs are listed — the set is not a single slot");
    assert.equal(state.live_count, 2);
    assert.deepEqual(
      state.runs.map((r) => r.run_id).sort(),
      ["run-alpha", "run-beta"],
    );
    for (const r of state.runs) {
      assert.equal(r.state, "running");
      assert.equal(r.running, true);
      assert.equal(r.can_start, false, "per-run: a cell in flight cannot be started again");
      assert.match(String(r.blocked_reason), /already in flight/);
      assert.ok(
        String(r.blocked_reason).includes(r.run_dir),
        "the per-run reason names THIS cell's own run_dir, never a global serial rule",
      );
      assert.equal(r.launched_by, "control-plane");
      assert.equal(r.liveness, "live");
      assert.equal(r.heartbeat_age_s, 1);
    }
    // The top-level mirror: blocked while ANY live run exists.
    assert.equal(state.can_start, false, "top level: no start while any cell is live");
    assert.equal(state.running, true);
    assert.equal(state.state, "running");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("RUN STATE: multiple live runs are listed NEWEST-STARTED-AT-FIRST, each keyed by its run_id", async () => {
  const root = mkdtempSync(join(tmpdir(), "conc-multi-"));
  try {
    const runs = join(root, "runs");
    const dirA = "cumulative-m-a";
    const dirB = "cumulative-m-b";
    // A started a minute ago, B just started: the ordering is by started_at,
    // newest first. The log mtimes are set the OTHER way (A's log fresh, B's
    // old) so a regression to mtime ordering would fail.
    const logA = writeLiveCell(runs, dirA, "a-cell-a.log", { ageMs: 0 });
    const logB = writeLiveCell(runs, dirB, "b-cell-b.log", { ageMs: 60_000 });

    const state = await readRunState({
      runsRoot: runs,
      launchers: [
        makeLauncher({ run_id: "run-alpha", model: "m-a", variant: "a", sequence_index: 3, log_path: logA, run_dir: dirA, started_at: Date.now() - 60_000 }),
        makeLauncher({ run_id: "run-beta", model: "m-b", variant: "b", sequence_index: 4, log_path: logB, run_dir: dirB, started_at: Date.now() }),
      ],
      scan: async () => null,
      heartbeatProbe: async () => 1000,
    });

    assert.equal(state.runs.length, 2);
    assert.deepEqual(
      state.runs.map((r) => r.log_name),
      ["b-cell-b.log", "a-cell-a.log"],
      "newest started_at first — the top-level mirror is runs[0]",
    );
    assert.deepEqual(state.runs.map((r) => r.run_id), ["run-beta", "run-alpha"]);
    assert.deepEqual(state.runs.map((r) => r.run_dir), [dirB, dirA], "distinct run dirs, each on its own entry");

    // The per-run entry contract: exactly the keys the board reads.
    assert.deepEqual(Object.keys(state.runs[0]).sort(), [
      "blocked_reason", "can_start", "heartbeat_age_s", "launched_by",
      "liveness", "log_name", "log_path", "log_silent_s", "model", "pid",
      "run_dir", "run_id", "running", "sequence_index", "session_id",
      "started_at", "state", "terminal_ok", "terminal_status", "variant",
    ]);

    // WHICH CELL, not just which run. Every other field is identical across a
    // batch of one model and variant; the index is what an operator selects on.
    assert.deepEqual(state.runs.map((r) => r.sequence_index), [4, 3]);

    // The legacy top-level surface mirrors the NEWEST live run.
    assert.equal(state.log_name, "b-cell-b.log");
    assert.equal(state.run_dir, dirB);
    assert.equal(state.model, "m-b");
    assert.equal(state.pid, process.pid);
    assert.equal(state.live_count, 2);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

// ── the N-slot ledger ───────────────────────────────────────────────────────

// ── the cell's ordinal: the campaign log's own length ───────────────────────

// ── two launches in the same second ──────────────────────────────────────────

// ── the start endpoint: ONE click = ONE run, source-pinned ───────────────────
