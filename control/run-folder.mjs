// RUN FOLDER — one start, one folder: runs/<tree>/<provider>/<model>/run-<n>/. A run
// shares nothing with the one before it, so an older run can never stand in the way
// of a new one, and the same model can run several times at once.

import { promises as fs } from "node:fs";
import { join } from "node:path";
import { ensureTree, segment } from "./tree.mjs";

const RUN = /^run-(\d+)$/;

/** The next free `run-<n>` for this model, made on the spot so that it stays ours. */
export async function newRunFolder(card, runsRoot) {
  const tree = (await ensureTree(runsRoot)).active;
  const home = join(tree, segment(card.provider), segment(card.model, "model"));
  await fs.mkdir(join(runsRoot, home), { recursive: true });
  const taken = (await fs.readdir(join(runsRoot, home))).map((name) => Number(RUN.exec(name)?.[1] ?? 0));
  for (let n = Math.max(0, ...taken) + 1; ; n += 1) {
    const runDir = join(home, `run-${n}`);
    try {
      await fs.mkdir(join(runsRoot, runDir));
      return { tree, run_dir: runDir, dir: join(runsRoot, runDir) };
    } catch (err) {
      if (err?.code !== "EEXIST") throw err; // someone else's start took this number
    }
  }
}
