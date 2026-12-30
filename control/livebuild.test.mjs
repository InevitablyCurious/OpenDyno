// The live-build loop: boots every cell in flight's newest GRADED round, again
// when a newer round is graded, never the working copy; runs side by side have
// their builds side by side; and a build somebody started by hand during a run is
// left alone.

import assert from "node:assert/strict";
import test from "node:test";

import { livebuildTick, MIN_BOOT_GAP_MS } from "./livebuild.mjs";

const cell = (model, startedAt = 1_000) => ({ name: `t1::${model}`, run: "t1", cell: model, cellDir: `/${model}`, startedAt });
const A = cell("a");
const B = cell("b", 2_000);

/** `playing` is the registry: name -> { pid, started_at }. */
function rig({ live = [A], attempts = { "/a": 1, "/b": 1 }, playing = {}, bootOk = true } = {}) {
  const r = { now: 100_000, live, attempts, playing, boots: [], stops: [], bootOk };
  r.deps = {
    now: () => r.now,
    log: () => {},
    liveCells: async () => r.live,
    graded: (dir) => (r.attempts[dir] ? { attempt: r.attempts[dir], tree: `${dir}/checkpoints/tree` } : null),
    playing: (name) => r.playing[name] ?? null,
    stop: async (name) => { r.stops.push(name); delete r.playing[name]; },
    boot: async ({ run, cell: c, retire }) => {
      const name = `${run}::${c}`;
      r.boots.push(name);
      if (!r.bootOk) return { ok: false, code: "boot_failed" };
      r.playing[name] = { pid: name, started_at: new Date(r.now).toISOString() };
      for (const rec of Object.values(r.playing)) if (rec.pid !== name && retire(rec)) delete r.playing[rec.pid];
      return { ok: true, port: 1 };
    },
  };
  return r;
}

test("no cell in flight, or none graded yet: nothing is booted", async () => {
  const none = rig({ live: [] });
  assert.deepEqual(await livebuildTick(none.deps, new Map()), {});
  const young = rig({ attempts: {} });
  assert.deepEqual(await livebuildTick(young.deps, new Map()), { "t1::a": "idle" });
  assert.deepEqual([...none.boots, ...young.boots], []);
});

test("a graded round is booted, then left alone while the model works", async () => {
  const r = rig();
  const memos = new Map();
  assert.deepEqual(await livebuildTick(r.deps, memos), { "t1::a": "booted" });
  r.now += MIN_BOOT_GAP_MS * 10;
  assert.deepEqual(await livebuildTick(r.deps, memos), { "t1::a": "waiting" });
  assert.equal(r.boots.length, 1);
});

test("runs side by side each have their own build up, and a new round of one leaves the other's alone", async () => {
  const r = rig({ live: [B, A] });
  const memos = new Map();
  assert.deepEqual(await livebuildTick(r.deps, memos), { "t1::b": "booted", "t1::a": "booted" });
  assert.deepEqual(Object.keys(r.playing).sort(), ["t1::a", "t1::b"], "the second boot did not take the first one down");
  r.now += MIN_BOOT_GAP_MS + 1;
  r.attempts["/a"] = 2;
  assert.deepEqual(await livebuildTick(r.deps, memos), { "t1::b": "waiting", "t1::a": "booted" });
  assert.deepEqual(r.boots, ["t1::b", "t1::a", "t1::a"]);
  assert.deepEqual(Object.keys(r.playing).sort(), ["t1::a", "t1::b"]);
});

test("a newer graded round is booted, not faster than the gap", async () => {
  const r = rig();
  const memos = new Map();
  await livebuildTick(r.deps, memos);
  r.attempts["/a"] = 2;
  assert.deepEqual(await livebuildTick(r.deps, memos), { "t1::a": "waiting" });
  r.now += MIN_BOOT_GAP_MS + 1;
  assert.deepEqual(await livebuildTick(r.deps, memos), { "t1::a": "booted" });
  assert.equal(memos.get("t1::a").attempt, 2);
});

test("a round that will not boot is not retried until a newer round is graded", async () => {
  const r = rig({ bootOk: false });
  const memos = new Map();
  assert.deepEqual(await livebuildTick(r.deps, memos), { "t1::a": "failed" });
  r.now += MIN_BOOT_GAP_MS * 5;
  assert.deepEqual(await livebuildTick(r.deps, memos), { "t1::a": "waiting" });
  r.attempts["/a"] = 2;
  assert.deepEqual(await livebuildTick(r.deps, memos), { "t1::a": "failed" });
  assert.equal(r.boots.length, 2);
});

test("a stale build from before the run is replaced; one started by hand during it is not", async () => {
  const at = (ms) => new Date(ms).toISOString();
  const r = rig({ playing: { stale: { pid: "stale", started_at: at(500) }, hand: { pid: "hand", started_at: at(50_000) } } });
  assert.deepEqual(await livebuildTick(r.deps, new Map()), { "t1::a": "booted" });
  assert.deepEqual(Object.keys(r.playing).sort(), ["hand", "t1::a"]);
});

test("a build that died is booted again", async () => {
  const r = rig();
  const memos = new Map();
  await livebuildTick(r.deps, memos);
  delete r.playing["t1::a"];
  r.now += MIN_BOOT_GAP_MS + 1;
  assert.deepEqual(await livebuildTick(r.deps, memos), { "t1::a": "booted" });
});

test("when one cell ends, its build is stopped; the other run's and a hand-started one stay", async () => {
  const r = rig({ live: [A, B], playing: { hand: { pid: "hand", started_at: new Date(50_000).toISOString() } } });
  const memos = new Map();
  await livebuildTick(r.deps, memos);
  r.live = [B];
  assert.deepEqual(await livebuildTick(r.deps, memos), { "t1::a": "ended", "t1::b": "waiting" });
  assert.deepEqual(r.stops, ["t1::a"]);
  assert.deepEqual(Object.keys(r.playing).sort(), ["hand", "t1::b"]);
  assert.equal(memos.has("t1::a"), false);
});
