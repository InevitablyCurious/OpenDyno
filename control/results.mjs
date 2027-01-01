// RESULTS — one row per run: what it was, how it ended, what it cost, and the
// fingerprint of what it ran on. Nothing here compares two runs or averages them: that
// is the work of whoever ran them (docs/comparing.md).
//
// Everything is read from the run folders each time, so there is no second copy that
// could disagree with them.

import { promises as fs } from "node:fs";
import { join } from "node:path";
import { computeFingerprint } from "./fingerprint.mjs";
import { listCellDirs, listLiveCampaignDirs } from "./tree.mjs";
import { readTail } from "./runstate.mjs";

/**
 * Who served a model, and what it is called there, from the full name a run records:
 * `<provider>/<model>`, where the model's own name may have slashes in it.
 */
export function modelParts(fullName) {
  const full = str(fullName);
  if (!full) return { provider: null, model: null };
  const at = full.indexOf("/");
  return at < 0 ? { provider: null, model: full } : { provider: full.slice(0, at), model: full.slice(at + 1) };
}

/** An archived run (`<name>.<why>-<date>`): someone set it aside on purpose. */
function isArchivedRun(name) {
  return String(name ?? "").includes(".");
}

async function readJsonOrNull(path) {
  try {
    return JSON.parse(await fs.readFile(path, "utf8"));
  } catch {
    return null;
  }
}

async function readJsonlOrEmpty(path) {
  try {
    const text = await fs.readFile(path, "utf8");
    const out = [];
    for (const line of text.split("\n")) {
      const t = line.trim();
      if (!t) continue;
      try {
        out.push(JSON.parse(t));
      } catch {
        // A half-written last line is normal mid-run; skip it.
      }
    }
    return out;
  } catch {
    return [];
  }
}

const int = (v) => (Number.isFinite(Number(v)) ? Number(v) : null);
const str = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);
// int() maps null→0 (Number(null) === 0); a covariate that was NOT measured
// must stay null, never a fabricated 0 — so guard the null before coercing.
const measuredInt = (v) => (v == null ? null : int(v));

/**
 * The gate tally an attempt record carries, or null when it has no total —
 * never a ratio invented from the failures alone.
 */
function gateTotals(r) {
  const g = r?.gate_totals;
  if (!g || typeof g !== "object") return null;
  const total = int(g.total);
  if (!total) return null;
  const passed = int(g.pass);
  const failed = int(g.fail);
  return {
    passed,
    failed,
    error: int(g.error),
    not_run: int(g.not_run),
    total,
  };
}

/**
 * The six contention covariates, flat in each status record's `progress`
 * (written by the harness ProgressVector). VISIBILITY ONLY: they say what
 * conditions the cell was gathered under — they gate nothing, score nothing,
 * and are deliberately NOT fingerprint inputs (a crowded run is the same run).
 * Sticky per field across the attempt fold like every other measurement;
 * null means "not measured" (spend DB unavailable), never a coerced 0.
 */
function contentionOf(p, prev) {
  const c = prev ?? {};
  return {
    http_429_count: measuredInt(p.http_429_count) ?? c.http_429_count ?? null,
    http_402_count: measuredInt(p.http_402_count) ?? c.http_402_count ?? null,
    retry_count: measuredInt(p.retry_count) ?? c.retry_count ?? null,
    upstream_error_count: measuredInt(p.upstream_error_count) ?? c.upstream_error_count ?? null,
    max_request_ms: measuredInt(p.max_request_ms) ?? c.max_request_ms ?? null,
    median_request_ms: measuredInt(p.median_request_ms) ?? c.median_request_ms ?? null,
  };
}

/**
 * Every run on disk, folded by the same rules. Identity from the run's own directory
 * and files, measurement from the status stream, so a crashed one still appears.
 * `includeBackups` reaches the rotated trees under runs/backups (history).
 */
export async function collectCells(runsRoot, { includeBackups = false } = {}) {
  const cells = [];

  // Walks nested campaigns in the live tree (retired trees skipped; rotated
  // trees only when the caller is reading history).
  let entries = [];
  try {
    entries = await listLiveCampaignDirs(runsRoot, { includeBackups });
  } catch {
    return cells;
  }

  for (const ent of entries) {
    if (!isArchivedRun(ent.name)) cells.push(...await readRunCells(runsRoot, ent.relative));
  }
  return cells;
}

/** The runs of one run folder: one, or several in a folder from before one folder per start. */
export async function readRunCells(runsRoot, relative) {
  const cells = [];
  const dir = join(runsRoot, relative);
  const manifest = await readJsonOrNull(join(dir, "manifest.json"));
  if (!manifest) return cells;

  // THE CELLS ARE THE DIRECTORIES. `variant<A|B>/cell-<NNNN>` carries both
  // facts a reader needs — the variant in the container's name, the sequence in
  // the cell's. Enumeration no longer goes through the manifest: its
  // `schedule` is an APPEND LOG of clicks, not an address list, so reading
  // cells through it silently dropped every cell that no longer sat at a slot
  // index (renumbered, orphaned, clicked out of order).
  const cellDirs = await listCellDirs(dir);
  if (!cellDirs.length) return cells;

  const status = await readJsonlOrEmpty(join(dir, "manifest.status.jsonl"));

  // Fold the status stream by sequence_index; the last record carries the outcome.
  const folded = new Map();
  for (const r of status) {
    if (r.type !== undefined && r.type !== "attempt") continue;
    const seq = int(r.sequence_index) ?? 0;
    const p = r.progress ?? {};
    const prev = folded.get(seq) ?? {};
    // Phases = distinct attempt numbers actually recorded.
    const attempts = new Set(prev.attempts ?? []);
    const attemptNo = int(r.attempt);
    if (attemptNo !== null) attempts.add(attemptNo);
    // Failures per attempt: the repair trajectory (27 -> 28 -> 27 -> 26 -> 24).
    // The last record for an attempt wins; an attempt with no gate total is absent.
    const attemptFailed = new Map(prev.attemptFailed ?? []);
    const g = gateTotals(r);
    if (attemptNo !== null && g && Number.isInteger(g.failed)) attemptFailed.set(attemptNo, g.failed);
    folded.set(seq, {
      attempts,
      attemptFailed,
      verdict: str(r.verdict) ?? prev.verdict ?? null,
      turns: int(p.turns) ?? prev.turns ?? null,
      tokens: int(p.total_tokens) ?? int(p.tokens) ?? prev.tokens ?? null,
      problems_before: int(p.problems_before) ?? prev.problems_before ?? null,
      wall_seconds: int(p.wall_seconds) ?? prev.wall_seconds ?? null,
      // Contention covariates: visibility only, never a gate (contentionOf).
      contention: contentionOf(p, prev.contention),
      // Build chunks exist only on attempt 1: keep the first non-empty list.
      build_chunks: (Array.isArray(p.build_chunks) && p.build_chunks.length)
        ? p.build_chunks
        : (prev.build_chunks ?? null),
      // Gates: the last attempt's totals (a cell's correctness is where it ended).
      // Null without a real total rather than a denominator made of observed failures.
      gates: gateTotals(r) ?? prev.gates ?? null,
      terminal_reason: str(r.terminal_reason) ?? prev.terminal_reason ?? null,
    });
  }

  for (const cell of cellDirs) {
    // Variant and sequence are the PATH, read verbatim: the harness names a cell's
    // container `variant<A|B>` and the cell itself `cell-<NNNN>`.
    const variant = cell.variant;
    const seq = cell.seq;
    const cellDir = cell.dir;
    const meas = folded.get(seq) ?? null;

    // What the cell recorded it ran on, at its start (harness/fingerprint.py), and
    // what it noted beside that; null for a cell that recorded nothing.
    const { values: fingerprint, noted } = await readCellFingerprint(cellDir);

    const opening = await readOpening(cellDir);
    const { provider, model } = modelParts(opening.model ?? str(noted?.model));

    // The cell's cost stamp, and with it the void verdict; null for a cell
    // that ended before the stamp existed (pre-standard, not void).
    const cost = await readCellCost(cellDir);
    // A cell with no attempt record may still have RUN: it died before its
    // first graded attempt (e.g. IncompleteBuildError in the build). The
    // harness records how it ended on its own stream (cell.end); read that
    // rather than calling a four-hour cell "not_started".
    const ended = meas ? null : await readCellEnd(cellDir);
    const resumed = await readCellResume(cellDir);

    cells.push({
      run_dir: relative,
      sequence_index: seq,
      model,
      provider,
      steps: opening.steps,
      variant,
      // complete: finished and measured · ended: ran but never finished (stopped,
      // or died — with or without graded rounds; run 1794656683 cell-0001 was
      // stopped after twenty) ·
      // started: began, no end recorded yet · not_started: never began.
      // resumed: started from a dev-loop check-point — never scored.
      state: resumed
        ? "resumed"
        : meas ? "complete" : ended ? "ended" : fingerprint ? "started" : "not_started",
      resumed_from: resumed?.resumed_from ?? null,
      // the void-instrument rule, read off the harness's stamp: a cell that never
      // produced the stamp is pre-standard, and not void.
      void_instrument: cost?.void?.is_void === true,
      // Every attempt the cell actually ran; no cap, so `total` is null (unbounded).
      phases: { done: meas ? meas.attempts.size : 0, total: null },
      verdict: meas?.verdict ?? null,
      turns: meas?.turns ?? null,
      tokens: meas?.tokens ?? null,
      problems_before: meas?.problems_before ?? null,
      wall_seconds: meas?.wall_seconds ?? null,
      // The cell's six contention covariates (null when never measured).
      contention: meas?.contention ?? null,
      gates: meas?.gates ?? null,
      // null means no data, never "every chunk incomplete".
      build_chunks: meas?.build_chunks ?? null,
      // Failed gates per graded attempt, in attempt order ([] = none graded).
      attempt_failures: meas
        ? [...meas.attemptFailed.entries()].sort((a, b) => a[0] - b[0]).map(([, n]) => n)
        : [],
      terminal_reason: meas?.terminal_reason ?? ended?.terminal_reason ?? null,
      // The exception a harness_error ended on (cell.end), when there was one.
      terminal_exception: ended?.terminal_exception ?? null,
      created_at: str(manifest.created_at),
      fingerprint,
      setup: str(noted?.setup),
      // The harness's per-cell cost stamp (scripts/run_cumulative/runner.py):
      // { outcome, phases: { build?, troubleshooting?, total? }, paused_seconds?,
      //   void: { is_void, reason } }. Carried whole — its `void.reason` is the
      // only statement of WHY a cell is void, and its `phases.total` is what
      // the per-fingerprint aggregate averages.
      cost,
    });
  }
  return cells;
}

/**
 * How a cell ended, from the last cell.end on its own live.jsonl
 * (harness/live_stream.py), or null when it recorded no end. The tail is
 * enough: cell.end is the stream's last word.
 */
export async function readCellEnd(cellDir) {
  const tail = await readTail(join(cellDir, "live.jsonl"));
  const lines = tail.split("\n");
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    if (!lines[i].includes('"cell.end"')) continue;
    try {
      const rec = JSON.parse(lines[i]);
      if (rec?.kind !== "cell.end") continue;
      return {
        verdict: str(rec.verdict),
        terminal_reason: str(rec.terminal_reason),
        terminal_exception: str(rec.terminal_exception),
      };
    } catch {
      continue;
    }
  }
  return null;
}

/**
 * A RESUMED cell's own statement (harness: runner `resume_checkpoint`), or null.
 * A resumed cell started from a dev-loop check-point and skipped the work before
 * it, so it is never a measurement: its state is "resumed", which no scoring
 * filter counts.
 */
export async function readCellResume(cellDir) {
  const rec = await readJsonOrNull(join(cellDir, "resume.json"));
  return rec && typeof rec === "object" && rec.measurement === false ? rec : null;
}

/** A cell's record of what it ran on (harness/fingerprint.py), each part or null. */
async function readCellFingerprint(cellDir) {
  const rec = await readJsonOrNull(join(cellDir, "fingerprint.json"));
  const part = (name) => (rec?.[name] && typeof rec[name] === "object" ? rec[name] : null);
  return { values: part("values"), noted: part("noted") };
}

/** How much of a run's live stream is read for its opening; the rest is long. */
const OPENING_BYTES = 256 * 1024;

/**
 * The opening of a run's live stream: the full name of its model (`cell.start`, written
 * before any work) and how many steps its challenge has (`phase.start`).
 */
async function readOpening(cellDir) {
  const out = { model: null, steps: null };
  let head;
  try {
    const handle = await fs.open(join(cellDir, "live.jsonl"), "r");
    try {
      const { bytesRead, buffer } = await handle.read(Buffer.alloc(OPENING_BYTES), 0, OPENING_BYTES, 0);
      head = buffer.subarray(0, bytesRead).toString("utf8");
    } finally {
      await handle.close();
    }
  } catch {
    return out;
  }
  for (const line of head.split("\n")) {
    if (!line.includes('"cell.start"') && !line.includes('"phase.start"')) continue;
    let rec;
    try {
      rec = JSON.parse(line);
    } catch {
      continue; // cut by the end of the head
    }
    if (rec?.kind === "cell.start") out.model ??= str(rec.model);
    if (rec?.kind === "phase.start") out.steps ??= int(rec.phase_total);
    if (out.model && out.steps) break;
  }
  return out;
}

/**
 * The full name of the model a run used, from its own files: `cell.start` leads, even for a
 * run that died before its fingerprint; the fingerprint is the fallback, and null when it
 * left neither (there is no identity to invent).
 */
export async function readCellModel(cellDir) {
  return (await readOpening(cellDir)).model ?? str((await readCellFingerprint(cellDir)).noted?.model);
}

/**
 * A cell's cost stamp (scripts/run_cumulative/runner.py), or null for a cell
 * that produced none. The stamp is the harness's authority on both what the
 * cell cost per phase and whether it measured the model or itself
 * (`void.is_void`) — this module never re-derives either.
 */
export async function readCellCost(cellDir) {
  return readJsonOrNull(join(cellDir, "cost.json"));
}

/** Endings before the last step that are a result all the same, in words. */
const ENDINGS = {
  context_exhausted: "out of context",
  spend_limit: "spend limit reached",
};

/**
 * Why a run's numbers don't count as a result, in words, or null when they do.
 *   resumed      it started from a save, so the work before it is missing
 *   ended early  it was stopped, or it died before its first grade was in
 *   void         the harness lost sight of the run while measuring (cost.json's verdict)
 */
function whyNot(cell) {
  if (cell.state === "resumed") return "it started from a save";
  if (cell.terminal_reason === "stopped") return "it was stopped";
  if (cell.state === "ended" && !(cell.terminal_reason in ENDINGS)) return cell.terminal_exception ?? cell.terminal_reason ?? "it ended early";
  if (cell.state === "started" || cell.state === "not_started") return "it ended without a word";
  if (cell.void_instrument) return cell.cost?.void?.reason ?? "the run could not be measured";
  return null;
}

function fingerprintOf(cell) {
  try {
    return computeFingerprint(cell.fingerprint);
  } catch {
    return null; // nothing recorded, or a record from before the current inputs
  }
}

/** The last step whose newest grade had nothing wrong, or null while there is none. */
function lastStepPassed(byPhase) {
  const passed = Object.entries(byPhase ?? {})
    // A step that passed at once has a troubleshooting record too, with no grades in it.
    .filter(([, p]) => (p.troubleshooting?.grades?.last ?? p.build?.grades?.last)?.failed === 0)
    .map(([index]) => Number(index));
  return passed.length ? Math.max(...passed) : null;
}

const TOKEN_KINDS = ["input_tokens", "output_tokens", "reasoning_tokens", "cache_read_tokens", "cache_write_tokens"];

/** One run as the board and the command line show it. Not measured = null, never 0. */
export function resultOf(cell, { running = false } = {}) {
  const why = running ? null : whyNot(cell);
  const total = cell.cost?.phases?.total ?? null;
  const counted = total ? TOKEN_KINDS.filter((k) => Number.isFinite(total[k])) : [];
  const server = cell.fingerprint?.setup?.server;
  return {
    run: `${cell.run_dir}::${cell.sequence_index}`,
    run_dir: cell.run_dir,
    sequence_index: cell.sequence_index,
    started_at: cell.created_at,
    provider: cell.provider,
    model: cell.model,
    harness: str(cell.fingerprint?.harness),
    // The folder in setups/ whose tools it worked with.
    setup: cell.setup,
    // The server outside the container the tools used, as the person wrote it;
    // null when the tools ran on this computer ("own computer").
    outside_service: server && server !== "own computer" ? server : null,
    running,
    passed: cell.verdict === "PASS",
    terminal_reason: cell.terminal_reason,
    ending: running ? null : ENDINGS[cell.terminal_reason] ?? null,
    why_not: why,
    cost_usd: Number.isFinite(cell.cost?.cost_usd) ? cell.cost.cost_usd : null,
    tokens: counted.length ? counted.reduce((sum, k) => sum + total[k], 0) : null,
    // How often a model was asked: the helpers' calls count, as in the tokens and the cost.
    turns: Number.isFinite(total?.turns) ? total.turns + (total.helpers?.turns ?? 0) : cell.turns,
    context_peak: Number.isFinite(total?.context_peak) ? total.context_peak : null,
    // The clock without the pauses of dev mode.
    seconds: Number.isFinite(cell.cost?.measured_wall_seconds) ? cell.cost.measured_wall_seconds : cell.wall_seconds,
    step: lastStepPassed(cell.cost?.phases?.by_phase),
    steps: cell.steps,
    gates: cell.gates,
    problems: !running && why === null ? cell.problems_before : null,
    fingerprint: fingerprintOf(cell),
  };
}

/** Every run of the live tree, newest first. `live` are the runs going right now (runstate.mjs). */
export async function readResults(runsRoot, { live = [] } = {}) {
  const going = new Set(live.map((r) => `${r.run_dir}::${r.sequence_index}`));
  const rows = (await collectCells(runsRoot))
    .map((cell) => resultOf(cell, { running: going.has(`${cell.run_dir}::${cell.sequence_index}`) }));
  return rows.sort((a, b) => String(b.started_at ?? "").localeCompare(String(a.started_at ?? "")));
}
