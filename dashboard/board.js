// BENCH BOARD — RENDERER. Dependency-free vanilla JS (no CDN: the board must
// work offline).
//
// Render rules:
//  - null is a designed state; unobserved, unwired and zero stay distinct.
//  - Correctness and efficiency are two axes, never blended into one number.
//  - A stopped cell never implies motion.
//  - No information only on hover — but for PROGRESS, which is a picture by the
//    operator's wish: its details are on the block pointed at (panels/progress.js).

// The board is PUSHED over SSE (see connect()). There is no poll interval.

// ── formatting ───────────────────────────────────────────────────────────────

/** The single null renderer. Everything null-ish flows through here. */
export function nul(kind = "unobserved") {
  return `<span class="null">${kind}</span>`;
}

export function pct(x, digits = 0) {
  if (x === null || x === undefined || !Number.isFinite(x)) return null;
  return `${(x * 100).toFixed(digits)}%`;
}

export function dur(s) {
  if (s === null || s === undefined || !Number.isFinite(s)) return null;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = Math.floor(s % 60);
  return h > 0
    ? `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}`
    : `${m}:${String(sec).padStart(2, "0")}`;
}

export function tok(n) {
  if (n === null || n === undefined || !Number.isFinite(n)) return null;
  if (n >= 1000000) return `${(n / 1000000).toFixed(1)}M`;
  if (n >= 1000) return `${Math.round(n / 1000)}K`;
  return String(n);
}

/** Escape everything that reaches the DOM. Error strings are model output. */
export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

export function clip(s, n) {
  const t = String(s ?? "");
  return t.length <= n ? t : `${t.slice(0, n - 1)}…`;
}

// ── state ────────────────────────────────────────────────────────────────────

// LIVE BINDING, exported for board-actions.js: reassigned ONLY here, by the
// stream handlers below; the action module reads it and never writes it.
export let board = null;
let lastError = null;
let consecutiveErrors = 0;

// ── THE LIVE STREAM ── pushed over SSE (EventSource reconnects by itself). The
// last good board always stays up; a dropped stream marks the top bar stale.

/** High-water mark of events this client has rendered. Resumes a reconnect. */
let eventCursor = 0;
/** The accumulated event window, mirrored from the pushed deltas. */
let eventRows = [];
const EVENT_WINDOW_CAP = 400;

// Pin grading rows (user/harness) so their chips stay filterable; the cap
// applies to the five agent kinds. Same predicate as the server-side window in
// control/board/sources/control-plane.mjs (the browser cannot import it).
function capWindow(rows, cap) {
  const pinned = [];
  const rest = [];
  for (const r of rows) (r.kind === "user" || r.kind === "harness" ? pinned : rest).push(r);
  if (rest.length <= cap) return rows;
  const kept = rest.slice(rest.length - cap);
  return [...pinned, ...kept].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0));
}

let stream = null;

// ── TUI MIRROR CELL ── which cell's terminal the mirror follows: the cell
// the strip points at (panels/cells.js activeCell), by its address
// `<run_dir>::<sequence_index>` — the key every per-cell read uses. It was the
// control-plane ledger run_id, which exists only in that process's memory: an
// ended cell, a CLI launch, or any cell after a control-plane restart had
// none, and a missing key fell back to "the newest cell" — another cell's
// terminal under this one's name. No cell, no mirror.
let selectedTuiCell = null;
/** The helper of that cell being watched, or null: its main agent (panels/helpers.js). */
let selectedTuiHelper = null;

/** The cell address this client's TUI subscription is keyed on, or null. */
export function tuiCell() {
  return selectedTuiCell;
}

/** The helper of that cell being watched, or null for its main agent. */
export function tuiHelper() {
  return selectedTuiHelper;
}

/** A cell's address, or null when it has none. */
export function cellKey(c) {
  if (!c || typeof c.run_dir !== "string" || !c.run_dir) return null;
  if (!Number.isInteger(c.sequence_index) || c.sequence_index < 0) return null;
  return `${c.run_dir}::${c.sequence_index}`;
}

/**
 * Point the mirror at one cell (null = none), and in it at a helper (null = its main
 * agent). A change resubscribes, so the server regroups this client under the new one,
 * and drops the terminal on screen — it belongs to the one being left.
 */
export function setTuiCell(key, helper = null) {
  const next = key || null;
  if (next === selectedTuiCell && helper === selectedTuiHelper) return;
  selectedTuiCell = next;
  selectedTuiHelper = helper;
  if (board) board.tui = null;
  resubscribe();
}

/**
 * The subscription URL, pure and exported for tests. `tui=1` (the TUI MIRROR
 * tab is selected) opts into full terminal frames; otherwise only the mirror's
 * status is sent. `cell` keys the mirror to one cell; absent = none. `helper` keys it to
 * one of that cell's helpers; absent = its main agent.
 */
export function streamUrl(cursor, wantsTui, cell, helper = null) {
  const tui = wantsTui ? "&tui=1" : "";
  const key = cell ? `&cell=${encodeURIComponent(cell)}` : "";
  const who = cell && helper ? `&helper=${encodeURIComponent(helper)}` : "";
  return `/api/stream?since=${cursor}${tui}${key}${who}`;
}

/**
 * Reconnect the stream when the subscription changes (the TUI tab opening or
 * closing, or the mirrored cell changing). The cursor is kept, so no event is
 * replayed or skipped.
 */
export function resubscribe() {
  if (stream) {
    stream.close();
    stream = null;
  }
  connect();
}

function connect() {
  // Guarded like the boot block below: this module is also a library that panel
  // tests import under Node, where setTuiCell still runs.
  if (typeof EventSource === "undefined") return;
  // Resume from the cursor; the subscription carries the TUI tab and the cell.
  stream = new EventSource(streamUrl(eventCursor, true, selectedTuiCell, selectedTuiHelper));

  stream.addEventListener("board", (msg) => {
    try {
      const next = JSON.parse(msg.data);
      // Event rows live on the client; the server strips them from board frames.
      board = next;
      board.events = board.events ? { ...board.events, events: eventRows } : null;
      lastError = null;
      consecutiveErrors = 0;
      render();
    } catch (err) {
      console.error("board frame failed to parse:", err);
    }
  });

  // ── PATCH ── only the sections that changed. Merged by key, wholesale within a
  // key (each section comes from one source). null means the section is gone.
  stream.addEventListener("patch", (msg) => {
    if (!board) return; // no baseline to patch onto; the board frame comes first
    try {
      const patch = JSON.parse(msg.data);
      for (const [k, v] of Object.entries(patch)) {
        // Dotted keys are split sections (see granularSignatures); `parent.__rest`
        // carries whatever was not split out.
        if (k.includes(".")) {
          // Split at the FIRST dot only: a by_cell child is a cell address.
          const dot = k.indexOf(".");
          const parent = k.slice(0, dot);
          const child = k.slice(dot + 1);
          if (!board[parent] || typeof board[parent] !== "object") board[parent] = {};
          if (child === "__rest") {
            board[parent] = { ...board[parent], ...(v ?? {}) };
          } else if (v === null && parent === "by_cell") {
            delete board[parent][child]; // the cell left the strip
          } else {
            board[parent][child] = v;
          }
          continue;
        }
        if (k === "events") {
          // Ring metadata may change; the rows are the client's own window.
          board.events = v ? { ...v, events: eventRows } : null;
          continue;
        }
        if (k === "tui_rows") {
          // Row splice: only changed terminal rows arrive. With no frame to splice into,
          // the splice is dropped; the server sends a full frame next. A splice for
          // any screen but the selected one is late traffic from a switch: dropped.
          if (v?.cell !== selectedTuiCell || (v.helper ?? null) !== selectedTuiHelper) continue;
          if (!board.tui?.frame) continue;
          const frame = board.tui.frame.slice();
          for (const [i, row] of v.rows ?? []) frame[i] = row;
          board.tui = { ...board.tui, ...(v.meta ?? {}), frame };
          continue;
        }
        if (k === "tui") {
          if (v && v.cell !== undefined && (v.cell !== selectedTuiCell || (v.helper ?? null) !== selectedTuiHelper)) continue;
          board.tui = v;
          continue;
        }
        board[k] = v;
      }
      lastError = null;
      consecutiveErrors = 0;
      render();
    } catch (err) {
      console.error("patch frame failed to parse:", err);
    }
  });

  stream.addEventListener("events", (msg) => {
    try {
      const { events: fresh = [], cursor } = JSON.parse(msg.data);
      if (!fresh.length) return;
      // The ring re-based (control plane restarted): discard the window and rebuild
      // from the replayed delta rather than splicing two rings together.
      const rebased = typeof cursor === "number" && eventCursor > 0 && cursor < eventCursor;
      if (rebased) eventRows = [];
      eventRows = [...eventRows, ...fresh];
      eventRows = capWindow(eventRows, EVENT_WINDOW_CAP);
      eventCursor = fresh[fresh.length - 1].seq ?? (rebased ? 0 : eventCursor);
      if (typeof cursor === "number" && cursor > eventCursor) eventCursor = cursor;
      if (board) {
        board.events = board.events ? { ...board.events, events: eventRows } : null;
        // The feed paints itself out of band; an event frame needs no full render.
        try { paintFeed(board); } catch (err) { console.error("feed paint failed:", err); }
        try { paintBackend(); } catch (err) { console.error("backend feed paint failed:", err); }
      }
    } catch (err) {
      console.error("events frame failed to parse:", err);
    }
  });

  stream.addEventListener("error", (msg) => {
    // A server `error` frame (with a reason) vs EventSource's own transport error.
    if (msg?.data) {
      try {
        lastError = JSON.parse(msg.data).reason ?? "server reported an error";
      } catch {
        lastError = "server reported an error";
      }
    } else {
      lastError = "stream disconnected — reconnecting";
    }
    consecutiveErrors += 1;
    // EventSource reconnects on its own; the board keeps its last good state.
    render();
  });

  stream.addEventListener("open", () => {
    consecutiveErrors = 0;
    lastError = null;
  });
}

// ── render ───────────────────────────────────────────────────────────────────

import { renderTopbar, renderProvenance } from "./panels/chrome.js";
import { openReset, closeReset, isResetOpen } from "./panels/treereset.js";
import {
  debounced,
  graderWorkerTarget,
  setGraderWorkerTarget,
} from "./panels/switches.js";
import {
  openTools,
  closeTools,
  isToolsOpen,
  toggleToolDetail,
  setToolArg,
  observeToolJobs,
} from "./panels/tools.js";
import {
  openRestore,
  closeRestore,
  clearSelection,
  isRestoreOpen,
} from "./panels/restore.js";
import { renderLiveView } from "./panels/liveview.js";
import { bindProgress, paintPoint, renderProgress } from "./panels/progress.js";
import { renderBuild, paintBuild } from "./panels/build.js";
import { fitTopRow } from "./panels/fit.js";
import { renderResults, toggleResult } from "./panels/results.js";
import {
  renderLive,
  paintFeed,
  paintBackend,
  toggleKind,
  clearKinds,
  setFeedTab,
  toggleBackendSource,
  toggleBackendLevel,
  clearBackendFilters,
  jumpToLive,
  feedExportText,
  feedExportLabel,
} from "./panels/live.js";
import { renderCells, setSelectedCell, selectedCell, observeCellStrip, activeCell } from "./panels/cells.js";
import { pickHelper, pickedHelper } from "./panels/helpers.js";
import {
  closeStart,
  isStartOpen,
  onStartChange,
  openStart,
  startAct,
  startClickedElsewhere,
  startEnter,
  startEscape,
  startField,
} from "./panels/start.js";
import { disarmStop } from "./panels/runstart.js";
import {
  askDetach, cancelDetach, isDetachConfirming, paintTui, fitTui,
} from "./panels/tui.js";
import { renderOverlay } from "./overlay.js";
import { patch } from "./dom.js";
// Network acts live in board-actions.js; state and render stay here.
import {
  doPreviewStop,
  doCommitStop,
  doToggleDevMode,
  doLoadTools,
  doRunTool,
  doArchiveHistorical,
  detachTui,
  doLoadBackups,
  doArmRestore,
  doCommitRestore,
  doArmReset,
  doCommitReset,
} from "./board-actions.js";

function render() {
  const root = document.getElementById("root");

  if (!board) {
    patch(root, `
      <div class="topbar"><span class="pulse pulse-stopped"></span>
        <span class="spacer"></span>
        <span class="chip dimchip">connecting to feed…</span></div>
      <div style="display:flex;align-items:center;justify-content:center;padding:80px 0">
        <div style="text-align:center">
          <div class="kick" style="margin-bottom:10px">no board yet</div>
          <div class="null">${esc(lastError ?? "waiting for /api/board")}</div>
        </div>
      </div>`);
    return;
  }

  // The page follows the run the strip points at, selected or default.
  followActiveCell(board, render);
  // Every panel below draws the strip's cell: the board with that cell's view
  // laid over it. The board itself carries no cell's state.
  const view = cellView(board);

  // Panel order: which run; how far it is, first and whole on the first screen;
  // the agent and its build beside each other; every run with its result; the live
  // cell; provenance.
  // patch() morphs the tree in place, so scroll, focus and selection survive.
  patch(root, `
    <div class="shell">
      ${renderTopbar(view, { stale: consecutiveErrors > 0, lastError })}
      ${renderCells(view)}
      ${renderProgress(view)}
      <div class="axes-row">
        ${renderLiveView(view)}
        ${renderBuild(view)}
      </div>
      ${renderResults(board)}
      ${renderLive(view)}
      ${renderProvenance(view)}
    </div>
  `);
  // One screen: the row's height and its two cards' widths, solved from the window.
  try { fitTopRow(); } catch (err) { console.error("top row fit failed:", err); }

  // After the swap: the feed and overlay paint separately. Each is wrapped so a
  // throw costs that surface, never the board, and is printed.
  try { paintFeed(view); } catch (err) { console.error("feed paint failed:", err); }
  try { paintBackend(); } catch (err) { console.error("backend feed paint failed:", err); }
  try { renderOverlay(view); } catch (err) { console.error("overlay failed:", err); }
  // Tool jobs (the drawer's refresh buttons): the elapsed ticker, and the page
  // reload a successful board refresh asks for. Schedules only, never paints.
  try { observeCellStrip(); } catch (err) { console.error("cell strip observe failed:", err); }
  try { observeToolJobs(view); } catch (err) { console.error("tool-job observe failed:", err); }
  // The TUI mirror is painted by xterm.js into a data-preserve node (like the
  // feed) and sized so 130 columns fill the card.
  try { paintTui(view); } catch (err) { console.error("tui paint failed:", err); }
  try { paintBuild(view); } catch (err) { console.error("build paint failed:", err); }
  try { paintPoint(); } catch (err) { console.error("progress point failed:", err); }

}

/**
 * The board as ONE CELL sees it: board-wide sections as they are, and the
 * strip's active cell's own view (run, live, suite, honesty — from
 * board.by_cell for a current cell, from the archived-view cache for an
 * archived run) laid over them; `run` merges, so the board-wide org stays, and
 * the model is the card's own: runs of several models go side by side. No active
 * cell, or a cell with no view yet: those sections are absent and every panel says
 * so — never another cell's. Pure over the board and the cache; exported for tests.
 */
export function cellView(b) {
  const active = activeCell(b);
  const key = cellKey(active);
  const archived = active?.archived === true;
  const load = archived && key !== null ? runViews.get(key) ?? null : null;
  const own = archived ? (load?.state === "ready" ? load.view : null) : key ? b?.by_cell?.[key] ?? null : null;
  const view = { ...b };
  for (const k of ["live", "suite", "timeline"]) view[k] = own?.[k] ?? null;
  view.run = { ...(b?.run ?? {}), ...(own?.run ?? {}) };
  if (active) view.run.model = active.model ?? null;
  // A live card is a run that is starting, whether or not its control-plane
  // state has caught up yet — kept off `run.state` so only PROGRESS reads it.
  view.active_live = active?.status === "live";
  // The cell's transport honesty over the board-wide view.
  view.honesty = { ...(b?.honesty ?? {}), ...(own?.honesty ?? {}) };
  view.cell_sources = own?.sources ?? null;
  // An archived run's view while it loads, or why it could not: the wall
  // states it rather than drawing an absence. null for anything loaded.
  view.run_view = !archived || load?.state === "ready"
    ? null
    : key === null
      ? { state: "failed", reason: "the card carries no run_dir::sequence_index address to fetch" }
      : load ?? { state: "loading" };
  // The mirror follows current cells only (followActiveCell): an archived run
  // has no session, and frames still arriving belong to the cell the stream
  // stayed on — never drawn under this run's name.
  if (archived) view.tui = null;
  return view;
}

/** Exported for board-actions.js — every handler repaints through this. */
export { render };

// ── interaction ── one delegated listener on `document`; elements carry
// data-* hooks, because patch() may replace nodes. Bound by the boot guard, not at
// import, so panels (and their tests) can import this module under Node.
function bindInteraction() {
  document.addEventListener("click", onClick);
  // Resizing changes the font size that fits 130 columns; refit while dragging.
  window.addEventListener("resize", () => { try { fitTopRow(); fitTui(); } catch { /* the board never dies for the mirror */ } });
  // `change` covers the selects; `input` covers the typed fields (the start screen,
  // tool args).
  document.addEventListener("change", onRunSel);
  document.addEventListener("input", onRunSel);
  document.addEventListener("keydown", onKeydown);
  bindProgress();
  onStartChange(render);
}

// ── ARCHIVED RUN VIEWS ── the client's own, so they live OUTSIDE the board.
//
// by_cell is built server-side for the CURRENT tree only; an archived run's
// view comes from /api/run-view. It was cached INTO board.by_cell, and every
// stream (re)connect sends a full "board" frame that replaces the board —
// selecting a run re-keyed the TUI mirror, which reconnects — so the wall drew
// the run's gates, then emptied, and the mirror blanked: the flash on every
// card switch. A completed run never changes: its view is fetched ONCE per
// page load and kept here, where no frame or patch can reach it.

/** cell address → { state: "loading" } | { state: "ready", view } | { state: "failed", reason } */
const runViews = new Map();

/** One archived run's load state, or null when it was never requested. */
export function runViewEntry(key) {
  return runViews.get(key) ?? null;
}

/**
 * Fetch one archived run's view unless this page already holds it, is
 * fetching it, or recorded why it could not. Returns the settling promise, or
 * null when nothing was started; the caller repaints when it settles.
 * Same-origin like every board read: the dashboard relays /api/* to the
 * control plane, the only process that reads run files.
 */
export function loadRunView(card) {
  const key = cellKey(card);
  if (key === null || runViews.has(key)) return null;
  runViews.set(key, { state: "loading" });
  const url =
    `/api/run-view?run_dir=${encodeURIComponent(card.run_dir)}` +
    `&sequence_index=${encodeURIComponent(card.sequence_index)}`;
  return fetch(url)
    .then(async (res) => {
      // A relay error page is not JSON; its status is the reason then.
      const data = await res.json().catch(() => null);
      if (!res.ok || data?.ok !== true || !data.view) {
        throw new Error(data?.reason ?? `HTTP ${res.status}`);
      }
      runViews.set(key, { state: "ready", view: data.view });
    })
    .catch((err) => {
      runViews.set(key, { state: "failed", reason: String(err?.message ?? err) });
      console.error("run-view fetch failed:", err);
    });
}

/** Forget a FAILED load so the next render fetches again. A view is kept. */
export function retryRunView(key) {
  if (runViews.get(key)?.state === "failed") runViews.delete(key);
}

/**
 * Point the page at the strip's active run: an archived run's view loads
 * (once); a current cell's terminal is mirrored. An archived run ended before
 * this page could mirror it, so selecting one leaves the stream's
 * subscription where it is — re-keying reconnects the stream, and a reconnect
 * replays the whole board and blanks the mirror only to show "no session".
 * Returns the pending load, if one started; `repaint` runs when it settles.
 */
export function followActiveCell(b, repaint) {
  const active = activeCell(b);
  if (active?.archived === true) return loadRunView(active)?.then(repaint) ?? null;
  const key = cellKey(active);
  setTuiCell(key, pickedHelper(key, b?.by_cell?.[key]?.timeline));
  return null;
}

function onClick(e) {
  if (startClickedElsewhere(e.target)) render();
  const t = e.target.closest("[data-kind],[data-clearkinds],[data-feedtab],[data-bsource],[data-blevel],[data-bclear],#evjump,[data-tui-detach],[data-tui-detach-yes],[data-tui-cancel],[data-feed-copy],[data-reset-open],[data-reset-confirm],[data-reset-cancel],[data-reset-scrim],[data-restore-open],[data-restore-pick],[data-restore-confirm],[data-restore-back],[data-restore-cancel],[data-restore-scrim],[data-preflight-fix],[data-tools-open],[data-tools-close],[data-tools-scrim],[data-tool-detail],[data-tool-run],[data-archive-historical],[data-stop-open],[data-stop-confirm],[data-stop-cancel],[data-devmode-set],[data-gradertarget-set],[data-cell-pick],[data-helper],[data-start],[data-start-open],[data-start-scrim],[data-result]");
  if (!t) return;

  if (t.dataset.feedtab) { setFeedTab(t.dataset.feedtab); render(); return; }
  if (t.dataset.bsource) { toggleBackendSource(t.dataset.bsource); render(); return; }
  if (t.dataset.blevel) { toggleBackendLevel(t.dataset.blevel); render(); return; }
  if (t.dataset.bclear) { clearBackendFilters(); render(); return; }
  if (t.dataset.clearkinds) { clearKinds(); render(); return; }
  if (t.dataset.kind) { toggleKind(t.dataset.kind); render(); return; }
  if (t.hasAttribute("data-helper")) { pickHelper(cellKey(activeCell(board)), t.dataset.helper); render(); return; }
  if (t.id === "evjump") { jumpToLive(); return; }
  // The terminal frame is withheld unless asked for, so this reconnects with tui=1.
  if (t.hasAttribute("data-tui-detach")) { askDetach(); render(); return; }
  if (t.hasAttribute("data-tui-detach-yes")) { void detachTui(); return; }
  if (t.hasAttribute("data-tui-cancel")) { cancelDetach(); render(); return; }

  // ── THE START SCREEN ── panels/start.js holds its state and does its own asking.
  if (t.hasAttribute("data-start-open")) { openStart(); render(); return; }
  if (t.hasAttribute("data-start")) { void startAct(t); return; }
  if (t.hasAttribute("data-start-scrim")) { if (e.target === t) { closeStart(); render(); } return; }

  // ── PREFLIGHT REFUSED → THE TOOL THAT FIXES IT ── the start screen closes
  // first (it would render over the drawer); nothing in it is left to decide.
  if (t.dataset.preflightFix) {
    closeStart();
    openTools({ focus: t.dataset.preflightFix, reason: t.dataset.preflightFixWhy || null });
    render();
    void doLoadTools();
    return;
  }

  if (t.hasAttribute("data-tools-open")) {
    if (isToolsOpen()) { closeTools(render); render(); return; }
    // Opening loads the registry immediately.
    openTools();
    render();
    void doLoadTools();
    return;
  }
  if (t.hasAttribute("data-tools-close") || (t.hasAttribute("data-tools-scrim") && e.target === t)) {
    closeTools(render);
    render();
    return;
  }
  if (t.dataset.toolDetail) { toggleToolDetail(t.dataset.toolDetail); render(); return; }
  if (t.dataset.toolRun) {
    // A tool has side effects: a double-click would be two runs.
    if (debounced(`tool:${t.dataset.toolRun}`)) return;
    void doRunTool(t.dataset.toolRun);
    return;
  }
  // ARCHIVE HISTORICAL — one press, no confirm: the record is kept, only the
  // root it lives under changes. A double-click would be two moves.
  if (t.hasAttribute("data-archive-historical")) {
    if (debounced("archive:historical")) return;
    void doArchiveHistorical();
    return;
  }

  // Debounced: a switch is a thing people double-tap.

  // MACHINE SHARE — how much of the grading machine to use. Changes how long
  // grading takes, never what it reports. Sent with the next launch.
  if (t.dataset.gradertargetSet) {
    if (debounced("gradertarget")) return;
    setGraderWorkerTarget(Number(t.dataset.gradertargetSet));
    render();
    return;
  }

  if (t.dataset.devmodeSet) {


    // Debounced like the switches above.





    if (debounced("devmode")) return; void doToggleDevMode(t.dataset.devmodeSet); return; }

  // ── STOP ── preview, then confirm.
  if (t.hasAttribute("data-stop-open")) { void doPreviewStop(); return; }
  if (t.hasAttribute("data-stop-cancel")) { disarmStop(); render(); return; }
  if (t.hasAttribute("data-stop-confirm")) { void doCommitStop(); return; }

  // ── RESTORE ── opening loads the list immediately.
  if (t.hasAttribute("data-restore-open")) { openRestore(); render(); void doLoadBackups(); return; }
  if (t.dataset.restorePick) { void doArmRestore(t.dataset.restorePick); return; }
  if (t.hasAttribute("data-restore-confirm")) { void doCommitRestore(); return; }
  if (t.hasAttribute("data-restore-back")) { clearSelection(); render(); return; }
  if (t.hasAttribute("data-restore-cancel") || (t.hasAttribute("data-restore-scrim") && e.target === t)) {
    closeRestore();
    render();
    return;
  }

  if (t.hasAttribute("data-reset-open")) { openReset(); render(); void doArmReset(); return; }
  if (t.hasAttribute("data-reset-confirm")) { void doCommitReset(); return; }
  if (t.hasAttribute("data-reset-cancel") || (t.hasAttribute("data-reset-scrim") && e.target === t)) {
    closeReset();
    render();
    return;
  }

  // ── RUN STRIP ── which run the board is about, selected by its cell address
  // (`<run_dir>::<seq>`), so an ARCHIVED run selects like any other. Local view
  // state plus at most one read: it starts nothing. The selection is immediate;
  // render follows it (followActiveCell) — an archived run's view loads once and
  // is kept, a current cell's is already in by_cell.
  // Clicking the selected card again clears back to "follow the live cell", so
  // the strip is never a state the operator is stuck in. A void run selects
  // like any other — it is where they find out why it died.
  if (t.dataset.cellPick !== undefined) {
    const key = t.dataset.cellPick;
    if (selectedCell() === key) {
      setSelectedCell(null);
      render();
      return;
    }
    const card = (board?.runs?.list ?? []).find((c) => cellKey(c) === key);
    // The card left the board between render and click: nothing to select.
    if (!card) return;
    // Selecting a run whose view failed to load is the retry.
    if (card.archived) retryRunView(key);
    setSelectedCell(key);
    render();
    return;
  }
  // ── RUNS ── a line shows its whole fingerprint; which run the page shows is the
  // cards' job alone.
  if (t.dataset.result) { toggleResult(t.dataset.result); render(); return; }
  // ── COPY RAW EVENTS ── success and failure are written into the card; the
  // clipboard gives no feedback of its own.
  if (t.hasAttribute("data-feed-copy")) {
    const note = document.getElementById("feed-copy-note");
    const say = (msg) => { if (note) note.textContent = msg; };
    try {
      const text = feedExportText(board);
      if (!text) { say("nothing to copy — the feed is empty."); return; }
      navigator.clipboard.writeText(text)
        .then(() => say(`copied — ${feedExportLabel(board)}`))
        .catch((err) => say(`copy refused by the browser — ${String(err?.message ?? err)}`));
    } catch (err) {
      say(`copy failed — ${String(err?.message ?? err)}`);
    }
    return;
  }
}

function onRunSel(e) {
  // Inputs re-render on every keystroke; patch() keeps the node, so half-typed
  // values and the caret survive.
  const ta = e.target.closest("[data-tool-arg]");
  if (ta) { setToolArg(ta.dataset.toolArg, ta.dataset.argName, e.target.value); return; }
  // Both kinds of field say every change with "input"; "change" would say it twice.
  const field = e.type === "input" && e.target.closest("[data-start-field]");
  if (field) startField(field);
}

function onKeydown(e) {
  if (e.key === "Enter" && isStartOpen()) {
    const act = startEnter(e.target);
    if (act) { e.preventDefault(); void startAct(act); }
    return;
  }
  if (e.key !== "Escape") return;
  // Escape closes what is on top: this order mirrors the overlay's paint order.
  if (isResetOpen()) { closeReset(); render(); return; }
  if (isRestoreOpen()) { closeRestore(); render(); return; }
  if (isStartOpen()) { startEscape(); render(); return; }
  if (isDetachConfirming()) { cancelDetach(); render(); return; }
  // The drawer is the bottom of the stack.
  if (isToolsOpen()) { closeTools(render); render(); }
}

/**
 * Can the board act right now? Every control request is same-origin: the
 * dashboard relays it to the control plane on this machine's loopback. So the
 * only question is whether the dashboard's last read of the control plane
 * succeeded — `board.control` is rebuilt every tick and is null when it failed.
 * One answer, used by every control path, so no two buttons disagree.
 */
export function controlReachability(b) {
  if (b?.control) return { ok: true, code: null, reason: null };
  const src = (b?.sources ?? []).find((x) => x.id === "control-plane");
  return {
    ok: false,
    code: "control_plane_unreachable",
    reason: src?.reason ?? "the control plane is not running, or the dashboard was started without it.",
  };
}

// First paint, then the stream, so the board is never blank while it connects.
// Guarded on document/EventSource because this module is also a library that
// panel tests import under Node.
if (typeof document !== "undefined" && typeof EventSource !== "undefined") {
  bindInteraction();
  render();
  connect();
}
