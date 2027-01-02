import { appendFile, mkdir, readFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { cellSessionId } from "./runstate.mjs";

// A run's agent-event transcript: append-only, one BoardEvent per line, at a
// path derived from run_dir alone.
export const AGENT_EVENTS_FILENAME = "agent-events.jsonl";

export function agentEventsPath(runsRoot, runDir) {
  return join(runsRoot, runDir, AGENT_EVENTS_FILENAME);
}

// Append rows (already-mapped BoardEvent objects incl. seq) as one JSON line each.
export async function appendAgentEvents(path, rows) {
  if (!Array.isArray(rows) || rows.length === 0) return;
  await mkdir(dirname(path), { recursive: true });
  const lines = rows.map((r) => JSON.stringify(r)).join("\n") + "\n";
  await appendFile(path, lines, "utf8");
}

// Read a past run's persisted agent events in arrival order; a half-written
// last line (crash mid-append) is skipped.
export async function readAgentEvents({ runsRoot, runDir, since = 0, limit = null, sequenceIndex = null, helper = null }) {
  let sid = null;
  if (typeof helper !== "string" || !helper) {
    if (sequenceIndex != null) {
      sid = await cellSessionId(runsRoot, runDir, sequenceIndex);
      if (sid == null) return { ok: true, rows: [], total: 0, returned: 0, cursor: 0, attached: false, path: null };
    }
  }
  const path = agentEventsPath(runsRoot, runDir);
  let raw;
  try {
    raw = await readFile(path, "utf8");
  } catch {
    return { ok: true, rows: [], total: 0, returned: 0, cursor: 0, attached: false, path };
  }
  const rows = [];
  for (const line of raw.split("\n")) {
    const t = line.trim();
    if (!t) continue;
    try {
      const v = JSON.parse(t);
      if (v && typeof v === "object") rows.push(v);
    } catch {
      // torn tail line — expected, skipped
    }
  }
  const substantive = rows.filter((r) => !isPlaceholderRow(r));
  const cellRows = (typeof helper === "string" && helper) ? substantive.filter((r) => r.session_id === helper) : (sequenceIndex != null ? substantive.filter((r) => r.session_id === sid) : substantive);
  const sinceNum = Number(since) || 0;
  const filtered = sinceNum > 0 ? cellRows.filter((r) => typeof r.seq === "number" && r.seq > sinceNum) : cellRows;
  const total = filtered.length;
  const capped = limit !== null && Number.isFinite(Number(limit)) && Number(limit) > 0
    ? filtered.slice(total > Number(limit) ? total - Number(limit) : 0)
    : filtered;
  const cursor = filtered.length ? (typeof filtered[filtered.length - 1].seq === "number" ? filtered[filtered.length - 1].seq : total) : 0;
  return { ok: true, rows: capped, total, returned: capped.length, cursor, attached: true, path, counts: tallyKinds(capped) };
}

/**
 * Per-kind counts over the rows being returned (the filter chips label the list
 * beneath them).
 */
function tallyKinds(rows) {
  const counts = { tool: 0, file: 0, thinking: 0, error: 0, lifecycle: 0, harness: 0, user: 0 };
  for (const r of rows) {
    if (Object.prototype.hasOwnProperty.call(counts, r?.kind)) counts[r.kind] += 1;
  }
  return counts;
}

/**
 * A face-only waiting line: a Hermes waiting-animation face followed by a
 * lowercase gerund and an ellipsis, e.g. "(⊙_⊙) deliberating...". The face
 * glyphs are all non-ASCII, so an ASCII letter/digit in the face position
 * marks real prose, not a waiting face.
 */
export function isFaceWaitingText(text) {
  if (typeof text !== "string") return false;
  const m = /^(.*)\s+([a-z]+)(?:\.\.\.|…)$/u.exec(text.trim());
  if (!m) return false;
  const face = m[1].trim();
  return face.length > 0 && face.length <= 16 && !/[A-Za-z0-9]/.test(face);
}

/**
 * True for the two content-less row families: a bare "step started" lifecycle
 * row and a thinking row whose text is only a waiting-animation face. Rows with
 * real content (a step's tokens, real reasoning prose) are kept.
 */
export function isPlaceholderRow(row) {
  if (!row || typeof row !== "object") return false;
  const bareStep = row.type === "session.step.started"
    || (row.name === "step" && row.detail === "step started");
  if (bareStep && (row.text == null || String(row.text).trim() === "")) return true;
  if (row.kind === "thinking" && isFaceWaitingText(row.text)) return true;
  return false;
}

// The buffered sink: every pushed agent event is appended, on a timer, to the
// agent-events.jsonl of the run it came from. Runs of several models go side by
// side, each in a folder of its own; filed under "the active run", all their rows
// landed in the newest one's.
const PENDING_MAX = 2000; // per run; mirrors EVENT_RING_MAX, bounds memory while a file can't be written
export function createAgentEventSink({ runsRoot }) {
  /** run_dir -> its rows not written yet. */
  const pending = new Map();
  let flushing = false;
  return {
    enqueue(row, runDir) {
      if (!runDir) return; // no run named, no file: a row is never filed by guess
      const rows = pending.get(runDir) ?? [];
      rows.push(row);
      if (rows.length > PENDING_MAX) rows.splice(0, rows.length - PENDING_MAX);
      pending.set(runDir, rows);
    },
    async flush() {
      if (flushing) return;
      flushing = true;
      try {
        for (const [runDir, rows] of [...pending]) {
          pending.delete(runDir);
          try {
            await appendAgentEvents(agentEventsPath(runsRoot, runDir), rows);
          } catch {
            // Put them back on failure; retried next flush.
            pending.set(runDir, rows.concat(pending.get(runDir) ?? []));
          }
        }
      } finally {
        flushing = false;
      }
    },
  };
}
