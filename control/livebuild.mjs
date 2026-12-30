// LIVE BUILD — the build the grader judged last, kept running for every cell in
// flight.
//
// The board's LIVE BUILD panel only frames what the play registry says is
// running, so it can sit on a screen and stay current with no click. This loop
// is what keeps the registry current: for each cell in flight it boots the
// newest GRADED round (play.mjs latestGraded: the round's checkpoint, never
// the model's working copy) and boots again when a newer round is graded. The
// operator, 2026-10-28: the working copy mid-edit showed broken triangles and
// pieces the grader never saw — "i need to be able to see what the grader and
// you are seeing".
//
// Runs go side by side, and so do their builds: picking another run on the strip
// finds its game already up. A build somebody started by hand after a run began
// is theirs and stays beside them; one from before is a stale leftover, retired
// when the run's own build answers. A round whose build will not boot is not
// retried until a newer round is graded, so it never spins.

import { join } from "node:path";

import { latestGraded, playName, startPlay, playStatus, stopPlay } from "./play.mjs";
import { cellDirForRun, readRunState } from "./runstate.mjs";

export const LIVEBUILD_TICK_MS = 4_000;
/** Never boot one run's build more often than this, whatever changed. */
export const MIN_BOOT_GAP_MS = 6_000;

/**
 * One look at every cell in flight. `memos` is this loop's own memory: per build
 * name, the graded round it last booted, when, and whether it came up. Returns
 * what it did per name, for the test and the log:
 * "idle" | "waiting" | "booted" | "failed" | "ended".
 */
export async function livebuildTick(deps, memos) {
  const live = await deps.liveCells();
  const names = new Set(live.map((c) => c.name));
  const did = {};
  for (const [name, memo] of [...memos]) {
    if (names.has(name)) continue;
    // The cell ended: the build this loop started goes with it (a build a person
    // started by hand is not ours to stop). The final build stays playable from
    // the run's history.
    if (memo.ok && deps.playing(name)) await deps.stop(name);
    memos.delete(name);
    deps.log(`[livebuild] ${name} ended; its build was stopped`);
    did[name] = "ended";
  }
  for (const cell of live) did[cell.name] = await keepUp(deps, cell, names, memos);
  return did;
}

async function keepUp(deps, cell, names, memos) {
  const graded = deps.graded(cell.cellDir);
  if (!graded) return "idle"; // no round graded yet
  const memo = memos.get(cell.name) ?? { at: 0, attempt: null, ok: false };
  const dead = memo.ok && !deps.playing(cell.name); // we booted it and it is gone
  if (graded.attempt === memo.attempt && !dead) return "waiting";
  const now = deps.now();
  if (memos.has(cell.name) && now - memo.at < MIN_BOOT_GAP_MS) return "waiting";

  memo.at = now;
  memo.attempt = graded.attempt;
  memos.set(cell.name, memo);
  const r = await deps.boot({
    run: cell.run,
    cell: cell.cell,
    retire: (rec) => !names.has(rec.pid) && !(Date.parse(rec.started_at) >= cell.startedAt),
  });
  memo.ok = r?.ok === true;
  deps.log(
    memo.ok
      ? `[livebuild] ${cell.name} round ${graded.attempt} booted on port ${r.port}`
      : `[livebuild] ${cell.name} round ${graded.attempt} did not boot (${r?.code ?? "unknown"}); waiting for the next graded round`,
  );
  return memo.ok ? "booted" : "failed";
}

/** The cells in flight, each with the name its build is played under. */
export async function liveCells(runsRoot) {
  const out = [];
  for (const run of (await readRunState({ runsRoot })).runs ?? []) {
    const cell = await cellDirForRun(runsRoot, run.run_dir, run.sequence_index);
    if (!cell) continue;
    const [root, ...rest] = cell.cellDir.split("/");
    out.push({
      name: playName(root, rest.join("/")),
      run: root,
      cell: rest.join("/"),
      cellDir: join(runsRoot, cell.cellDir),
      startedAt: Number(run.started_at) || 0,
    });
  }
  return out;
}

export function startLivebuildLoop({ benchRoot, runsRoot }) {
  const memos = new Map();
  const deps = {
    now: () => Date.now(),
    log: (msg) => console.log(msg),
    graded: latestGraded,
    playing: (name) => playStatus(benchRoot, name),
    boot: (args) => startPlay({ runsRoot, benchRoot, ...args }),
    stop: (name) => stopPlay(benchRoot, name),
    liveCells: () => liveCells(runsRoot),
  };
  let busy = false;
  setInterval(() => {
    if (busy) return;
    busy = true;
    livebuildTick(deps, memos)
      .catch((err) => console.error(`[livebuild] ${err?.message ?? err}`))
      .finally(() => {
        busy = false;
      });
  }, LIVEBUILD_TICK_MS).unref?.();
}
