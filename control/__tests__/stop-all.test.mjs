// STOP A CONCURRENT BATCH — lib/lifecycle.mjs planStop.
//
// stopRun() refused whenever more than one run was live, so the board's STOP
// and RESET could not stop an N-cell batch at all (2026-09-23: 8 cells were
// cancelled by hand). And N cells of one campaign share one manifest path, so
// a run_dir-scoped scan finds every sibling: stopping cell by cell signalled
// each harness N times, and a second SIGINT can interrupt the teardown the
// first began. The plan signals each harness exactly once.

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { dockerNamesForRun, planStop, stopTarget } from "../lib/lifecycle.mjs";

const run = (seq, over = {}) => ({ run_id: null, pid: null, run_dir: "r/camp", sequence_index: seq, ...over });

test("eight cells of one campaign, no pids known: one scan, each harness once", async () => {
  let scans = 0;
  const procs = Array.from({ length: 8 }, (_, i) => ({ pid: 100 + i, pgid: 100 + i, cmd: "run_cumulative.py" }));
  const { targets } = await planStop(Array.from({ length: 8 }, (_, i) => run(i)), {
    ledger: () => null,
    alive: () => false,
    scan: async () => { scans += 1; return { bound: procs, other: [] }; },
  });
  assert.equal(scans, 1, "one scan per run dir, not per cell");
  assert.deepEqual(targets.map((t) => t.pid).sort(), procs.map((p) => p.pid));
});

test("ledger pids that are alive are used as is, and never doubled by a scan", async () => {
  const { targets } = await planStop([run(0, { run_id: "a" }), run(1, { run_id: "b" })], {
    ledger: (id) => ({ a: { pid: 10 }, b: { pid: 11 } })[id],
    alive: () => true,
    scan: async () => { throw new Error("no scan needed"); },
  });
  assert.deepEqual(targets, [{ pid: 10, pgid: 10, own: true }, { pid: 11, pgid: 11, own: true }]);
});

test("a harness that names no run dir is signalled only when it is the sole live run", async () => {
  const scan = async () => ({ bound: [], other: [{ pid: 7, pgid: 7 }] });
  const sole = await planStop([run(0, { run_dir: null })], { ledger: () => null, alive: () => false, scan });
  assert.deepEqual(sole.targets.map((t) => t.pid), [7]);
  const two = await planStop([run(0, { run_dir: null }), run(1, { run_dir: null })], { ledger: () => null, alive: () => false, scan });
  assert.deepEqual(two.targets, [], "an unattributable process is left alone, not guessed");
});

test("a failed scan is reported, not read as an empty machine", async () => {
  const out = await planStop([run(0)], { ledger: () => null, alive: () => false, scan: async () => null });
  assert.equal(out.scanFailed, true);
  assert.deepEqual(out.targets, []);
});

test("a stop is about one run: the one named, or the only one there is", () => {
  const a = run(0, { run_dir: "t/model-a" });
  const b = run(0, { run_dir: "t/model-b" });
  assert.equal(stopTarget([a, b], "t/model-b::0").run, b, "same sequence index, another model");
  assert.equal(stopTarget([a]).run, a, "one run needs no name");
  // The board's STOP took every run there was; nobody asked for that.
  assert.equal(stopTarget([a, b]).code, "which_run");
  assert.match(stopTarget([a, b]).reason, /2 runs are going: name the one to stop .*t\/model-a::0 \| t\/model-b::0/);
  assert.equal(stopTarget([a], "t/model-b::0").code, "run_not_live", "a named run that has ended is never swapped for another");
  assert.equal(stopTarget([a, b], "t/model-b").run, b, "the folder alone names it, without ::0");
  assert.match(stopTarget([a], "t/model-b").reason, /no run called t\/model-b is going.*t\/model-a::0/);
  assert.equal(stopTarget([a, run(1, { run_dir: "t/model-a" })], "t/model-a").code, "run_not_live", "two in one folder: no guess");
  assert.equal(stopTarget([], null).code, "no_run_in_flight");
});

test("stopping one of three signals that one harness and no other", async () => {
  const ids = { a: { pid: 10 }, b: { pid: 11 }, c: { pid: 12 } };
  const runs = Object.keys(ids).map((k) => run(0, { run_id: k, run_dir: `t/model-${k}` }));
  const { targets } = await planStop([stopTarget(runs, "t/model-b::0").run], {
    ledger: (id) => ids[id],
    alive: () => true,
    scan: async () => { throw new Error("no scan needed"); },
  });
  assert.deepEqual(targets, [{ pid: 11, pgid: 11, own: true }]);
});

test("a stop removes what the run itself started, never what its log says about another run", async () => {
  // 2026-12-30: the second of two runs was stopped, and the first lost its way out.
  const log = join(mkdtempSync(join(tmpdir(), "stop-")), "run.log");
  writeFileSync(log, `INFO harness.orphan_sweep orphan sweep skip name=bench-cell-cumulative-0000-a-m-2581c946a37b reason=owner_unresolvable
INFO harness.orphan_sweep orphan sweep skip name=bench-egress-876cc1bf2830 reason=owner_unresolvable
INFO run_cumulative PROGRESS step=cell-isolation container=bench-cell-cumulative-0000-a-m-847bc4bceb5f
INFO run_cumulative PROGRESS egress-sidecar start name=bench-egress-576bf7417e86 image=opendyno-box:v1
INFO run_cumulative PROGRESS egress-sidecar ready name=bench-egress-576bf7417e86 networks=bench-internal,bench-net
`);
  assert.deepEqual(await dockerNamesForRun(log), { identity: "847bc4bceb5f", sidecars: ["bench-egress-576bf7417e86"] });
});
