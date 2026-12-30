// Every cell the run state names, once, by its ADDRESS: run folder + sequence
// index. Runs of several models go side by side, each in a folder of its own,
// and every one of them has a cell 0: told apart by the index alone, a run that
// had ended disappeared behind the ones still going.

import { join } from "node:path";

import { statOrNull } from "../../lib/fs.mjs";
import { readRunCells, resultOf } from "../../results.mjs";
import { readRunState } from "../../runstate.mjs";
import { listLiveCampaignDirs } from "../../tree.mjs";

/**
 * `cells` are the live ones first, then those that ended. Each carries what is on
 * record of it, or null: `live` (readRunState's run), `ended` (its durable launch
 * record, with the reason it died) and `verdict` (its result, results.mjs).
 * `runDir` is the newest live run's folder, or with nothing live the newest one
 * there is: a finished run stays on the strip.
 */
export async function treeCells(runsRoot, state = null) {
  state ??= await readRunState({ runsRoot });
  const live = Array.isArray(state?.runs) ? state.runs : [];
  const ended = (Array.isArray(state?.ended) ? state.ended : []).filter((e) => Number.isFinite(e?.sequence_index));

  let runDir = live[0]?.run_dir ?? state?.run_dir ?? null;
  if (!runDir) {
    try {
      // Newest run in the live tree; archived ones are already excluded.
      const runs = await Promise.all((await listLiveCampaignDirs(runsRoot)).map(async (r) => ({
        dir: r.relative,
        at: (await statOrNull(join(r.dir, "manifest.json")))?.mtimeMs ?? 0,
      })));
      runDir = runs.sort((a, b) => b.at - a.at)[0]?.dir ?? null;
    } catch {
      runDir = null;
    }
  }

  const address = (dir, idx) => `${dir}::${idx}`;
  const verdicts = new Map();
  for (const dir of new Set([runDir, ...[...live, ...ended].map((r) => r.run_dir)].filter(Boolean))) {
    for (const cell of await readRunCells(runsRoot, dir)) {
      const r = resultOf(cell);
      verdicts.set(address(dir, r.sequence_index), { dir, r });
    }
  }
  const deaths = new Map(ended.map((e) => [address(e.run_dir ?? runDir, e.sequence_index), e]));

  const cells = new Map();
  const add = (run_dir, sequence_index, run) => {
    const key = address(run_dir, sequence_index);
    if (cells.has(key)) return;
    cells.set(key, {
      run_dir,
      sequence_index,
      live: run,
      ended: run ? null : deaths.get(key) ?? null,
      verdict: verdicts.get(key)?.r ?? null,
    });
  };
  for (const r of live) add(r.run_dir ?? null, r.sequence_index ?? null, r);
  for (const { dir, r } of verdicts.values()) add(dir, r.sequence_index, null);
  for (const e of ended) add(e.run_dir ?? runDir, e.sequence_index, null);
  return { runDir, cells: [...cells.values()] };
}
