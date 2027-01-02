// CELL FEEDS — one event subscription per running cell (control/cell-feeds.mjs).
//
// The control plane subscribed to ONE fixed serve URL (:8719) for its whole
// life. Per-cell serve ports (harness/free_port.py) left that address empty, and
// the N=4 batch of 2026-09-22 captured no agent events for any cell. These pin
// that subscriptions follow the running cells, one each, on each cell's own URL.

import { test } from "node:test";
import assert from "node:assert/strict";
import { createCellFeeds } from "../cell-feeds.mjs";

function harness(initial) {
  let running = initial;
  const urls = new Map(); // key -> url
  const opened = [];
  const stopped = [];
  const ring = { pushed: [], push(raw, runDir) { this.pushed.push([raw, runDir]); }, connected: false, reason: null, connected_at: null };
  const passwords = new Map(); // key -> password; absent: "pw-<key>"
  const feeds = createCellFeeds({
    ring,
    listRunning: async () => running,
    serveUrlFor: async (r) => urls.get(`${r.run_dir}::${r.sequence_index}`) ?? null,
    servePasswordFor: async (r) => {
      const key = `${r.run_dir}::${r.sequence_index}`;
      return passwords.has(key) ? passwords.get(key) : `pw-${key}`;
    },
    subscribeImpl: (url, status, password) => {
      opened.push({ url, status, password });
      return () => stopped.push(url);
    },
  });
  return {
    ring, feeds, opened, stopped, urls, passwords,
    setRunning(next) { running = next; },
  };
}

const A = { run_dir: "r/x", sequence_index: 0, running: true };
const B = { run_dir: "r/x", sequence_index: 1, running: true };

test("one subscription per running cell, on that cell's own serve URL", async () => {
  const h = harness([A, B]);
  h.urls.set("r/x::0", "http://127.0.0.1:57734");
  h.urls.set("r/x::1", "http://127.0.0.1:57741");
  await h.feeds.reconcile();
  assert.deepEqual(h.opened.map((o) => o.url).sort(), [
    "http://127.0.0.1:57734/api/event",
    "http://127.0.0.1:57741/api/event",
  ]);
  // Every cell's serve asks for a password of its own.
  assert.deepEqual(h.opened.map((o) => o.password).sort(), ["pw-r/x::0", "pw-r/x::1"]);
  await h.feeds.reconcile();
  assert.equal(h.opened.length, 2, "a cell already followed is not re-subscribed");
});

test("a cell whose serve_url is not published yet is retried, never guessed", async () => {
  const h = harness([A]);
  await h.feeds.reconcile();
  assert.equal(h.opened.length, 0);
  h.urls.set("r/x::0", "http://127.0.0.1:57734");
  await h.feeds.reconcile();
  assert.equal(h.opened.length, 1);
});

test("a running cell whose serve_url is not published yet is connected — never 'no cell is running'", async () => {
  const h = harness([A]);
  await h.feeds.reconcile();
  assert.equal(h.opened.length, 0);
  assert.equal(h.ring.connected, true, "the pre-serve window is no fault");
  assert.equal(h.ring.reason, null);

  h.setRunning([]);
  await h.feeds.reconcile();
  assert.equal(h.ring.connected, false);
  assert.equal(h.ring.reason, "no cell is running");
});

test("a cell whose password is not written yet is retried, never asked without one", async () => {
  const h = harness([A]);
  h.urls.set("r/x::0", "http://127.0.0.1:57734");
  h.passwords.set("r/x::0", null);
  await h.feeds.reconcile();
  assert.equal(h.opened.length, 0);
  h.passwords.set("r/x::0", "late");
  await h.feeds.reconcile();
  assert.deepEqual(h.opened.map((o) => o.password), ["late"]);
});

test("a cell that stops running loses its subscription", async () => {
  const h = harness([A, B]);
  h.urls.set("r/x::0", "http://a");
  h.urls.set("r/x::1", "http://b");
  await h.feeds.reconcile();
  h.setRunning([B]);
  await h.feeds.reconcile();
  assert.deepEqual(h.stopped, ["http://a/api/event"]);
  assert.equal(h.feeds.feeds.size, 1);
});

test("an unaddressable run is skipped", async () => {
  const h = harness([{ run_dir: null, sequence_index: 0 }, { run_dir: "r/x", sequence_index: null }]);
  await h.feeds.reconcile();
  assert.equal(h.opened.length, 0);
});

test("every cell's frames land in the one ring", async () => {
  const h = harness([A, B]);
  h.urls.set("r/x::0", "http://a");
  h.urls.set("r/x::1", "http://b");
  await h.feeds.reconcile();
  h.opened[0].status.push({ type: "x", n: 1 });
  h.opened[1].status.push({ type: "x", n: 2 });
  assert.deepEqual(h.ring.pushed.map(([f]) => f.n), [1, 2]);
});

test("the ring is connected while ANY cell's feed is, and says why when none is", async () => {
  const h = harness([A, B]);
  h.urls.set("r/x::0", "http://a");
  h.urls.set("r/x::1", "http://b");
  await h.feeds.reconcile();
  // Feeds opened but not yet connected, no error: nothing is wrong.
  assert.equal(h.ring.connected, true);
  assert.equal(h.ring.reason, null);

  h.opened[1].status.connected = true;
  h.opened[1].status.connected_at = 5;
  await h.feeds.reconcile();
  assert.equal(h.ring.connected, true);
  assert.equal(h.ring.reason, null);

  // A real fault (disconnect/error set on the feed) is surfaced.
  h.opened[1].status.connected = false;
  h.opened[1].status.reason = "event feed disconnected: stream ended";
  await h.feeds.reconcile();
  assert.equal(h.ring.connected, false);
  assert.equal(h.ring.reason, "event feed disconnected: stream ended");

  h.setRunning([]);
  await h.feeds.reconcile();
  assert.equal(h.ring.connected, false);
  assert.equal(h.ring.reason, "no cell is running");
});

test("a running no-serve cell is connected, not a false disconnect", async () => {
  // Hermes/Pi harnesses never publish an opencode serve: no feed is ever opened.
  const h = harness([A]);
  await h.feeds.reconcile();
  assert.equal(h.opened.length, 0);
  assert.equal(h.ring.connected, true);
  assert.equal(h.ring.reason, null);

  // An actual subscription error still flips the ring to disconnected.
  const ring = { pushed: [], push(raw, runDir) { this.pushed.push([raw, runDir]); }, connected: false, reason: null, connected_at: null };
  const faulty = createCellFeeds({
    ring,
    listRunning: async () => [A],
    serveUrlFor: async () => "http://127.0.0.1:57734",
    servePasswordFor: async () => "pw",
    subscribeImpl: (url, status) => {
      status.connected = false;
      status.reason = "event feed disconnected: HTTP 503";
      return () => {};
    },
  });
  await faulty.reconcile();
  assert.equal(ring.connected, false);
  assert.equal(ring.reason, "event feed disconnected: HTTP 503");
});

test("a frame is handed on with the run it came from", async () => {
  const C = { run_dir: "r/other-model", sequence_index: 0, running: true };
  const h = harness([A, C]);
  h.urls.set("r/x::0", "http://a");
  h.urls.set("r/other-model::0", "http://c");
  await h.feeds.reconcile();
  for (const o of h.opened) o.status.push(`from ${o.url}`);
  assert.deepEqual(h.ring.pushed, [["from http://a/api/event", "r/x"], ["from http://c/api/event", "r/other-model"]]);
});

