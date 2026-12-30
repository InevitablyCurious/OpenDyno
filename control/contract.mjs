// BENCH CONTROL PLANE — the shapes it emits.
//
// Rules every field follows:
//  1. Every field is nullable; null means not observed and renders as such.
//  2. Every refusal carries a human-readable `reason`.
//  3. Nothing here computes a gate, delta or verdict.
//  4. Raw model output is proxied verbatim, escaped at render, and labelled.

export const CONTROL_CONTRACT_VERSION = "1.0";

// ── CAPABILITIES ── the board asks what this service can do before it draws a
// control, so no button exists for an absent capability.

/**
 * @typedef {Object} Capabilities
 * @property {boolean} start_run        — can launch a new cell
 * @property {boolean} resume_run       — ALWAYS FALSE. See RESUME_UNSUPPORTED.
 * @property {boolean} events           — can proxy the live event stream
 */

/**
 * Why resume_run is always false: resume is a dev-loop feature (start a cell
 * from an absolute checkpoint), gated behind dev mode — not a stall-recovery
 * capability. `run_cumulative.py resume` is a different operation (the
 * coordinator review flow); a "resume" button would misrepresent stall recovery.
 */
export const RESUME_UNSUPPORTED = {
  supported: false,
  reason:
    "resume is a dev-mode dev-loop feature (start from an absolute checkpoint), " +
    "not a stall-recovery capability — a stalled cell is archived and restarted " +
    "from zero. " +
    "`run_cumulative.py resume` is the coordinator-review flow and requires a " +
    "DecisionManifest; it is not stall recovery.",
  alternative: "archive_and_restart",
};

// ── MODEL ROSTER ── two sources, kept apart: the proxy (:4545, which bench
// aliases exist) and the runtime (:1234, what is resident and at what context).
// A mismatch between declared and loaded context voids a campaign, so it must
// stay visible.

/**
 * @typedef {Object} ModelOption
 * @property {string}      id             — the alias to pass as --model
 * @property {string|null} upstream_model — the concrete model behind the alias
 * @property {string|null} purpose        — the alias's purpose tag; bench-eligible iff it equals benchPurpose()
 * @property {boolean}     bench_eligible — purpose === benchPurpose()
 * @property {boolean}     resident       — currently loaded in the runtime
 * @property {number|null} declared_context — the proxy's context_length for the alias
 * @property {number|null} max_context    — runtime ceiling, null if unobserved
 * @property {number|null} loaded_context — actual loaded ctx, null if unloaded
 * @property {boolean}     context_match  — declared === loaded (null-safe)
 */

/**
 * Bench-eligible is computed here: the proxy serves interactive aliases on the
 * same endpoint, and benchmarking one would contend with live use.
 *
 * The tag is a SETTING, not a literal: a machine whose proxy labels its bench
 * profiles differently overrides BENCH_PROXY_PURPOSE (the same variable the
 * harness reads). Read lazily by callers, so an environment set after import
 * still takes effect.
 */
export const DEFAULT_BENCH_PURPOSE = "bench";
export function benchPurpose() {
  return process.env.BENCH_PROXY_PURPOSE ?? DEFAULT_BENCH_PURPOSE;
}

// ── RUN STATE ── every live run at once (N concurrent cells). `runs[]` holds
// one entry per live run, newest log first; the legacy top-level single-run
// keys mirror the newest live run, or the idle shape when none is live.

/**
 * Stall is judged from filesystem times, never a parsed log timestamp: the
 * harness writes naive local times, which read wrong in a UTC container.
 */
export const STALL_THRESHOLD_S = 900;

/**
 * One live run in `RunState.runs[]`. A live run is a cell log with no terminal
 * status whose process/heartbeat is alive, so `state` is "running" or "stalled"
 * and `running` is true for every entry.
 *
 * @typedef {Object} RunStateEntry
 * @property {string|null}  run_id          — ledger run id; null when a live log has no ledger record (an external launch)
 * @property {string}       state           — "running" | "stalled" (a live run is never idle, complete or failed)
 * @property {boolean}      running         — this run is in flight
 * @property {boolean}      can_start       — !running for THIS run: per-run, never a global gate
 * @property {string|null}  blocked_reason  — WHY this run cannot be started, verbatim
 * @property {string|null}  run_dir         — active run directory name
 * @property {string|null}  log_path        — the launch log being written
 * @property {string|null}  log_name        — the launch log's file name
 * @property {number|null}  pid             — launcher pid, null if unobserved
 * @property {string|null}  model           — the pinned --model alias
 * @property {string|null}  variant         — "a" | "b" | "unknown"
 * @property {string|null}  session_id      — live opencode session
 * @property {number|null}  started_at      — epoch ms
 * @property {number|null}  log_silent_s    — seconds since last log write
 * @property {string}       liveness        — "live" | "stalled" | "unknown" (heartbeat age vs STALL_THRESHOLD_S)
 * @property {number|null}  heartbeat_age_s — seconds since the newest heartbeat, null if never beat
 * @property {string|null}  terminal_status — the harness's terminal status; null for a live run
 * @property {boolean|null} terminal_ok     — whether the ending was good; null for a live run
 * @property {string|null}  launched_by     — "control-plane" (a ledger record) | "external" (CLI)
 */

/**
 * The run-state read: the full live set plus the legacy single-run surface.
 *
 * @typedef {Object} RunState
 * @property {RunStateEntry[]} runs       — every live run, newest log first
 * @property {number}          live_count — runs.length
 *
 * Plus every RunStateEntry key except run_id mirrored at the top level from
 * the NEWEST live run — the only backward-compat surface. When no run is
 * live: state:"idle", running:false, can_start:true, liveness:"unknown", and
 * null for the rest. Top-level can_start is therefore false while the newest
 * live run is in flight and true when idle; the per-run can_start inside
 * runs[] is the per-run fact, and whether ANOTHER cell may start is the
 * caller's policy, not this shape's.
 */

// ── START REQUEST ────────────────────────────────────────────────────────────

/**
 * @typedef {Object} StartRequest
 * @property {string}      model      — alias from the roster (required)
 * @property {"a"|"b"}    variant    — the A/B axis (required)
 * @property {string|null} org        — required for variant B cells, rejected for variant A
 * @property {string}      confirm    — MUST equal the confirmation token
 */

/**
 * The confirmation token is a pure function of the submitted parameters, so a
 * preview for one configuration cannot confirm a different one.
 */
export function confirmationToken({ model, variant, org, kind, compact, helpers, devPause = false, resume = null }) {
  const parts = [
    `model=${model ?? ""}`,
    `variant=${variant ?? ""}`,
    `org=${org ?? ""}`,
    // The substrate is in the token: a local confirmation must not start a billed
    // cloud cell.
    `kind=${kind ?? "local"}`,
    // Compaction is in the token: it changes what the cell does and its scale.
    // The caller passes the resolved BENCH_COMPACT_ABOVE setting ("70" or "off");
    // the model and its context window are already bound by the model= field.
    `compact=${compact ?? "off"}`,
    // Helpers are in the token: they change what the cell does and its scale.
    // The caller passes the resolved BENCH_HELPERS setting ("off" or a whole
    // number 1-8); the model and its context window are bound by model=.
    `helpers=${helpers ?? "off"}`,
  ];
  // The pause after each grade is the SERVER's dev mode, not a request field,
  // and it changes what the run does (halts for a human every grade) — so it is
  // bound into the token: a preview shown with dev mode off must not start a run
  // that pauses. Present only when on.
  if (devPause === true) parts.push("dev_pause=on");
  // A resume starts from someone's check-point, not from zero: which one, and
  // at which phase, is what the operator confirms.
  if (resume) parts.push(`resume=${resume.rel}@${resume.phase}`);
  return parts.join("|");
}

/**
 * The one compaction sentence in the restatement, read from the resolved
 * BENCH_COMPACT_ABOVE setting so the words read are the words acted on. The
 * window and its source (`line_text`/`source`) are shown by the dashboard, not
 * here.
 */
const compactionLine = (compact) =>
  compact === "off"
    ? "compaction: OFF — the session is never compacted by OpenDyno"
    : `compaction: ABOVE ${compact}% — the session is compacted before every new build phase; ` +
      `inside a phase only once the context passes ${compact}% full`;

/**
 * The one helpers sentence in the restatement, read from the resolved
 * BENCH_HELPERS setting so the words read are the words acted on.
 */
const helpersLine = (helpers) =>
  helpers === "off"
    ? "helpers: OFF — the agent works alone"
    : `helpers: up to ${helpers} at once`;

/**
 * The restatement shown before START, composed by the server so the words read
 * are the words acted on.
 */
export function restatement({ model, variant, org, kind, cloud = null, compact = "off", helpers = "off", devPause = false, resume = null }) {
  const variantWord = variant === "b" ? "variant B" : variant === "a" ? "variant A" : "UNKNOWN VARIANT";
  const isCloud = kind === "cloud";
  const setting = compact ?? "off";
  const helperSetting = helpers ?? "off";
  return [
    `Start a ${variantWord} cell`,
    `subject model: ${model ?? "(none)"}`,
    // "This one is billed" is always stated.
    isCloud
      ? `substrate: CLOUD — routed to ${cloud?.provider ?? "a vendor"} via ${cloud?.slug ?? "the router"}, and BILLED`
      : "substrate: LOCAL — the resident model behind the relay proxy, unbilled",
    // Stated plainly: the resolved compaction setting the cell will run.
    compactionLine(setting),
    // Stated plainly: the resolved helpers setting the cell will run.
    helpersLine(helperSetting),
    org ? `org: ${org}` : "org: not applicable to a variant A cell",
    // Stated only when on: the run halts for a human after every grade, because
    // this control plane is in dev mode — not because the request asked for it.
    ...(devPause
      ? ["pause: dev mode is ON — this run stops after every graded pass (and once at " +
          "the end) for operator review, so you can play the app and read what the model is " +
          "about to be told before anything is sent; release each pause to continue"]
      : []),
    ...(resume
      ? [`resume: starts from check-point ${resume.rel} at phase ${resume.phase} — its code is ` +
          "the worktree, earlier phases are taken as built, the model gets a fresh session " +
          "with the whole spec, and this cell is NOT a measurement"]
      : []),
  ].join("\n");
}

// ── EVENT STREAM ── proxied from the worker's `opencode serve` 2.7.0
// `GET /api/event` (SSE, Basic auth) and mapped to a few kinds. Lossy on
// purpose; unmapped events are counted, not dropped silently. Re-verify the
// mapping on any opencode version bump.

/**
 * `user` rows are the harness's feedback messages, which reach the model as if
 * a person typed them. Shown verbatim from the user-events sidecar, and filed as
 * `user` because that is the fiction under test.
 */

/**
 * `harness` rows are the harness's grading steps (PROGRESS lines), so the feed
 * shows grading instead of going silent between attempts.
 */

/**
 * Grading stall alarm (seconds): a visual signal, far below the harness's
 * destructive gate timeout (3600s). Healthy grades run ~45–113s.
 */
export const GATE_STALL_THRESHOLD_S = 600;

/**
 * Upstream opencode 2.7.0 event type → board kind; anything absent is counted
 * as unmapped. Names come from the real 2.7.0 `/api/event` stream, whose
 * envelope is `{id, created, type, location, data}`. A retry is lifecycle, not
 * error: a retry is the system working.
 */
// ── NOTICES ── a process reporting something it did or had done to it.
// `source` is who speaks, `event` what happened. Python owns the vocabulary
// (harness/live_stream.py); control.test.mjs pins both sides. Services outside
// this repo are reported by the control plane under `control`.
export const NOTICE_SOURCES = ["harness", "gates", "worker", "sequencer", "control"];

/** Three levels; debug is noise and critical has no clear edge against error. */
export const NOTICE_LEVELS = ["info", "warn", "error"];

export const EVENT_MAP = {
  // Session, step, shell and job lifecycle.
  "session.created": "lifecycle",
  "session.execution.started": "lifecycle",
  "session.execution.succeeded": "lifecycle",
  "session.execution.interrupted": "lifecycle",
  "session.step.started": "lifecycle",
  "session.step.ended": "lifecycle",
  "session.retry.scheduled": "lifecycle",
  "session.compaction.started": "lifecycle",
  "session.compaction.ended": "lifecycle",
  "shell.created": "lifecycle",
  "shell.exited": "lifecycle",
  "experimental.job.updated": "lifecycle",

  // Failures.
  "session.execution.failed": "error",
  "session.step.failed": "error",
  "session.tool.failed": "error",
  "session.compaction.failed": "error",

  // Tool calls and reasoning.
  "session.tool.called": "tool",
  "session.tool.success": "tool",
  "session.reasoning.delta": "thinking",
};

/** Envelope types that are real but deliberately never rendered as rows. */
export const EVENT_IGNORED = new Set([
  // Per-token / streaming noise — the completed step or text row is enough.
  "session.text.delta",
  "session.text.started",
  "session.text.ended",
  "session.reasoning.started",
  "session.reasoning.ended",
  "session.step.first-token",
  "session.step.streamed",
  "session.tool.input.started",
  "session.tool.input.ended",
  "session.tool.progress",
  // Session bookkeeping.
  "session.usage.updated",
  "session.inbox.enqueued",
  "session.inbox.delivered",
  "session.instructions.updated",
  // Server / workspace / catalog churn, not agent activity.
  "server.connected",
  "worktree.resolved",
  "project.updated",
  "integration.updated",
  "provider.updated",
  "model.updated",
  "vcs.branch.updated",
  "agent.updated",
  "command.updated",
  "skill.updated",
  "artifact.updated",
  "websearch.updated",
  "reference.updated",
  "plugin.updated",
]);

/**
 * @typedef {Object} BoardEvent
 * @property {string}      id        — upstream evt_ id
 * @property {string}      kind      — "tool" | "file" | "thinking" | "error" | "lifecycle" | "harness" | "user"
 * @property {string}      type      — the raw upstream type, always preserved
 * @property {number|null} at        — epoch ms, null if upstream omitted it
 * @property {string|null} session_id
 * @property {string|null} tool      — tool name, `tool` kind only
 * @property {string|null} file      — path, `file` kind only
 * @property {string|null} text      — payload text, TRUNCATED (see below)
 * @property {boolean}     truncated — whether `text` was cut
 */

/**
 * Event text is truncated and the ring capped, so a long-open drawer cannot
 * exhaust browser memory. The ring keeps more than the render cap so filters
 * show the last N matching rows, not matches within the last N rows.
 */
export const EVENT_TEXT_MAX = 400;
export const EVENT_RING_MAX = 2000;

/** The design's render cap — how many rows the feed draws at once. */
export const EVENT_RENDER_CAP = 400;

// ── REFUSAL SHAPE ────────────────────────────────────────────────────────────

/** Every refusal. `reason` is for a person and is rendered verbatim. */
export function refuse(code, reason, extra = {}) {
  return { ok: false, code, reason, ...extra };
}
