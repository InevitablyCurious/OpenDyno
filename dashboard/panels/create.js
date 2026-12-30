// PANEL: [+ BASELINE] — local or cloud → model → challenge → confirm → launch.
// Every frame before the last is free; only START commits.
// A B run starts at [+ run] on a baseline row and lands in this file's confirm
// frame (openCellConfirm), so both variants are configured through one surface.
// There is one method and two modes: in dev mode the run pauses after every grade
// (and once at the end); normal mode is one click with no pauses. The pause is
// the SERVER's, derived from dev mode — this modal sends no mode flag and has no
// mode-specific step, so both variants are configured through one surface.

import { esc } from "../board.js";
import { graderWorkerTarget, requireTodosOn } from "./switches.js";
import {
  challengeById,
  refreshChallenges,
  renderChallengeList,
  soleReadyChallenge,
} from "./challenge.js";

/**
 * The flow's state: what the operator is part-way through choosing. Local,
 * never on the board payload (a poll would erase it).
 */
const ui = {
  open: false,
  // b1 → b2 → bc → b3 → b4
  step: "b1",

  // ── the cell being configured ──
  kind: null,        // "local" | "cloud"
  model: null,       // the id from `startable`
  // null until the challenge step resolves it (one ready challenge pre-selects).
  challenge: null,
  query: "",
  provider: "all",
  // "a" for a baseline; "b" when entered from [+ run].
  variant: "a",

  // "Working" and "refused" are different facts; never shown as each other.
  pending: false,
  refusal: null,

  // ── the compaction setting in force ── resolved by the confirmation preview
  // for this selection: `{ off, pct, source, size, line_text, line_tokens }`.
  // Read-only — the setting lives in the environment or .env (BENCH_COMPACT_ABOVE),
  // never in this dialog. `compactFor` is the selection `compactSetting` was
  // requested for, so one preview per selection.
  compactFor: null,
  compactSetting: null,
  compactError: null,
  // ── the helpers setting in force ── resolved by the same confirmation
  // preview: `{ off, value, source, blocked, refusals, warnings }`. Read-only —
  // the setting lives in the environment or .env (BENCH_HELPERS), never in
  // this dialog. `helperFor` is the selection it was requested for.
  helperFor: null,
  helperSetting: null,
  helperError: null,
  // ── the harness statement + capability verdict the same preview returns ──
  // `harness` is the adapter's own statement; `blocked`/`refusals`/`warnings`
  // are the Python reader's verdict. Rendered, never recomputed here.
  harness: null,
  blocked: false,
  refusals: [],
  warnings: [],

  // ── launch (frame b4) ── what the launch itself learned (preflight, accepted,
  // pid). The rows after it are derived from the live board (launchRows).
  launch: null,
};

/** A checklist row's state. `unobserved` is NOT a pass and never renders as one. */
const ROW = {
  pending: "pending",
  running: "running",
  pass: "pass",
  fail: "fail",
  unobserved: "unobserved",
};

export function openCreate() {
  ui.challenge = null;
  ui.open = true;
  ui.step = "b1";
  ui.kind = null;
  ui.model = null;
  ui.query = "";
  ui.provider = "all";
  ui.variant = "a";
  ui.compactFor = null;
  ui.compactSetting = null;
  ui.compactError = null;
  ui.helperFor = null;
  ui.helperSetting = null;
  ui.helperError = null;
  ui.harness = null;
  ui.blocked = false;
  ui.refusals = [];
  ui.warnings = [];
  ui.pending = false;
  ui.refusal = null;
  ui.launch = null;
}

/**
 * Close the dialog. Closing never stops a run; it only drops this launch's
 * view of it.
 */
export function closeCreate() {
  ui.open = false;
  ui.pending = false;
  ui.refusal = null;
  ui.launch = null;
}

export function isCreateOpen() {
  return ui.open;
}

export function createStep() {
  return ui.step;
}

/** What the launch POST needs. Read by board.js, which owns every fetch. */
export function createSelection() {
  return {
    kind: ui.kind,
    model: ui.model,
  };
}

export function setCreatePending(v) {
  ui.pending = Boolean(v);
  if (ui.pending) ui.refusal = null;
}

export function setCreateRefusal(code, reason) {
  ui.refusal = { code: code ?? null, reason: reason ?? null };
  ui.pending = false;
}

// ── NAVIGATION ── back on the first step has nowhere to go; escape closes.

// One step graph for both modes: dev mode adds pauses inside the run, never a
// step in this dialog.
const NEXT_BASE = { b1: "b2", b2: "bc", bc: "b3", b3: null, b4: null };
const BACK_BASE = { b2: "b1", bc: "b2", b3: "bc" };

export function createForward() {
  const next = NEXT_BASE[ui.step];
  if (next) ui.step = next;
  if (ui.step === "b3") ensureCompactSetting();
}

export function createBack() {
  const prev = BACK_BASE[ui.step];
  if (!prev) return;
  ui.step = prev;
  ui.refusal = null;
}

export function setCreateChallenge(id) {
  ui.challenge = id;
}

export function setCreateKind(kind) {
  ui.kind = kind;
  // A model picked on one substrate is meaningless on the other.
  ui.model = null;
  ui.provider = "all";
  ui.compactFor = null;
  ui.compactSetting = null;
  ui.compactError = null;
  ui.helperFor = null;
  ui.helperSetting = null;
  ui.helperError = null;
  ui.harness = null;
  ui.blocked = false;
  ui.refusals = [];
  ui.warnings = [];
}

export function setCreateModel(id) {
  ui.model = ui.model === id ? null : id;
  ui.compactFor = null;
  ui.compactSetting = null;
  ui.compactError = null;
  ui.helperFor = null;
  ui.helperSetting = null;
  ui.helperError = null;
  ui.harness = null;
  ui.blocked = false;
  ui.refusals = [];
  ui.warnings = [];
}

export function setCreateQuery(q) {
  ui.query = String(q ?? "");
}

export function setCreateProvider(p) {
  ui.provider = String(p ?? "all");
}

// ── RENDER ──────────────────────────────────────────────────────────────────

export function renderCreate(board) {
  if (!ui.open) return "";
  const ledger = board.models_ledger ?? null;

  return `
    <div class="modal-scrim" data-create-scrim="1">
      <div class="modal cmodal" role="dialog" aria-modal="true" aria-label="Start a benchmark cell">
        ${frame(board, ledger)}
      </div>
    </div>`;
}

function frame(board, ledger) {
  switch (ui.step) {
    case "b1": return baselineKind(ledger);
    case "b2": return baselineModel(ledger);
    case "bc": return baselineChallenge(board);
    case "b3": return baselineConfirm(ledger);
    case "b4": return launchProgress(board);
    // An unknown step is a map bug; fall back to the first frame.
    default: return baselineKind(ledger);
  }
}

/** Every frame goes through one shell: same geometry, back and CTA placement. */
function shell({ step, branch, title, body, note, back = "‹ back", cta, ctaAttr, ctaOk = true, final = false }) {
  return `
    <div class="cframe${final ? " final" : ""}">
      <div class="chead">
        <span class="cstep">${esc(step)}</span>
        <span class="cbranch">${esc(branch)}</span>
        <span class="spacer"></span>
        <button class="cclose" data-create-cancel="1" aria-label="close">esc</button>
      </div>
      <span class="ctitle">${esc(title)}</span>
      <div class="cbody">${body}</div>
      ${note ? `<span class="cnote">${esc(note)}</span>` : ""}
      ${refusalBlock()}
      <div class="cfoot">
        ${back ? `<button class="cback" data-create-back="1">${esc(back)}</button>` : `<span></span>`}
        <span class="spacer"></span>
        ${cta
          ? `<button class="cta${final ? " final" : ""}" ${ctaAttr} ${ctaOk && !ui.pending ? "" : "disabled"}>${esc(ui.pending ? "…" : cta)}</button>`
          : ""}
      </div>
    </div>`;
}

/**
 * The refusal, above the control that caused it: the machine code (quote this)
 * and the server's own words, never paraphrased.
 */
function refusalBlock() {
  if (!ui.refusal) return "";
  const transport = ui.refusal.code === "transport_failed";
  return `
    <div class="freeze-refusal" role="alert">
      <span class="fr-head">${esc(transport ? "COULD NOT REACH THE CONTROL PLANE" : "THE CONTROL PLANE REFUSED THIS")}</span>
      <span class="fr-code">${esc(ui.refusal.code ?? "no code given")}</span>
      <span class="fr-reason">${esc(ui.refusal.reason ?? "no reason given")}</span>
      <span class="fr-note">${esc(transport
        ? "Nothing was written. The request never arrived — check that the control plane is running, then try again."
        : "Nothing was written. Change a choice above and try again — the store is unchanged.")}</span>
    </div>`;
}

/**
 * One selectable line. `kind` drives the whole visual grammar:
 *   on    picked
 *   off   pickable, not picked
 *   dead  refused, and the refusal is ON the line as its meta text
 *   ghost a non-control (a search box, a statement of fact)
 */
function line({ glyph, text, meta, kind = "off", attr = "" }) {
  return `
    <div class="cline ${esc(kind)}" ${attr}>
      <span class="cglyph">${esc(glyph)}</span>
      <span class="ctext">
        <span class="ct">${esc(text)}</span>
        ${meta ? `<span class="cm">${esc(meta)}</span>` : ""}
      </span>
    </div>`;
}

// ── BASELINE · 1 — local or cloud ───────────────────────────────────────────

function baselineKind(ledger) {
  const cloud = ledger?.cloud ?? null;
  const local = (ledger?.startable ?? []).filter((m) => m.kind === "local");
  const cloudModels = (ledger?.startable ?? []).filter((m) => m.kind === "cloud");

  const body = `
    ${line({
      glyph: ui.kind === "local" ? "●" : "○",
      text: "Local baseline",
      meta: `${local.length} bench alias${local.length === 1 ? "" : "es"} behind the relay proxy · unbilled`,
      kind: ui.kind === "local" ? "on" : "off",
      attr: `data-create-kind="local"`,
    })}
    ${cloudReady(cloud)
      ? line({
          glyph: ui.kind === "cloud" ? "●" : "○",
          text: "Cloud API baseline",
          meta: `${(cloud?.providers ?? []).length} providers · ${cloudModels.length} models · BILLED, ceiling $${Number(cloud?.spend_ceiling_usd ?? 0).toFixed(2)} per cell`,
          kind: ui.kind === "cloud" ? "on" : "off",
          attr: `data-create-kind="cloud"`,
        })
      : line({
          glyph: "✕",
          text: "Cloud API baseline",
          meta: cloud?.can_start_reason ?? "the control plane reports no cloud capability",
          kind: "dead",
        })}`;

  return shell({
    step: "BASELINE · 1",
    branch: "start new baseline",
    title: "Local or cloud?",
    body,
    note: "Cloud routes the cell straight at the vendor and is billed against a per-cell ceiling; local runs on the resident model and is not. Nothing else about the measurement changes.",
    cta: "→",
    ctaAttr: `data-create-next="1"`,
    ctaOk: Boolean(ui.kind),
  });
}

function cloudReady(cloud) {
  return Boolean(cloud) && cloud.can_start === true;
}

// ── BASELINE · 2 — the model under test ─────────────────────────────────────

function baselineModel(ledger) {
  const all = (ledger?.startable ?? []).filter((m) => m.kind === ui.kind);
  const providers = [...new Set(all.map((m) => m.provider).filter(Boolean))];

  const q = ui.query.trim().toLowerCase();
  const shown = all.filter((m) => {
    if (ui.provider !== "all" && m.provider !== ui.provider) return false;
    if (!q) return true;
    return `${m.id} ${m.label ?? ""}`.toLowerCase().includes(q);
  });

  const body = `
    <div class="cfilters">
      <input class="csearch" data-create-query="1" value="${esc(ui.query)}" placeholder="search models…" aria-label="search models">
      ${providers.length > 1
        ? `<select class="cprov" data-create-provider="1" aria-label="filter by provider">
             <option value="all"${ui.provider === "all" ? " selected" : ""}>provider — all</option>
             ${providers.map((p) => `<option value="${esc(p)}"${ui.provider === p ? " selected" : ""}>${esc(p)}</option>`).join("")}
           </select>`
        : ""}
      <span class="cshown">${esc(`${shown.length} shown`)}</span>
    </div>
    <div class="clist">
      ${shown.length
        ? shown.map(modelLine).join("")
        : `<div class="null">${esc(all.length ? "no model matches this filter" : "no model is available on this substrate")}</div>`}
    </div>
    ${ui.kind === "cloud" ? keyLine(ledger?.cloud ?? null) : ""}`;

  return shell({
    step: "BASELINE · 2",
    branch: "start new baseline",
    title: "Pick the model under test",
    body,
    note: "Every Run is a baseline. Baselines with the same fingerprint are averaged — run again any time.",
    cta: "→",
    ctaAttr: `data-create-next="1"`,
    ctaOk: Boolean(ui.model),
  });
}

/**
 * One model. One that cannot be baselined is drawn dead with its reason, never
 * hidden (usually: a cell of it is in flight).
 */
function modelLine(m) {
  const ok = m.can_baseline?.allowed === true;
  const on = ui.model === m.id;
  // The context caveat shows where the model is chosen: a window narrower than the
  // local aliases can end the cell early. Offered anyway; the operator decides.
  const narrow = m.below_advisory_floor === true && Number.isFinite(m.context);
  const meta = ok
    ? [
        m.provider,
        narrow ? `${m.context.toLocaleString()} ctx — may hit the provider ceiling` : null,
        m.resident === true ? "resident" : m.resident === false ? "not resident — loads on first request" : null,
      ]
        .filter(Boolean)
        .join(" · ")
    : (m.can_baseline?.reason ?? "not available");

  return line({
    glyph: ok ? (on ? "●" : "○") : "✕",
    text: m.id,
    meta,
    kind: ok ? (on ? "on" : "off") : "dead",
    attr: ok ? `data-create-model="${esc(m.id)}"` : "",
  });
}

/**
 * The key is reported (presence, source, fingerprint), never requested: it is
 * resolved server-side from the environment or config/cloud.env.
 */
function keyLine(cloud) {
  const k = cloud?.key ?? null;
  if (!k) return "";
  return `
    <div class="ckey ${k.present ? "on" : "bad"}">
      <span class="ckey-head">${esc(k.present ? "API KEY RESOLVES" : "NO API KEY")}</span>
      <span class="ckey-body">${esc(
        k.present
          ? `read from ${k.source === "environment" ? "the control plane's environment" : k.source_detail ?? "the key file"} · fingerprint ${k.fingerprint}`
          : (k.reason ?? "no key could be resolved"),
      )}</span>
      <span class="ckey-note">${esc(
        "Resolved by the control plane and never sent to this browser. There is no field here to type one into.",
      )}</span>
    </div>`;
}

// ── BASELINE · 3 — confirm ──────────────────────────────────────────────────

/**
 * BASELINE · 3 — the challenge. It is what the cell builds and what the gates
 * grade, so it is chosen before the confirmation.
 */
function baselineChallenge(board) {
  // Fire-and-forget, as above.
  refreshChallenges();
  // One ready challenge starts selected; with two or more nothing is pre-picked.
  if (ui.challenge === null) ui.challenge = soleReadyChallenge();
  const picked = ui.challenge ? challengeById(ui.challenge) : null;
  return shell({
    step: "BASELINE · 3",
    branch: "start new baseline",
    title: "Pick the challenge",
    body: renderChallengeList(ui.challenge),
    note:
      "The challenge is what the cell builds and what the gates grade. It is pinned to "
      + "this baseline: every later cell builds the same one.",
    back: "‹ back",
    cta: picked ? `${picked.name.toUpperCase()} →` : "PICK A CHALLENGE",
    ctaAttr: picked ? `data-create-next="1"` : "",
    ctaOk: Boolean(picked),
  });
}

function baselineConfirm(ledger) {
  const m = (ledger?.startable ?? []).find((x) => x.id === ui.model) ?? null;
  const cloud = ledger?.cloud ?? null;
  const isCloud = ui.kind === "cloud";
  const isB = (ui.variant ?? "a") === "b";
  ensureCompactSetting();

  const body = `
    ${line({ glyph: "✓", text: isCloud ? `cloud · ${m?.provider ?? "vendor"}` : "local · relay proxy", meta: isCloud ? (m?.slug ?? "") : "lm studio", kind: "on" })}
    ${line({ glyph: "✓", text: ui.model ?? "no model", meta: m?.label ?? "", kind: "on" })}
    ${isB
      ? line({
          glyph: "✓",
          text: "variant B cell — measured against this model's floor",
          meta: "variant B: the plugin baked into the worker image",
          kind: "on",
        })
      : line({ glyph: "✓", text: "variant A cell — the baseline floor", meta: "this IS the floor; it is measured against nothing", kind: "on" })}
    ${isCloud
      ? line({
          glyph: "$",
          text: `billed · ceiling $${Number(cloud?.spend_ceiling_usd ?? 0).toFixed(2)} for this cell`,
          meta: cloud?.spend_note ?? "",
          kind: "off",
        })
      : ""}
    ${compactLine(ui.compactSetting, ui.compactError)}
    ${helpersLine(ui.helperSetting, ui.helperError)}
    ${harnessLine()}
    ${capabilityLines()}
    ${isB
      ? line({
          glyph: "·",
          text: "compaction must match the floor this is measured against",
          meta: "a delta across a compacted and an uncompacted cell measures compaction, not your change",
          kind: "ghost",
        })
      : line({ glyph: "·", text: "this cell IS the floor", meta: "an A baseline is measured against nothing — it is what everything else is subtracted from", kind: "ghost" })}`;

  return shell({
    step: isB ? "RUN · 1" : "BASELINE · 4",
    branch: isB ? "run against the floor" : "start new baseline",
    title: "Confirm",
    body,
    // No back on the B variant: it was entered from a baseline row.
    back: isB ? null : "‹ back",
    cta: "START →",
    ctaAttr: `data-create-baseline-continue="1"`,
    ctaOk: Boolean(ui.model),
    final: true,
  });
}

const COMPACT_SOURCE = {
  environment: "set in the environment",
  ".env": "set in .env",
  default: "default",
};

/** Where the setting came from, in words. */
function compactSource(c) {
  return COMPACT_SOURCE[c?.source] ?? c?.source ?? "source unknown";
}

/**
 * The compaction setting in force, read-only. The control plane resolves
 * BENCH_COMPACT_ABOVE (environment, then .env, then the default) and the
 * confirmation preview returns the line, window, token count and source; this
 * dialog only states them — the setting is never changed here.
 */
function compactLine(c, error) {
  if (error) {
    return line({
      glyph: "·",
      text: "compaction: not resolved",
      meta: error,
      kind: "ghost",
    });
  }
  if (!c) {
    return line({
      glyph: "·",
      text: "compaction: reading BENCH_COMPACT_ABOVE…",
      kind: "ghost",
    });
  }
  const where = compactSource(c);
  if (c.off === true) {
    return line({
      glyph: "·",
      text: "compaction: off — the session is never compacted",
      meta: where,
      kind: "ghost",
    });
  }
  const tokens = Number.isFinite(Number(c.line_tokens))
    ? ` (${Number(c.line_tokens).toLocaleString()} tokens)`
    : "";
  return line({
    glyph: "·",
    text: `compaction: ${c.line_text}${tokens}, ${where}`,
    kind: "ghost",
  });
}

/**
 * The helpers setting in force, read-only. The control plane resolves
 * BENCH_HELPERS (environment, then .env, then off) and the confirmation preview
 * returns it; this dialog only states it — the setting is never changed here.
 */
function helpersLine(c, error) {
  if (error) {
    return line({
      glyph: "·",
      text: "helpers: not resolved",
      meta: error,
      kind: "ghost",
    });
  }
  if (!c) {
    return line({
      glyph: "·",
      text: "helpers: reading BENCH_HELPERS…",
      kind: "ghost",
    });
  }
  if (c.blocked === true) {
    const first = (c.refusals ?? [])[0] ?? null;
    return line({
      glyph: "✕",
      text: "helpers: refused",
      meta: first?.item
        ? `${first.item}: ${first.message}`
        : "a required harness capability is missing for the helpers setting",
      kind: "dead",
    });
  }
  const where = compactSource(c);
  if (c.off === true) {
    return line({
      glyph: "·",
      text: "helpers: off — the agent works alone",
      meta: where,
      kind: "ghost",
    });
  }
  return line({
    glyph: "·",
    text: `helpers: up to ${c.value} at once`,
    meta: where,
    kind: "ghost",
  });
}

/**
 * The harness's own statement, as the Python reader returned it: name and
 * pinned version, then what it can do. Rendered only — no rule decision here.
 */
function harnessLine() {
  const h = ui.harness;
  if (!h) return "";
  const self =
    h.self_compaction === "reported"
      ? h.self_compacts_at != null
        ? `self-compacts at ${Number(h.self_compacts_at).toLocaleString()} tokens`
        : "self-compaction line unknown"
      : h.self_compaction === "never"
        ? "never self-compacts"
        : "self-compactions not reported";
  const caps = [
    h.reports_size === true ? "reports context size" : "does not report its context size",
    h.can_compact === true ? "can compact" : "cannot compact",
    self,
  ].join(" · ");
  return line({
    glyph: "·",
    text: `harness: ${h.name} ${h.version} — ${caps}`,
    kind: "ghost",
  });
}

/**
 * The capability verdict under the compaction line. A refusal is a dead line
 * (the server refuses START); each warning is a ghost line the operator sees
 * while the run still proceeds. Both come straight from the Python reader.
 */
function capabilityLines() {
  const out = [];
  if (ui.blocked === true) {
    const first = (ui.refusals ?? [])[0] ?? null;
    out.push(
      line({
        glyph: "✕",
        text: first?.item
          ? `harness capability missing: ${first.item}`
          : "harness capability missing",
        meta: first?.message ?? "a required harness capability is missing for the compaction rule",
        kind: "dead",
      }),
    );
  }
  for (const warning of ui.warnings ?? []) {
    out.push(
      line({
        glyph: "⚠",
        text: warning?.message ?? "",
        kind: "ghost",
      }),
    );
  }
  return out.join("");
}

/**
 * Fetch the confirmation preview once per selection, for its `compact`,
 * `helpers`, `harness`, `blocked`, `refusals` and `warnings` fields. The
 * server's own reader resolves the settings and the capability verdict; a
 * refusal or a missing field leaves the rows stating it could not be resolved
 * rather than guessing.
 */
async function loadCompactSetting(want) {
  if (!ui.model || !ui.kind) return;
  try {
    const res = await fetch(`/api/run/preview`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ model: ui.model, variant: ui.variant ?? "a", kind: ui.kind }),
    });
    const data = await res.json().catch(() => null);
    if (ui.compactFor !== want) return;
    if (res.ok && data?.ok !== false) {
      ui.harness = data.harness ?? null;
      ui.blocked = data.blocked === true;
      ui.refusals = Array.isArray(data.refusals) ? data.refusals : [];
      ui.warnings = Array.isArray(data.warnings) ? data.warnings : [];
      if (data.compact) {
        ui.compactSetting = data.compact;
        ui.compactError = null;
      } else {
        ui.compactSetting = null;
        ui.compactError = "the preview returned no compaction setting";
      }
      if (data.helpers) {
        ui.helperSetting = data.helpers;
        ui.helperError = null;
      } else {
        ui.helperSetting = null;
        ui.helperError = "the preview returned no helper setting";
      }
    } else {
      ui.compactSetting = null;
      ui.helperSetting = null;
      ui.harness = null;
      ui.blocked = false;
      ui.refusals = [];
      ui.warnings = [];
      ui.compactError = data?.reason ?? (res.ok ? "the preview returned no compaction setting" : `HTTP ${res.status}`);
      ui.helperError = data?.reason ?? (res.ok ? "the preview returned no helper setting" : `HTTP ${res.status}`);
    }
  } catch (err) {
    if (ui.compactFor !== want) return;
    ui.compactSetting = null;
    ui.helperSetting = null;
    ui.harness = null;
    ui.blocked = false;
    ui.refusals = [];
    ui.warnings = [];
    ui.compactError = String(err?.message ?? err);
    ui.helperError = String(err?.message ?? err);
  }
}

function ensureCompactSetting() {
  const want = `${ui.kind ?? ""}|${ui.model ?? ""}|${ui.variant ?? "a"}`;
  if (ui.compactFor === want) return;
  ui.compactFor = want;
  ui.helperFor = want;
  ui.compactSetting = null;
  ui.compactError = null;
  ui.helperSetting = null;
  ui.helperError = null;
  ui.harness = null;
  ui.blocked = false;
  ui.refusals = [];
  ui.warnings = [];
  void loadCompactSetting(want);
}

// ── LAUNCH (frame BASELINE · 4) ── START runs preflight, preview (which mints
// the token) and start; a refusal lands as a red row in the server's own words.
// Every row is a real observation; one that cannot be observed says so.

/** Preflight is the one gate that runs BEFORE the launch and can refuse it. */
async function runPreflight({ model = null } = {}) {
  const params = new URLSearchParams();
  if (model) params.set("model", model);
  const query = params.toString();
  const res = await fetch(`/api/preflight${query ? `?${query}` : ""}`);
  const data = await res.json().catch(() => null);
  if (!res.ok || !data) throw new Error(`preflight unreadable (HTTP ${res.status})`);
  const failed = (data.checks ?? []).filter((c) => c.status !== "pass");
  return {
    ok: data.verdict === "go" && (data.blocking_failures ?? 0) === 0,
    total: (data.checks ?? []).length,
    failed,
    verdict: data.verdict ?? "unknown",
    ...remedyPlan(failed),
  };
}

/**
 * Which buttons fix a preflight refusal: failures grouped by the custom tool
 * that repairs them. Failures with no tool are still listed.
 */
export function remedyPlan(failed) {
  const byTool = new Map();
  const unfixable = [];
  for (const c of failed) {
    const r = c?.remedy;
    // A tool this installation doesn't have (a bare clone has no dev tools).
    if (!r?.id) {
      unfixable.push(c);
      continue;
    }
    if (!byTool.has(r.id)) byTool.set(r.id, { ...r, checks: [] });
    byTool.get(r.id).checks.push(c);
  }
  return { remedies: [...byTool.values()], unfixable };
}

/**
 * START: preflight (a hard gate), then preview, then start, stopping at the
 * first refusal.
 */
/**
 * Open the confirm frame for a cell, either variant. The B variant gets the same frame
 * so its compaction setting is visible: a different setting from its floor
 * would make the delta measure compaction, not memory.
 */
export function openCellConfirm({ model, kind, variant = "a" } = {}) {
  if (model) { ui.model = model; ui.kind = kind ?? ui.kind; }
  ui.open = true;
  ui.variant = variant;
  ui.compactFor = null;
  ui.compactSetting = null;
  ui.compactError = null;
  ui.helperFor = null;
  ui.helperSetting = null;
  ui.helperError = null;
  ui.harness = null;
  ui.blocked = false;
  ui.refusals = [];
  ui.warnings = [];
  ui.refusal = null;
  ui.launch = null;
  ui.step = "b3";
  ensureCompactSetting();
}

export async function launchCell({ model, kind, variant = null } = {}) {
  // The [+ run] path: the selection comes from a baseline row.
  if (model) { ui.model = model; ui.kind = kind ?? ui.kind; }
  ui.open = true;
  if (variant !== null) ui.variant = variant;
  ui.step = "b4";
  ui.launch = { startedAt: Date.now(), preflight: null, start: null, pid: null };

  try {
    ui.launch.preflight = { state: ROW.running };
    const pf = await runPreflight({ model: ui.model });
    ui.launch.preflight = pf.ok
      ? { state: ROW.pass, detail: `${pf.total} checks passed` }
      : {
          state: ROW.fail,
          detail: `${pf.verdict.toUpperCase()} — ${pf.failed.map((c) => `${c.id ?? c.name}: ${c.detail ?? "failed"}`).join(" · ")}`,
        };
    ui.launch.remedies = pf.ok ? [] : pf.remedies;
    ui.launch.unfixable = pf.ok ? [] : pf.unfixable;
    if (!pf.ok) {
      // Nothing launched: the later rows stay pending, not failed.
      ui.launch.start = { state: ROW.pending, detail: "not attempted — preflight refused" };
      return;
    }

    ui.launch.start = { state: ROW.running };
    const payload = { model: ui.model, variant: ui.variant ?? "a", kind: ui.kind };
    // The challenge: the server refuses an unknown one, or a second challenge on a
    // baseline that already built another.
    if (ui.challenge) payload.challenge = ui.challenge;
    payload.requireTodos = requireTodosOn();
    // Grading machine share, read at send time and recorded with the run.
    payload.graderWorkerTarget = graderWorkerTarget();

    const pv = await fetch(`/api/run/preview`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(payload),
    });
    const pvData = await pv.json().catch(() => null);
    if (!pv.ok || pvData?.ok === false) {
      ui.launch.start = {
        state: ROW.fail,
        detail: `${pvData?.code ?? `HTTP ${pv.status}`}: ${pvData?.reason ?? "the control plane refused these parameters"}`,
      };
      return;
    }

    const res = await fetch(`/api/run/start`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ ...payload, confirm: pvData.token }),
    });
    const data = await res.json().catch(() => null);
    if (!res.ok || data?.ok === false) {
      ui.launch.start = {
        state: ROW.fail,
        detail: `${data?.code ?? `HTTP ${res.status}`}: ${data?.reason ?? "start refused"}`,
      };
      return;
    }

    ui.launch.pid = data.pid ?? null;
    ui.launch.start = { state: ROW.pass, detail: `accepted · pid ${data.pid ?? "?"}` };
  } catch (err) {
    const msg = String(err?.message ?? err);
    if (ui.launch.preflight?.state === ROW.running) ui.launch.preflight = { state: ROW.fail, detail: msg };
    else ui.launch.start = { state: ROW.fail, detail: msg };
  }
}

/**
 * The rows after the launch, derived from the live board (one account of the
 * run). Not yet happened = pending, not failed.
 */
export function launchRows(board) {
  const L = ui.launch;
  if (!L) return [];

  const run = board?.run ?? {};
  const ctl = board?.control?.run ?? null;
  const launched = L.start?.state === ROW.pass;
  const dead = run.state === "failed" || run.state === "complete";

  // Once the launch itself failed nothing downstream was ever attempted.
  const after = (observed, detail, pendingDetail) => {
    if (!launched) return { state: ROW.pending, detail: "not attempted" };
    if (observed) return { state: ROW.pass, detail };
    // The cell ended without this ever being seen — it is not coming.
    if (dead) return { state: ROW.fail, detail: "the cell ended before this was observed" };
    return { state: ROW.running, detail: pendingDetail };
  };

  const suiteTotal = board?.suite?.suite?.total ?? null;

  return [
    { id: "preflight", label: "Preflight", src: "12 checks · control plane", ...(L.preflight ?? { state: ROW.pending }) },
    { id: "launch", label: "Launch accepted", src: "POST /api/run/start", ...(L.start ?? { state: ROW.pending }) },
    {
      id: "harness",
      label: "Harness alive",
      src: "process probe",
      // Start returns ok only after the child survives its startup window.
      ...(!launched
        ? { state: ROW.pending, detail: "not attempted" }
        : ctl && ctl.running === false && !dead
          ? { state: ROW.fail, detail: "the process probe no longer sees the harness" }
          : { state: ROW.pass, detail: `survived startup · pid ${L.pid ?? "?"}` }),
    },
    {
      id: "suite",
      label: "Gate suite enumerated",
      src: "gate-roster.json",
      ...after(
        Number.isFinite(suiteTotal) && suiteTotal > 0,
        `${suiteTotal} gates — the denominator every result is scored against`,
        "the harness enumerates the suite at cell start",
      ),
    },
    {
      id: "session",
      label: "Cell session opened",
      src: "opencode serve",
      ...after(Boolean(run.session_id), `session ${String(run.session_id ?? "").slice(0, 18)}…`, "waiting for the cell to open its session"),
    },
    {
      id: "phase",
      label: "Model responding",
      src: "first phase",
      ...after(Boolean(run.phase), `phase ${run.phase}`, "the model loads on first request — this is the first turn landing"),
    },
  ];
}

/** Whole class names: the style-coverage guard cannot see interpolated suffixes. */
const ROW_CLASS = {
  pending: "ck-row ck-pending",
  running: "ck-row ck-running",
  pass: "ck-row ck-pass",
  fail: "ck-row ck-fail",
  unobserved: "ck-row ck-unobserved",
};

/** One checklist row. The glyph carries the state; colour is never the only cue. */
function checkRow(r) {
  const glyph = {
    pending: `<span class="ck-g ck-pending">·</span>`,
    running: `<span class="ck-g ck-spin"></span>`,
    pass: `<span class="ck-g ck-pass">✓</span>`,
    fail: `<span class="ck-g ck-fail">✗</span>`,
    unobserved: `<span class="ck-g ck-unobs">?</span>`,
  }[r.state] ?? `<span class="ck-g ck-pending">·</span>`;

  return `
    <div class="${ROW_CLASS[r.state] ?? "ck-row ck-pending"}">
      ${glyph}
      <span class="ck-label">${esc(r.label)}</span>
      <span class="ck-src">${esc(r.src)}</span>
      ${r.detail ? `<span class="ck-detail">${esc(r.detail)}</span>` : ""}
    </div>`;
}

/**
 * The way out of a refusal: one button per tool, naming the checks it repairs.
 * A blocked tool is shown disabled with its reason.
 */
function remedyBlock() {
  const remedies = ui.launch?.remedies ?? [];
  const unfixable = ui.launch?.unfixable ?? [];
  if (!remedies.length && !unfixable.length) return "";

  const buttons = remedies
    .map((r) => {
      const wired = r.status === "wired";
      const fixes = r.checks.map((c) => c.name).join(", ");
      return `
        <div class="fx-row">
          <button class="btn sm primary" ${wired ? "" : "disabled"}
            data-preflight-fix="${esc(r.id)}"
            data-preflight-fix-why="${esc(fixes)}">${esc(r.name)}</button>
          <span class="fx-fixes">fixes ${esc(fixes)}</span>
          ${wired ? "" : `<span class="fx-blocked">${esc(r.blocked_reason ?? "this tool is not available from the board")}</span>`}
        </div>`;
    })
    .join("");

  // Named, so pressing the buttons above doesn't read as a promise.
  const rest = unfixable.length
    ? `<div class="fx-manual">No button for: ${esc(
        unfixable.map((c) => c.name).join(", "),
      )} — the reason above says what to do.</div>`
    : "";

  return `
    <div class="fx-block">
      <span class="fx-head">${remedies.length ? "FIX IT FROM HERE" : "NOTHING HERE CAN FIX THIS"}</span>
      ${buttons}
      ${rest}
    </div>`;
}

/** BASELINE · 4 — the launch as it happens. No CTA; CLOSE says what closing does. */
function launchProgress(board) {
  const rows = launchRows(board);
  const failed = rows.find((r) => r.state === "fail") ?? null;
  const done = rows.every((r) => r.state === "pass");

  const head = failed
    ? `<span class="ck-head bad">${esc(failed.id === "preflight" ? "PREFLIGHT REFUSED — NOTHING STARTED" : "SOMETHING FAILED")}</span>`
    : done
      ? `<span class="ck-head ok">RUNNING</span>`
      : `<span class="ck-head">STARTING…</span>`;

  return shell({
    step: "BASELINE · 5",
    branch: ui.model ? esc(ui.model) : "start new baseline",
    title: "Launch",
    body: `
      ${head}
      <div class="ck-list">${rows.map(checkRow).join("")}</div>
      ${failed && failed.id === "preflight" ? remedyBlock() : ""}
`,
    // Back would return to a confirmation for a cell that is already running.
    back: null,
    note:
      failed && failed.id === "preflight"
        ? ((ui.launch?.remedies ?? []).length
            ? "No cell was started. Press the button below — it opens the ☰ menu at the refresh that fixes it — press run there, then start again."
            : "No cell was started. Fix what preflight named, then start again.")
        : "Closing this leaves the run alone — the cell keeps going and the board tracks it from here.",
    cta: "CLOSE",
    ctaAttr: `data-create-cancel="1"`,
    ctaOk: true,
    final: true,
  });
}
