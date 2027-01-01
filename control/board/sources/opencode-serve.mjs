// SOURCE: opencode-serve — ONE live cell's agent session API (readCell; built
// for every cell of the strip), on that cell's own serve port from its
// cell.start record: token burn and elapsed while a chunk is still running.
// It read one fixed --serve-url (:8719) until per-cell ports left nothing
// there. No live cell, or an unreachable one = unwired; the board loses only
// this liveness. Read-only, GET /api/session with Basic auth only: counters,
// never the transcript (the model's raw output; everything on the board is
// public). The serve's password comes from a side file beside live.jsonl, not
// the cell.start record, and is never logged.
//
// The TUI's "context" figure is a different quantity (occupancy of the last
// message) and would need the per-message transcript, so the board doesn't show
// it and says so in words.

import { int, str } from "../contract.mjs";
import { cellHelperView, cellServePassword, cellServeUrl, cellSessionId } from "../../runstate.mjs";

export const id = "opencode-serve";
export const fields = ["run.tokens", "run.elapsed_s", "run.session_id"];
export function describe() {
  return "live agent session API — token burn + elapsed (opt-in, localhost only)";
}

export async function readCell(ctx) {
  const cell = ctx.cell;
  if (!cell.running) return { ok: false, reason: "this cell is not running" };
  if ((await cellHelperView(ctx.runsRoot, cell.run_dir, cell.sequence_index)) !== "screen") {
    return { ok: false, reason: "this harness has no screen — there is no opencode serve to read tokens from" };
  }
  const base = await cellServeUrl(ctx.runsRoot, cell.run_dir, cell.sequence_index);
  if (!base) return { ok: false, reason: "the running cell has not published its serve address yet" };
  const password = await cellServePassword(ctx.runsRoot, cell.run_dir, cell.sequence_index);
  if (password === null) {
    return { ok: false, reason: "no serve password known for this cell — cannot authenticate to /api/session" };
  }

  let res;
  try {
    res = await fetch(`${base}/api/session`, {
      signal: AbortSignal.timeout(1500),
      headers: {
        accept: "application/json",
        authorization: `Basic ${btoa(`opencode:${password}`)}`,
      },
    });
  } catch (err) {
    return { ok: false, reason: `agent serve unreachable at ${base}` };
  }

  if (!res.ok) return { ok: false, reason: `agent serve returned HTTP ${res.status}` };

  // 2.7.0 answers the pre-`/api` doors with an HTML web page (200, not JSON):
  // never parse HTML as JSON. Only a JSON content-type is a real session door.
  const contentType = res.headers?.get?.("content-type") ?? "";
  if (!contentType.toLowerCase().includes("application/json")) {
    return { ok: false, reason: `agent serve returned non-JSON (content-type ${contentType || "missing"})` };
  }

  let payload;
  try {
    payload = await res.json();
  } catch {
    return { ok: false, reason: "agent serve returned non-JSON" };
  }
  // 2.7.0 wraps the list: { data: [Session.Info], cursor: {...} }.
  const sessions = payload?.data;
  if (!Array.isArray(sessions)) {
    return { ok: false, reason: "agent serve returned no session list" };
  }
  if (!sessions.length) {
    return { ok: false, reason: "agent serve has no sessions" };
  }

  // The run's own session: the lead's id from the cell's cell.start record
  // (never the newest session — with helpers in flight the newest one is
  // often a helper, and its tokens would stand on the run's card). A helper
  // view names its own id via ctx.helper. Unknown id = stated absence, never
  // a fallback to the newest session.
  const wanted =
    typeof ctx.helper === "string" && ctx.helper
      ? ctx.helper
      : await cellSessionId(ctx.runsRoot, cell.run_dir, cell.sequence_index);
  if (wanted === null) {
    return { ok: false, reason: "no session id known for this cell — cannot attribute the run's session" };
  }
  const s = sessions.find((x) => String(x?.id) === wanted);
  if (!s) return { ok: false, reason: "the run's session is not in the serve's session list" };

  const created = int(s?.time?.created);
  const updated = int(s?.time?.updated);

  return {
    ok: true,
    provenance: { path: `${base}/api/session`, mtime: updated, bytes: null },
    patch: {
      run: {
        session_id: str(s?.id),
        elapsed_s: created ? Math.round((Date.now() - created) / 1000) : null,
        idle_s: updated ? Math.round((Date.now() - updated) / 1000) : null,
        // All five categories. Reasoning is often most of the generation, and cache
        // read (~99% of tokens, billed) is where the cost of a bigger injected prompt
        // lands. The panel sums all five.
        tokens: {
          input: int(s?.tokens?.input),
          output: int(s?.tokens?.output),
          reasoning: int(s?.tokens?.reasoning),
          cache_read: int(s?.tokens?.cache?.read),
          cache_write: int(s?.tokens?.cache?.write),
        },
      },
    },
  };
}
