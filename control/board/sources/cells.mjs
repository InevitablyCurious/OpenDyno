// SOURCE: cells — one record per cell of the current batch, for the board's
// cell strip.
//
// ── WHY THIS IS ITS OWN SOURCE ──────────────────────────────────────────────
//
// `run-log` parses ONE log — the newest — into the scalar `run.*` fields the
// board has always shown. That was right while exactly one cell could be live.
// With N concurrent cells of the SAME model and variant, every distinguishing
// field on a run record is identical: same model, same variant, same run_dir. What
// separates them is the sequence index, how far each has got, and whether each
// is still healthy — and nothing was reading that per cell.
//
// So this source answers one question: what are all the cells of this batch,
// and what is each one doing? It parses each live cell's own log, and folds in
// the batch record (control/batch.mjs) so a finished cell carries its problem
// count and a void one carries its reason.
//
// ── THE STRIP IS NAVIGATION, THE BATCH PANEL IS THE PICK ────────────────────
//
// `panels/batch.js` renders the operator's FLOOR SELECTION — the median, the
// pick buttons, the fingerprint verdict. This is not that. This is how an
// operator moves between the runs of a batch to look at one, including a void
// one, whose whole value is showing why it died. The median marker travels
// here so the two surfaces cannot disagree about which run is representative.

import { join } from "node:path";
import { readTail, parseJsonl, cellLiveStreamPath } from "./_runtime.mjs";
import { treeCells } from "../lib/tree-cells.mjs";
import { countChunkPrompts } from "../../challenges.mjs";

export const id = "cells";
export const fields = ["cells"];
export function describe() {
  return "one record per cell of the current batch — phase, turns, outcome, health";
}

/** "initial-chunk-3" -> 3. Only build chunks; a feedback phase is not one. */
function chunkOf(phase) {
  const m = /^initial-chunk-(\d+)$/.exec(phase ?? "");
  return m ? Number(m[1]) : null;
}

/**
 * The last phase and the scoring-turn total from one cell's own log.
 *
 * Deliberately a SMALL read: the strip shows where a cell is, not everything
 * about it. Every PROGRESS line is emitted twice (structured and bare), so
 * turns are kept per phase and counted once — the same rule run-log follows,
 * because two sources disagreeing about a cell's turn count would be worse
 * than neither showing it.
 */
async function readCellLog(path, runsRoot, cell) {
  let text = "";
  try {
    text = path ? await readTail(path) : "";
  } catch {
    text = "";
  }
  // Turns from the drive lines, one count per phase (each line is logged twice).
  const byPhase = new Map();
  for (const line of text.split("\n")) {
    if (!line.includes("PROGRESS") || !line.includes("step=serve-drive-end")) continue;
    const kv = {};
    for (const m of line.matchAll(/(\w+)=([^\s]+)/g)) kv[m[1]] = m[2];
    if (kv.turns && kv.phase) byPhase.set(kv.phase, Number(kv.turns));
  }
  let turns = null;
  for (const n of byPhase.values()) {
    if (Number.isFinite(n)) turns = (turns ?? 0) + n;
  }
  // The phase as the producer states it (phase.start in the cell's own
  // live.jsonl) — the same answer the phase spine reads. A launch log's
  // `phase=` means a GATE phase on grading lines ("frontend"), which the
  // card showed as where the build had got to.
  let phase = null;
  const stream = await cellLiveStreamPath(runsRoot, cell);
  if (stream) {
    for (const r of parseJsonl(await readTail(stream))) {
      if (r?.kind === "phase.start" && typeof r.phase === "string") phase = r.phase;
    }
  }
  return { phase, chunk: chunkOf(phase), turns };
}

/**
 * Seconds since a start stamp, or null when there is nothing to measure.
 *
 * The ledger records `started_at` as epoch MILLISECONDS (a number), not an
 * ISO string — `Date.parse` on it returns NaN, which showed every live card
 * with no elapsed time at all. Both forms are accepted so neither a ledger
 * record nor a manifest timestamp silently reads as unmeasured.
 */
function elapsed(startedAt) {
  if (startedAt === null || startedAt === undefined) return null;
  const t = typeof startedAt === "number" ? startedAt : Date.parse(startedAt);
  if (!Number.isFinite(t) || t <= 0) return null;
  return Math.max(0, Math.round((Date.now() - t) / 1000));
}

/** The strip's one-line death reason: "ended — <reason>", or bare "ended". */
function endedText(rec) {
  const r = rec?.ended?.reason;
  return r ? `ended — ${r}` : "ended";
}

export async function read(ctx) {
  // The strip is not a liveness indicator — it is how an operator moves between
  // runs, and that is most useful once some have FINISHED and there is something
  // to compare. So the ended ones are listed too (treeCells).
  const { runDir, cells } = await treeCells(ctx.runsRoot);
  const total = await countChunkPrompts(
    process.env.BENCH_TASK_DIR || join(ctx.benchRoot, "task", "backgammon"),
  );

  const list = [];
  for (const { run_dir, sequence_index, live, ended, verdict } of cells) {
    const rec = live ?? ended;
    // The cell's own launch log: the per-cell sources read it by this path.
    const log_path = rec?.log_path ?? null;
    const log = await readCellLog(log_path, ctx.runsRoot, { run_dir, sequence_index });
    const shared = {
      sequence_index,
      run_id: rec?.run_id ?? null,
      run_dir,
      log_path,
      terminal_status: rec?.terminal_status ?? null,
      elapsed_s: rec ? elapsed(rec.started_at) : null,
      phase: log.phase,
      chunk: { current: log.chunk, total },
      turns: log.turns,
      // From the batch record when it has one: the verdict, never re-derived.
      problems: verdict?.problem_count ?? null,
    };
    list.push(
      live
        ? {
            ...shared,
            session_id: live.session_id ?? null,
            model: live.model ?? null,
            variant: live.variant ?? null,
            liveness: live.liveness ?? null,
            running: live.running === true,
            state: live.state ?? null,
            heartbeat_age_s: live.heartbeat_age_s ?? null,
            scored: verdict?.scored ?? null,
            void_reason: verdict?.void_reason ?? null,
          }
        : {
            // An ENDED cell is still worth opening: a void one is where an operator
            // finds out why it died. The verdict comes from the batch, the death from
            // its launch record, whose reason wins over a batch void reason. A cell
            // that ended WITHOUT scoring is void; a scored one is not, however it
            // exited. Anything neither holds is null rather than guessed.
            ...shared,
            session_id: null,
            model: ended?.model ?? null,
            variant: ended?.variant ?? "a",
            liveness: "ended",
            running: false,
            state: "complete",
            heartbeat_age_s: null,
            scored: verdict?.scored === true ? true : verdict?.scored === false || ended ? false : null,
            void_reason: verdict?.scored === true ? null : ended ? endedText(ended) : (verdict?.void_reason ?? null),
          },
    );
  }

  list.sort((a, b) => (a.sequence_index ?? 0) - (b.sequence_index ?? 0));

  return {
    ok: true,
    provenance: runDir ? { run_dir: runDir } : null,
    patch: {
      cells: {
        run_dir: runDir,
        list,
        counts: {
          total: list.length,
          live: list.filter((c) => c.running).length,
          scored: list.filter((c) => c.scored === true).length,
          void: list.filter((c) => c.scored === false).length,
        },
      },
    },
  };
}
