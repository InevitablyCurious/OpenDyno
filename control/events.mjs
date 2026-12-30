// EVENT PROXY — subscribes to the worker's opencode 2.7.0 `GET /api/event`
// (SSE, Basic auth) and re-publishes a mapped, bounded view to the board.
// Proxied rather than read by the browser: retention is capped here (and
// reported), the serve's restarts are absorbed with backoff and reported as
// state, and the harness's observation channel has one predictable reader.
//
// Read-only against the serve: it never posts, aborts or summarises. A control
// plane that could inject a turn could corrupt the measurement it displays.

import { EVENT_MAP, EVENT_IGNORED, EVENT_TEXT_MAX, EVENT_RING_MAX } from "./contract.mjs";

/**
 * Grading rows (`user` prompts, `harness` activity) are pinned in the ring,
 * never evicted: the filter chips count the whole ring, and these low-volume
 * rows arrive early, so plain eviction would drop them first.
 */
export const GRADING_KINDS = new Set(["user", "harness"]);

/** Truncate payload text and report whether it was cut. Never silently. */
function clipText(s) {
  const t = String(s ?? "");
  if (!t) return { text: null, truncated: false };
  if (t.length <= EVENT_TEXT_MAX) return { text: t, truncated: false };
  return { text: t.slice(0, EVENT_TEXT_MAX), truncated: true };
}

/**
 * Map one upstream event to the board shape; null for an unmapped type (the
 * caller counts those).
 *
 * The worker is opencode 2.7.0: its `/api/event` SSE envelope is
 * `{id, created, type, location, data}` — there is NO `properties`. `created`
 * is epoch ms, and `data.sessionID` names the session.
 */
export function mapEvent(raw) {
  const type = typeof raw?.type === "string" ? raw.type : null;
  if (!type) return null;
  if (EVENT_IGNORED.has(type)) return null;
  const envelopeKind = EVENT_MAP[type];
  if (!envelopeKind) return null;

  const data = raw.data && typeof raw.data === "object" ? raw.data : {};
  const base = {
    id: typeof raw.id === "string" ? raw.id : null,
    kind: envelopeKind,
    type,
    at: Number.isFinite(raw.created) ? raw.created : null,
    session_id: typeof data.sessionID === "string" ? data.sessionID : null,
    tool: null,
    file: null,
    name: null,
    detail: null,
    text: null,
    truncated: false,
  };

  switch (type) {
    // A session's birth: 2.7.0 carries sessionID/title (and parentID/agent
    // when it is a helper's session).
    case "session.created": {
      const id = (typeof data.sessionID === "string" && data.sessionID) || null;
      const parent = (typeof data.parentID === "string" && data.parentID) || null;
      const title = (typeof data.title === "string" && data.title) || null;
      base.session_id = id ?? base.session_id;
      base.name = title ?? id ?? "created";
      Object.assign(base, clipText(id));
      base.detail = base.text;
      base.parent_id = parent;   // additive field: who started it, or null
      base.agent = (typeof data.agent === "string" && data.agent) ? data.agent : null;  // additive
      return base;
    }

    case "session.execution.started":
    case "session.execution.succeeded":
    case "session.execution.interrupted": {
      const state = type === "session.execution.started" ? "busy" : "idle";
      Object.assign(base, clipText(state));
      base.detail = base.text;
      return base;
    }

    case "session.execution.failed": {
      base.name = "error";
      Object.assign(base, clipText(errorText(data.error)));
      base.detail = base.text;
      return base;
    }

    case "session.step.started":
      base.name = "step";
      base.detail = "step started";
      return base;

    // 2.7.0 tokens live under data.tokens{input,output,reasoning,cache}.
    case "session.step.ended": {
      const t = data.tokens && typeof data.tokens === "object" ? data.tokens : {};
      const bits = [];
      if (Number.isFinite(t.input)) bits.push(`in ${t.input}`);
      if (Number.isFinite(t.output)) bits.push(`out ${t.output}`);
      if (Number.isFinite(t.reasoning)) bits.push(`reason ${t.reasoning}`);
      base.name = "step";
      Object.assign(base, clipText(bits.join(" · ") || "step finished"));
      base.detail = base.text;
      base.context = contextOf(t);
      return base;
    }

    case "session.step.failed": {
      base.name = "step";
      Object.assign(base, clipText(errorText(data.error) ?? "step failed"));
      base.detail = base.text;
      return base;
    }

    case "session.reasoning.delta": {
      base.name = "thinking";
      Object.assign(base, clipText(data.delta));
      base.detail = base.text;
      return base;
    }

    case "session.tool.called": {
      const name = typeof data.name === "string" ? data.name : null;
      base.tool = name;
      base.name = name ?? "tool";
      Object.assign(base, clipText(summariseInput(data.input)));
      base.detail = base.text;
      return base;
    }

    case "session.tool.success": {
      const name = typeof data.name === "string" ? data.name : null;
      base.tool = name;
      base.name = name ?? "tool";
      const text = ["status completed", summariseInput(data.input)].filter(Boolean).join(" · ");
      Object.assign(base, clipText(text));
      base.detail = base.text;
      return base;
    }

    case "session.tool.failed": {
      const name = typeof data.name === "string" ? data.name : null;
      base.tool = name;
      base.name = name ?? "tool";
      Object.assign(base, clipText(errorText(data.error) ?? "tool failed"));
      base.detail = base.text;
      return base;
    }

    case "session.retry.scheduled": {
      base.name = "retry";
      const bits = [];
      if (Number.isFinite(data.attempt)) bits.push(`attempt ${data.attempt}`);
      if (Number.isFinite(data.delay)) bits.push(`delay ${data.delay}ms`);
      Object.assign(base, clipText(bits.join(" · ") || "retry scheduled"));
      base.detail = base.text;
      return base;
    }

    case "session.compaction.started":
      base.name = "compaction";
      base.detail = "compaction started";
      return base;

    case "session.compaction.ended": {
      base.name = "compaction";
      const summary = typeof data.text === "string" ? data.text.trim() : "";
      Object.assign(base, clipText(summary ? `context compacted · ${summary}` : "context compacted"));
      base.detail = base.text;
      return base;
    }

    case "session.compaction.failed": {
      // Asked twice in a row: there was nothing new to sum up, and nothing went wrong.
      if (data.error?.type === "compaction.unavailable") return null;
      base.name = "compaction";
      Object.assign(base, clipText(errorText(data.error) ?? "compaction failed"));
      base.detail = base.text;
      return base;
    }

    // How a command ended, when it didn't end well: the tool's own row says
    // "completed" either way.
    case "shell.exited": {
      if (!Number.isInteger(data.exit) || data.exit === 0) return null;
      base.name = "shell";
      Object.assign(base, clipText(`exit ${data.exit}`));
      base.detail = base.text;
      return base;
    }

    default:
      return null;
  }
}

/**
 * How full the context was, in tokens: `sent` is what the step was given, `used`
 * what it had grown to when the step ended. Counted the way the compaction rule
 * counts it (harness/context_budget.py message_context_tokens), so a line drawn
 * from it crosses the rule's line exactly when the rule does. The cached part is
 * nearly all of it: `input` alone read 1,925 where the context held 8,684. null
 * when the step stated no size (an aborted one).
 */
function contextOf(t) {
  const n = (v) => (Number.isFinite(v) ? v : 0);
  const sent = n(t.input) + n(t.cache?.read) + n(t.cache?.write);
  const used = sent + n(t.output) + n(t.reasoning);
  return used > 0 ? { sent, used } : null;
}

/** Pull a human string out of the error shapes upstream emits. */
function errorText(err) {
  if (!err) return null;
  if (typeof err === "string") return err;
  const message = err?.message ?? err?.data?.message ?? null;
  const type = typeof err?.type === "string" && err.type ? err.type : null;
  if (message && type) return `${type}: ${message}`;
  return message ?? type ?? (typeof err?.name === "string" ? err.name : null);
}

/**
 * Summarise a 2.7.0 tool input: a `write` input is a whole file (noise, and a
 * disclosure risk on a public stream), so one short field stands for it.
 */
function summariseInput(input) {
  if (!input || typeof input !== "object") return null;
  for (const key of [
    "path",
    "command",
    "pattern",
    "query",
    "code",
    "oldString",
    "newString",
    "content",
    "id",
    "name",
    "description",
    "prompt",
  ]) {
    const v = input[key];
    if (typeof v === "string" && v) return v;
  }
  const keys = Object.keys(input);
  return keys.length ? `${keys.length} arg${keys.length === 1 ? "" : "s"}` : null;
}

/** Tool calls the ring remembers the name of (EventRing.withCall). */
const CALLS_KEPT = 200;

/**
 * A bounded ring of mapped events plus connection state. `total` and
 * `unmapped` are exposed so the board can say "showing last N of M".
 */
export class EventRing {
  constructor(max = EVENT_RING_MAX) {
    this.max = max;
    this.items = [];
    this.total = 0;
    this.unmapped = 0;
    this.seq = 0;
    this.connected = false;
    this.reason = null;
    this.connected_at = null;
    this.last_event_at = null;
    this.sink = null;
    /** Tool calls under way: "<session>:<call id>" → { name, input }. */
    this.calls = new Map();
  }

  /**
   * 2.7.0 names a tool once, when its call begins to come in
   * (`session.tool.input.started`). The call itself, its result and its failure
   * carry only the id, and the last two no input either: without this every row
   * read "tool". Returns the frame with what is known about its call.
   */
  withCall(raw) {
    const { type, data } = raw ?? {};
    if (typeof type !== "string" || !type.startsWith("session.tool.") || typeof data?.id !== "string") return raw;
    const key = `${data.sessionID}:${data.id}`;
    if (type === "session.tool.input.started") {
      this.calls.set(key, { name: data.name });
      // A call that was cut off never ends: keep the newest ones only.
      if (this.calls.size > CALLS_KEPT) this.calls.delete(this.calls.keys().next().value);
      return raw;
    }
    const call = this.calls.get(key);
    if (!call) return raw;
    if (type === "session.tool.called") call.input = data.input;
    if (type === "session.tool.success" || type === "session.tool.failed") this.calls.delete(key);
    return { ...raw, data: { ...call, ...data } };
  }

  /** Evict oldest-first, but never a grading row. */
  _trim() {
    let excess = this.items.length - this.max;
    if (excess <= 0) return;
    const kept = [];
    for (const e of this.items) {
      if (excess > 0 && !GRADING_KINDS.has(e.kind)) excess -= 1;
      else kept.push(e);
    }
    this.items = kept;
  }

  /**
   * Clear rows and the dedup set when the active run changes, keeping `seq`
   * monotonic so an old client cursor never moves backwards. Grading rows come
   * back from files on the next poll.
   */
  reset() {
    this.items = [];
    this.admitted = new Set();
  }

  /** `runDir` is the run the frame came from: its row is saved there. */
  push(raw, runDir = null) {
    this.total += 1;
    const ev = mapEvent(this.withCall(raw));
    if (!ev) {
      this.unmapped += 1;
      return null;
    }
    this.seq += 1;
    // seq counts mapped events only; `capped` is judged against it (unmapped
    // frames are not data loss).
    ev.seq = this.seq;
    this.last_event_at = Date.now();
    this.items.push(ev);
    this._trim();
    this.sink?.enqueue(ev, runDir);
    return ev;
  }

  /**
   * Append an already-mapped agent row without dedup: a persisted transcript's
   * streaming parts legitimately repeat an id (deduping collapsed 4,312 rows to
   * 2,116). Only the file-rebuilt families (admit) dedupe.
   */
  append(ev) {
    if (!ev || typeof ev !== "object") return null;
    this.seq += 1;
    const row = { ...ev, seq: this.seq };
    this.last_event_at = Date.now();
    this.items.push(row);
    this._trim();
    return row;
  }

  /**
   * Admit an already-mapped row once, by id. Grading rows and prompts are rebuilt
   * from files every poll; admitting them once gives each a stable seq from the
   * ring's own counter (numbering them per request re-appended the same row every
   * poll). A row with no id is refused. Returns the row, or null.
   */
  admit(ev) {
    if (!ev || typeof ev.id !== "string" || ev.id.length === 0) return null;
    if (this.admitted === undefined) this.admitted = new Set();
    if (this.admitted.has(ev.id)) return null;
    this.admitted.add(ev.id);

    this.seq += 1;
    const row = { ...ev, seq: this.seq };
    this.last_event_at = Date.now();
    this.items.push(row);
    this._trim();
    return row;
  }

  /**
   * A window of the ring, oldest first (a transcript reads top to bottom), plus
   * counters. `counts` covers the whole ring, not the returned slice, so a filter
   * never hides its own count.
   */
  snapshot({ limit = 100, kinds = null, since = 0, session = null } = {}) {
    const counts = { tool: 0, file: 0, thinking: 0, error: 0, lifecycle: 0 };
    for (const e of this.items) {
      if (counts[e.kind] !== undefined) counts[e.kind] += 1;
    }

    let rows = this.items;
    if (kinds && kinds.length) rows = rows.filter((e) => kinds.includes(e.kind));
    if (since > 0) rows = rows.filter((e) => e.seq > since);
    if (session) rows = rows.filter((e) => e.session_id === session);

    // The most recent `limit`, in chronological order.
    const returned = rows.slice(-limit);
    const filtered = (kinds && kinds.length) || Boolean(session);

    return {
      connected: this.connected,
      reason: this.reason,
      connected_at: this.connected_at,
      last_event_at: this.last_event_at,
      order: "oldest_first",
      // How long since anything arrived.
      idle_s: this.last_event_at
        ? Math.round((Date.now() - this.last_event_at) / 1000)
        : null,
      events: returned,
      counts,
      returned: returned.length,
      retained: this.items.length,
      // `total` = every frame; `mapped` = renderable ones.
      total: this.total,
      mapped: this.seq,
      unmapped: this.unmapped,
      // `capped`: the ring dropped mapped events (real loss). `windowed`: this
      // response returned fewer than the ring holds (paging). Stated differently.
      capped: this.seq > this.items.length,
      windowed: rows.length > returned.length,
      hidden_by_filter: filtered ? this.items.length - rows.length : 0,
      max: this.max,
      cursor: this.seq,
    };
  }
}

/**
 * Merge pinned grading rows a delivery window left behind back into a
 * snapshot, so a fresh connect delivers the rows the chips count. Sorted by seq.
 * Pure.
 */
export function mergeGrading(events, items) {
  const have = new Set(events.map((e) => e.id));
  const pinned = items.filter((r) => GRADING_KINDS.has(r.kind) && !have.has(r.id));
  if (!pinned.length) return events;
  return [...pinned, ...events].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0));
}

/**
 * Subscribe to an SSE endpoint and feed a ring: reconnects forever with
 * bounded backoff, recording every state change. Returns stop(); never throws.
 */
export function subscribe(url, ring, password = null, { minBackoffMs = 1000, maxBackoffMs = 15000 } = {}) {
  let stopped = false;
  let controller = null;
  let backoff = minBackoffMs;

  const connect = async () => {
    if (stopped) return;
    controller = new AbortController();
    try {
      // opencode 2.7.0 asks for HTTP Basic auth on every door (user `opencode`,
      // the cell's own password), so on every (re)connect.
      const authorization = `Basic ${Buffer.from(`opencode:${password ?? ""}`).toString("base64")}`;
      const res = await fetch(url, {
        signal: controller.signal,
        headers: {
          accept: "text/event-stream",
          authorization,
        },
      });
      if (!res.ok || !res.body) {
        throw new Error(`HTTP ${res.status}`);
      }

      ring.connected = true;
      ring.reason = null;
      ring.connected_at = Date.now();
      backoff = minBackoffMs; // a successful connect resets the backoff

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";

      while (!stopped) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });

        // Parse complete frames only; a partial tail waits in the buffer.
        let idx;
        while ((idx = buf.indexOf("\n\n")) !== -1) {
          const frame = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          for (const line of frame.split("\n")) {
            if (!line.startsWith("data:")) continue;
            const payload = line.slice(5).trim();
            if (!payload) continue;
            try {
              ring.push(JSON.parse(payload));
            } catch {
              // A malformed frame is skipped, never fatal.
            }
          }
        }
      }
      throw new Error("stream ended");
    } catch (err) {
      if (stopped) return;
      ring.connected = false;
      ring.reason = `event feed disconnected: ${String(err?.message ?? err)}`;
    } finally {
      try {
        controller?.abort();
      } catch {
        /* already aborted */
      }
    }

    if (stopped) return;
    const wait = backoff;
    backoff = Math.min(maxBackoffMs, Math.round(backoff * 1.7));
    setTimeout(connect, wait);
  };

  connect();

  return () => {
    stopped = true;
    try {
      controller?.abort();
    } catch {
      /* fine */
    }
  };
}
