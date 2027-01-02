// CELL FEEDS — one event subscription per running cell.
//
// ── WHY NOT ONE FIXED URL ───────────────────────────────────────────────────
//
// Every cell's `opencode serve` now binds its own free host port
// (harness/free_port.py), published as `serve_url` on the cell.start record at
// the head of its live.jsonl. The control plane used to subscribe to one fixed
// `--serve-url` (:8719) for the life of the process. After per-cell ports that
// address had nobody behind it, and the N=4 batch of 2026-09-22 (runs/
// 1790106437) captured no agent-events.jsonl at all: the DATA FEED was empty for
// every cell, including a single-cell run.
//
// So the subscriptions follow the cells. Every tick: each running cell with a
// resolvable serve_url gets a subscription; a cell that stopped running loses
// its own. All of them feed the ONE ring, each frame with the run it came from:
// the sink persists a row to THAT run's agent-events.jsonl. The cells of one run
// share the file; the row's opencode session id is how the per-cell read
// (agent-events.mjs readAgentEvents) separates them.
//
// The ring's `connected` is the union: connected when any cell's feed is. With
// nothing running it is not connected and says so. While a cell IS running,
// `connected` goes false only when a feed actually faulted (its status carries
// a reason): a harness with no serve (Hermes/Pi) and the first seconds before
// serve_url/password are written have no feed yet — that is "no fault yet",
// never a disconnect.

import { readRunState, cellServeUrl, cellServePassword } from "./runstate.mjs";
import { subscribe } from "./events.mjs";

const TICK_MS = 2000;

/** `${run_dir}::${sequence_index}` — the cell's address, composed once. */
function keyOf(run) {
  return `${run.run_dir}::${run.sequence_index}`;
}

/**
 * The reconcile core, dependency-injected so it is testable without sockets.
 *   listRunning()          -> [{run_dir, sequence_index}] running cells
 *   serveUrlFor(run)       -> the cell's serve_url, or null (not published yet)
 *   servePasswordFor(run)  -> the password its serve asks for, or null (not written yet)
 *   subscribeImpl(url, t, password) -> stop(); feeds frames into t.push()
 */
export function createCellFeeds({ ring, listRunning, serveUrlFor, servePasswordFor, subscribeImpl = subscribe }) {
  /** key -> { url, stop, status } */
  const feeds = new Map();
  /** The last running list reconcile() saw; stopAll() states it rather than guessing idle. */
  let lastRunning = [];

  function aggregate(running = lastRunning) {
    const statuses = [...feeds.values()].map((f) => f.status);
    const live = statuses.filter((s) => s.connected);
    if (live.length) {
      ring.connected = true;
      ring.reason = null;
      ring.connected_at = Math.min(...live.map((s) => s.connected_at ?? Date.now()));
      return;
    }
    // Only a real fault (a feed that errored/disconnected; subscribe sets
    // `reason`) flips the ring to disconnected.
    const broken = statuses.find((s) => s.reason);
    if (broken) {
      ring.connected = false;
      ring.connected_at = null;
      ring.reason = broken.reason;
      return;
    }
    if (!running.length) {
      ring.connected = false;
      ring.connected_at = null;
      ring.reason = "no cell is running";
      return;
    }
    // Cells running, feeds absent (no serve yet, or no-serve harness) or not
    // yet connected with no error: nothing is wrong.
    ring.connected = true;
    ring.connected_at = null;
    ring.reason = null;
  }

  async function reconcile() {
    const running = (await listRunning()).filter(
      (r) => typeof r?.run_dir === "string" && r.run_dir && Number.isInteger(r.sequence_index),
    );
    const want = new Set(running.map(keyOf));
    lastRunning = running;

    for (const [key, feed] of feeds) {
      if (!want.has(key)) {
        feed.stop();
        feeds.delete(key);
      }
    }

    for (const run of running) {
      const key = keyOf(run);
      if (feeds.has(key)) continue;
      // Absent until the harness writes cell.start (seconds after launch):
      // retried next tick, never guessed.
      const url = await serveUrlFor(run);
      const password = await servePasswordFor(run);
      if (!url || !password) continue;
      // Each subscription writes its own connection state here, never onto the
      // shared ring — N feeds would otherwise overwrite each other.
      const status = {
        connected: false,
        reason: null,
        connected_at: null,
        push: (raw) => ring.push(raw, run.run_dir),
      };
      const stop = subscribeImpl(`${url}/api/event`, status, password);
      feeds.set(key, { url, stop, status });
    }

    aggregate(running);
  }

  function stopAll() {
    for (const feed of feeds.values()) feed.stop();
    feeds.clear();
    aggregate();
  }

  return { reconcile, stopAll, feeds };
}

/** Wire the reconcile to the real run state and start its timer; returns stop(). */
export function startCellFeeds({ ring, runsRoot }) {
  const cellFeeds = createCellFeeds({
    ring,
    listRunning: async () => {
      const state = await readRunState({ runsRoot });
      return (state?.runs ?? []).filter((r) => r.running === true);
    },
    serveUrlFor: (run) => cellServeUrl(runsRoot, run.run_dir, run.sequence_index),
    servePasswordFor: (run) => cellServePassword(runsRoot, run.run_dir, run.sequence_index),
  });
  let busy = false;
  const tick = async () => {
    if (busy) return;
    busy = true;
    try {
      await cellFeeds.reconcile();
    } catch (err) {
      // A run-state read failure never takes the feeds down; it is stated.
      ring.reason = `cell feed reconcile failed: ${String(err?.message ?? err)}`;
    } finally {
      busy = false;
    }
  };
  void tick();
  const timer = setInterval(() => void tick(), TICK_MS);
  timer.unref?.();
  return () => {
    clearInterval(timer);
    cellFeeds.stopAll();
  };
}
