// SOURCE: live-stream — ONE CELL's live.jsonl, the benchmark's one
// during-the-run surface (docs/live-stream.md), at the cell's own directory
// (cellLiveStreamPath). Per cell (readCell): built for every cell of the strip. Other
// sources read files written when something ends; this is what makes the gate
// wall and the learning panel move during a run.
//
// The benchmark owns the core kinds; backends own their `ext` namespaces, which
// are grouped, counted and kept newest-few but never interpreted. No
// backend-specific logic lives here.

import { int, str } from "../contract.mjs";
import { dirname } from "node:path";
import { readFile } from "node:fs/promises";
import { readTail, parseJsonl, cellLiveStreamPath, readAttemptGateResults } from "./_runtime.mjs";

export const id = "live-stream";
export const fields = ["live", "run.phase", "run.chunk"];
export function describe() {
  return "during-the-run event stream — session id, per-gate verdicts, backend telemetry";
}

/** Newest few per namespace; the file is the archive. */
const EXT_KEEP = 12;
/** Tail bound: the newest records are the live ones. */
const TAIL_BYTES = 512 * 1024;

/**
 * The cell's own milestones, read from the WHOLE file too: the 512KB tail
 * holds about five graded rounds of a gameplay run (240 gate.result rows a
 * round), so a long run's earlier rounds and phases fell out of it. Run
 * 1794656683 cell-0001 (2.2MB, 20 rounds) showed five rounds from round 5 on
 * — the count stopped moving, and the BUILD card, which refetched the
 * model's prompt when that count changed, froze for fifteen rounds (the
 * operator, 2026-11-16). These rows are small; the bulky gate.result stays
 * tail-only.
 */
const WHOLE_KINDS = ['"attempt.end"', '"phase.start"', '"cell.start"', '"cell.end"'];
const WHOLE_KIND_SET = new Set(["attempt.end", "phase.start", "cell.start", "cell.end"]);

/** Every record of `markers`' kinds from the whole file; [] when unreadable. */
async function readWholeKinds(path, markers) {
  let text;
  try {
    text = await readFile(path, "utf8");
  } catch {
    return [];
  }
  const out = [];
  for (const line of text.split("\n")) {
    if (!markers.some((w) => line.includes(w))) continue;
    try {
      const r = JSON.parse(line);
      if (r && typeof r === "object") out.push(r);
    } catch {
      // a half-flushed last line is normal on a growing stream
    }
  }
  return out;
}

/** "initial-chunk-3" -> 3; any other phase (a repair round) has no chunk -> null. */
function chunkOf(phase) {
  const m = /^initial-chunk-(\d+)$/.exec(phase ?? "");
  return m ? Number(m[1]) : null;
}

// ── TOKEN PROGRESS ─────────────────────────────────────────────────────────
// The board's only cumulative token axis for a LIVING cell. It is folded from
// the WHOLE live.jsonl (not the live tail): turn.tokens marks spend as it
// happens, and the early turns of a long run sit far outside a tail read.
//
// The axis is the sum of `delta` (the harness's increment since the previous
// completed turn of the same session), NEVER its session-scoped `cumulative`:
// a new session resets that counter, so summing it would double-count, while
// the deltas are monotonic per session and additive across sessions.

/** A zeroed token accumulator — the exact five + their total. */
export async function readCell(ctx) {
  const path = await cellLiveStreamPath(ctx.runsRoot, ctx.cell);
  const raw = path ? await readTail(path, TAIL_BYTES) : "";
  if (!raw) {
    return {
      ok: false,
      // Not an error: nothing written yet, or a run from before the stream existed.
      reason: "no live.jsonl yet — written from cell start (older runs have none)",
    };
  }

  const recs = parseJsonl(raw);
  if (!recs.length) return { ok: false, reason: "live.jsonl present but held no parseable records" };

  // ── CORE: the harness's own account ──
  let sessionId = null;
  let cellSeq = null;
  let variant = null;
  // The cell's own serve endpoint, as the producer stated it on cell.start
  // (null on older streams).
  let serveHostPort = null;
  let serveUrl = null;
  // How the cell can be watched (cell.start helper_view): "screen" for an
  // opencode serve, "text" for a text/rows harness (Hermes, not a screen
  // mirror), "none" for a harness with no screen and no opencode serve.
  // Absent defaults to "screen" (opencode / legacy).
  let helperView = null;
  let attempt = null;
  // The phase as the producer states it (phase.start); the regex-parsed
  // run.phase lags a whole grading pass.
  let phase = null;
  const phaseLog = [];
  const gates = new Map(); // gate id -> newest verdict, per the LAST attempt seen
  const attempts = new Map(); // attempt -> {verdict, failed, ts}
  let ended = null; // the producer's cell.end: how the cell stopped
  const byNs = new Map();
  let backends = new Map();

  // One gate verdict into the fold: the newest verdict (the square's colour) and
  // the trajectory — the earliest passing attempt and whether any attempt failed.
  function foldGate(gid, a, status, phase, ts) {
    if (a !== null) attempt = Math.max(attempt ?? 0, a);
    const prev = gates.get(gid) ?? {
      id: gid,
      status: null,
      phase: null,
      attempt: null,
      ts: null,
      first_pass_attempt: null,
      ever_failed: false,
    };
    // Newest by attempt, then ts (never rely on file order).
    const newer =
      prev.attempt === null ||
      (a !== null && a > prev.attempt) ||
      (a === prev.attempt && (ts ?? 0) >= (prev.ts ?? 0));
    if (newer) {
      prev.status = status;
      prev.phase = phase ?? prev.phase;
      prev.attempt = a ?? prev.attempt;
      prev.ts = ts ?? prev.ts;
    }
    if (status === "pass" && a !== null) {
      prev.first_pass_attempt =
        prev.first_pass_attempt === null ? a : Math.min(prev.first_pass_attempt, a);
    }
    if (status === "fail") prev.ever_failed = true;
    gates.set(gid, prev);
  }

  // Every graded attempt from its report first: the tail below loses earlier
  // attempts' gate.result rows as the next round writes (readAttemptGateResults).
  for (const row of await readAttemptGateResults(dirname(path))) {
    foldGate(row.id, row.attempt, row.status, row.phase, null);
  }

  // Milestones from the whole file first, then the tail's other rows (its own
  // milestones are dropped — the whole-file read already holds them).
  const milestones = (await readWholeKinds(path, WHOLE_KINDS)).filter((r) =>
    WHOLE_KIND_SET.has(str(r.kind)),
  );
  const folded = [...milestones, ...recs.filter((r) => !WHOLE_KIND_SET.has(str(r?.kind)))];

  for (const r of folded) {
    if (!r || typeof r !== "object") continue;
    const kind = str(r.kind);

    // The join key; the newest wins, so a multi-cell run names the running cell.
    const sid = str(r.session_id);
    if (sid) sessionId = sid;
    if (int(r.cell_seq) !== null) cellSeq = int(r.cell_seq);

    if (kind === "cell.start") {
      variant = str(r.variant) ?? variant;
      serveHostPort = int(r.serve_host_port) ?? serveHostPort;
      serveUrl = str(r.serve_url) ?? serveUrl;
      helperView = str(r.helper_view) ?? helperView;
      continue;
    }
    if (kind === "cell.end") {
      ended = { verdict: str(r.verdict), terminal_reason: str(r.terminal_reason), ts: int(r.ts) };
      continue;
    }
    if (kind === "gate.result") {
      const gid = str(r.id);
      if (!gid) continue;
      // The runner re-grades the whole suite every attempt; foldGate keeps the
      // newest verdict and the trajectory (keeping only the newest drew a "2" on
      // every gate that had passed first try).
      foldGate(gid, int(r.attempt), str(r.status), str(r.phase), int(r.ts));
      continue;
    }
    if (kind === "phase.start") {
      const ph = str(r.phase);
      if (!ph) continue;
      const ts = int(r.ts);
      // Newest by timestamp, not file order.
      if (phase === null || (ts ?? 0) >= (phase.ts ?? 0)) phase = { phase: ph, ts };
      phaseLog.push({ phase: ph, ts });
      continue;
    }
    if (kind === "attempt.end") {
      const a = int(r.attempt);
      if (a !== null) {
        attempts.set(a, {
          attempt: a,
          verdict: str(r.verdict),
          failed: int(r.failed),
          ts: int(r.ts),
          // Player order: the stage this round reached; null on older streams.
          stage: int(r.stage),
          stage_name: str(r.stage_name),
          withheld: int(r.withheld),
          told: int(r.told),
          unevaluated: int(r.unevaluated),
          // Carried verbatim (null | {reason, evidence, gates}); absence means healthy.
          render_blocked: r.render_blocked ?? null,
        });
      }
      continue;
    }
    if (kind === "backend") {
      const ns = str(r.ns);
      if (ns) backends.set(ns, { ns, name: str(r.name), version: str(r.version) });
      continue;
    }
    if (kind === "ext") {
      // Opaque by contract: grouped and counted, never interpreted.
      const ns = str(r.ns) ?? "(unnamed)";
      if (!byNs.has(ns)) byNs.set(ns, { ns, count: 0, last_ts: null, types: new Map(), recent: [] });
      const slot = byNs.get(ns);
      slot.count += 1;
      slot.last_ts = int(r.ts) ?? slot.last_ts;
      const t = str(r.type) ?? "(untyped)";
      slot.types.set(t, (slot.types.get(t) ?? 0) + 1);
      slot.recent.push({ type: t, ts: int(r.ts), data: r.data ?? null });
      if (slot.recent.length > EXT_KEEP) slot.recent.shift();
    }
  }

  const gateList = [...gates.values()];
  const counts = { pass: 0, fail: 0, other: 0 };
  for (const g of gateList) {
    if (g.status === "pass") counts.pass += 1;
    else if (g.status === "fail") counts.fail += 1;
    else counts.other += 1;
  }

  return {
    ok: true,
    provenance: { path, mtime: null, bytes: raw.length },
    patch: {
      // The phase as the producer states it (phase.start). Merged after
      // run-log, which scrapes it from launch-log lines written only when a
      // chunk ENDS, so the phase spine lagged the cell card by one chunk.
      // null (no phase.start seen) never overwrites run-log's answer.
      run: phase
        ? { phase: phase.phase, chunk: { current: chunkOf(phase.phase) } }
        : null,
      live: {
        session_id: sessionId,
        cell_seq: cellSeq,
        variant,
        helper_view: helperView ?? "screen",
        screen: (helperView ?? "screen") === "screen",
        serve_host_port: serveHostPort,
        serve_url: serveUrl,
        attempt,
        // `phase` is the newest transition, `phases` the ordered history. null when
        // no phase.start is visible (older run, or scrolled past): consumers fall back.
        phase: phase?.phase ?? null,
        phase_ts: phase?.ts ?? null,
        phases: phaseLog.sort((a, b) => (a.ts ?? 0) - (b.ts ?? 0)),
        records: recs.length,
        gates: gateList,
        gate_counts: counts,
        attempts: [...attempts.values()].sort((a, b) => a.attempt - b.attempt),
        // How the cell stopped, as the producer said (null while running).
        ended,
        backends: [...backends.values()],
        // Every namespace is reported, known to a panel or not.
        ext: [...byNs.values()]
          .map((s) => ({
            ns: s.ns,
            count: s.count,
            last_ts: s.last_ts,
            types: [...s.types.entries()].map(([type, n]) => ({ type, n })),
            recent: s.recent,
          }))
          .sort((a, b) => b.count - a.count),
        // The cumulative token axis for a LIVING cell, folded from the whole
        // file: per-(phase,kind) totals, turn-ordered segments, boundaries and
        // compaction offsets. `available:false` for a run that predates
        // turn.tokens — no zero-filled totals.
      },
    },
  };
}
