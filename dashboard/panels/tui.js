// PANEL: TUI MIRROR — the third tab of the transfer-curve card.
//
// The running cell's terminal (a 40×130 grid from control/tui.mjs), drawn by
// xterm.js at a font size solved so 130 columns fill the card (fitTui).
// Strictly read-only: nothing here can write to the PTY.
// Non-live states are not errors: starting (first paint ~10s), failed (verbatim
// reason), silent (attached, no output — nothing drawn moving), exited (last
// frame held and labelled). DETACH & CLOSE kills the mirror for good (the cell
// keeps running) and says so.

import { cellKey, esc } from "../board.js";
import { activeCell } from "./cells.js";
import { helperName, pickedHelper, renderCrew, used } from "./helpers.js";
import { renderStartupFeed, startupFeed } from "./startup.js";
import { fmtClock } from "./clock.js";

/** Must match control/tui.mjs (drift-guarded). */
export const TUI_ROWS = 40;
export const TUI_COLS = 130;
// No pixel metrics here: the terminal measures its own font (fitTui).

let confirming = false;

export function askDetach() {
  confirming = true;
}
export function cancelDetach() {
  confirming = false;
}
export function isDetachConfirming() {
  return confirming;
}

/**
 * The body of the TUI MIRROR tab. Selecting the tab is also what subscribes
 * to terminal frames (?tui=1 in board.js).
 */
export function renderTuiBody(board) {
  const t = board.tui ?? null;
  const status = t?.status ?? null;
  const cell = cellKey(activeCell(board));
  const pickedId = pickedHelper(cell, board.timeline);
  const helper = pickedId !== null;
  const mode = tuiMode(t);

  return `
    <div class="tui-mirror">
      ${mirrorHead(t, mode)}
      <div class="tui-split">
        ${mode === "screen" ? mirrorScreen(board, t, status, helper) : mode === "text" ? textScreen(board, t, pickedId) : noneScreen(t)}
        ${renderCrew(board, cell)}
      </div>
      ${helper || mode !== "screen" ? "" : mirrorFoot(board, t, status)}
    </div>
    ${confirming ? confirmModal() : ""}`;
}

/**
 * The startup feed yields once a real frame has painted (never on a timer),
 * and comes back on failed/exited;
 * silent counts as live.
 */
function terminalHasPainted(t, status) {
  return Boolean(t?.frame) && (status === "live" || status === "silent");
}

// ── THE TAB HEAD ── the brand and whether frames are arriving. Nothing else.
//
// WHAT WAS HERE AND WHY IT WENT. The head carried the terminal's dimensions,
// the run_id, the pty session (twice, through two code paths), the model, the
// variant, a cell <select>, a standing READ-ONLY claim and a DETACH & CLOSE
// button. Every one of those is now either shown by the cell strip or is
// chrome restating a constant:
//
//   cols × rows      fixed by the mirror, never varies, never actionable
//   run / pty id     the strip says which cell; the ids are addressing
//   model · variant  identical across a batch — it cannot tell cells apart
//   the <select>     replaced by the strip, which is the selector now
//   READ-ONLY        always true; a label that never changes carries nothing
//
// The status word stays because it is the one thing here that is a FACT about
// right now: whether frames are arriving, and how stale the last one is.
function mirrorHead(t, mode) {
  const stat = mode === "screen"
    ? statusWord(t, t?.status ?? null)
    : mode === "text"
      ? textStatusWord(t)
      : `<span class="muted">no screen</span>`;
  return `
    <div class="tui-head">
      <span class="tui-brand">▌TUI MIRROR</span>
      <span class="tui-stat">${stat}</span>
      <span class="spacer"></span>
    </div>`;
}


function statusWord(t, status) {
  if (!t) return `<span class="null">not attached</span>`;
  if (status === "live") {
    const age = t.last_data_at ? Math.round((Date.now() - t.last_data_at) / 1000) : null;
    return `<span class="bright">live</span>${age !== null ? ` · ${esc(String(age))}s` : ""}`;
  }
  if (status === "starting") return `<span class="muted">attaching…</span>`;
  if (status === "failed") return `<span class="danger">failed</span>`;
  if (status === "silent") return `<span class="muted">silent</span>`;
  if (status === "reconnecting") return `<span class="muted">reconnecting…</span>`;
  if (status === "exited") return `<span class="muted">exited</span>`;
  if (status === "detached") return `<span class="muted">detached</span>`;
  // A live screen whose mirror is still attaching (or an absent/unrecognized
  // status) shows an in-progress word — never "status unobserved".
  return `<span class="muted">attaching…</span>`;
}

// ── THE SCREEN ── a plain block at the card's width; fitTui() sizes the font.

/**
 * The feed and the terminal are siblings toggled by class, never swapped in
 * one slot: the terminal host stays stable, so xterm attaches once. A helper's screen is
 * no start of a run: while it opens, or once it is closed, one line says so.
 */
function mirrorScreen(board, t, status, helper) {
  const painted = terminalHasPainted(t, status);
  const closed = status === "failed" || status === "exited";
  const waiting = helper
    ? `<span class="note">${closed ? "Its screen is closed. The data feed below has what it did." : "Opening its screen"}</span>`
    : renderStartupFeed(board);
  return `
    <div class="tui-screen">
      <div class="tui-feed${painted ? " off" : ""}">${painted ? "" : waiting}</div>
      ${painted ? screen(t, status) : ""}
      <div class="tui-term${painted ? "" : " off"}${status === "silent" ? " dim" : ""}" data-preserve="1" aria-label="read-only terminal mirror"></div>
    </div>`;
}

// ── THE FOOT ── only while the terminal is blank: what it is waiting on.

function mirrorFoot(board, t, status) {
  const painted = terminalHasPainted(t, status);
  // A painted terminal needs no caption: the foot is for what a blank one is waiting on.
  if (painted) return "";
  const feed = startupFeed(board);
  const blocking = feed?.blocking?.length ?? 0;
  return `
    <div class="tui-foot">
      ${blocking
        ? `<span class="tui-block">${esc(`${blocking} BLOCKING START`)}</span>`
        : feed
          ? `<span class="tui-ready">${esc("startup: ready")}</span>`
          : ""}
      <span class="note">${esc("no live terminal frame yet — this space reports the background processes a benchmark start depends on, and yields to the terminal the moment it paints")}</span>
    </div>`;
}

/** The silent notice only; the terminal host is emitted by mirrorScreen. */
function screen(t, status) {
  return status === "silent"
    ? banner(`Attached. ${t.reason ?? "no output"} — the mirror is live and the grid is unchanged.`)
    : "";
}

function banner(text) {
  return `<div class="tui-banner">${esc(text)}</div>`;
}

// ── TEXT & NONE ── agents without a screen: their recorded steps, in the same window.

/** The /api/tui contract answer, normalised to a render mode. Absent mode is the
 *  legacy default — a screen — so a payload that predates the contract still mirrors. */
function tuiMode(t) {
  if (t?.mode === "text") return "text";
  if (t?.mode === "none") return "none";
  return "screen";
}

/** The one-word state for a text/none agent: the run is live, or it has ended. */
function textStatusWord(t) {
  return t?.running === false
    ? `<span class="muted">ended</span>`
    : `<span class="bright">live</span>`;
}

/** The selected agent's name: "Lead", else the picked helper's own name. */
function textAgentName(board, pickedId) {
  if (pickedId == null) return "Lead";
  const helpers = board?.timeline?.helpers ?? [];
  const h = helpers.find((x) => x.id === pickedId);
  return h ? helperName(h, helpers.indexOf(h)) : pickedId;
}

/** What is already known of the picked helper (state, model, tokens), or "" when nothing is. */
function helperFacts(board, pickedId) {
  if (pickedId == null) return "";
  const h = (board?.timeline?.helpers ?? []).find((x) => x && x.id === pickedId);
  if (!h) return "";
  const parts = [
    typeof h.state === "string" ? h.state : "",
    h.model ? String(h.model).replace(/^[^/]*\//, "") : "",
    used(h),
  ].filter(Boolean);
  if (!parts.length) return "";
  return `<p class="note muted">${esc(parts.join(" · "))}</p>`;
}

/** The recorded steps, plain and compact, in the terminal's own window. */
function textScreen(board, t, pickedId) {
  const text = t?.text ?? null;
  const rows = Array.isArray(text?.rows) ? text.rows : [];
  return `
    <div class="tui-screen">
      <div class="tui-text" role="log" aria-label="agent text record">
        <div class="tui-text-head">
          <span class="tui-text-name">${esc(textAgentName(board, pickedId))}</span>
          <span class="tui-stat">${textStatusWord(t)}</span>
          <span class="spacer"></span>
        </div>
        ${rows.length
          ? `<div class="tui-text-rows">${[...rows].reverse().map((r) => textRow(r)).join("")}${text.earlier ? `<p class="note muted">${esc(`${text.earlier.toLocaleString("en-US")} earlier steps are in the data feed below`)}</p>` : ""}</div>`
          : `${helperFacts(board, pickedId)}<p class="note">${esc("no steps recorded yet")}</p>`}
      </div>
    </div>`;
}

/** No screen and no steps: a short neutral note (no harness name). */
function noneScreen(t) {
  return `
    <div class="tui-screen">
      <div class="tui-none">
        <p class="note">${esc("No screen is available for this agent.")}</p>
        ${t?.reason ? `<p class="note muted">${esc(t.reason)}</p>` : ""}
      </div>
    </div>`;
}

/** One step row: time, kind/tool, and its text — each as the producer recorded it. */
function textRow(r) {
  return `
    <div class="tui-text-row">
      <span class="tui-text-time">${esc(fmtTime(r?.timestamp ?? r?.at))}</span>
      <span class="tui-text-kind">${esc([r?.role ?? r?.kind ?? r?.type, r?.tool].filter(Boolean).join(" · "))}</span>
      <span class="tui-text-body">${esc(textBody(r?.text ?? r?.detail ?? r?.content))}</span>
    </div>`;
}

/** The step's text, flattened to a string whatever shape it arrived in. */
function textBody(body) {
  if (body == null) return "";
  if (typeof body === "string") return body;
  if (Array.isArray(body)) {
    return body.map((b) => (typeof b === "string" ? b : b?.text ?? b?.content ?? "")).filter(Boolean).join("\n");
  }
  if (typeof body === "object") {
    if (typeof body.text === "string") return body.text;
    if (typeof body.content === "string") return body.content;
    try { return JSON.stringify(body); } catch { return ""; }
  }
  return String(body);
}

/** A local clock time for a step (epoch ms or an ISO string). */
function fmtTime(v) {
  if (v == null) return "";
  const d = typeof v === "number" ? new Date(v) : new Date(String(v));
  return Number.isNaN(d.getTime()) ? String(v) : fmtClock(d);
}

// ── THE TERMINAL ── xterm.js, fed real SGR. It measures the font it is given
// and keeps colour. control/tui.mjs's own emulator is still partial (no wide
// characters, no wrap or scroll) until a raw-byte stream replaces it.

/** The live Terminal, and the node it is currently attached to. */
let term = null;
let termHost = null;
/** Last frame written, as the exact byte string sent to the terminal. */
let lastPaint = "";
/** Font size in CSS px, solved for by `fitTui()`. Never a hardcoded metric. */
let fontPx = 12;
/** Set while the host has no layout, so the next visible tick re-solves. */
let reappearing = false;

/**
 * The board's palette, read from the stylesheet (xterm draws to a canvas and
 * cannot resolve custom properties). One definition of the colours.
 */
function theme() {
  const cs = getComputedStyle(document.documentElement);
  const v = (name, fallback) => (cs.getPropertyValue(name) || "").trim() || fallback;
  return {
    background: v("--bg", "#02100a"),
    foreground: v("--type", "#e2ffec"),
    cursor: "rgba(0,0,0,0)",
    cursorAccent: "rgba(0,0,0,0)",
    selectionBackground: "rgba(255,255,255,0.18)",
  };
}

/**
 * Build the frame as terminal bytes: a full repaint, each row absolutely
 * addressed (rows arrive padded to full width). Truecolor, as the frame carries.
 */
export function toAnsi(rows) {
  let out = "\x1b[H";
  for (let r = 0; r < rows.length; r += 1) {
    out += `\x1b[${r + 1};1H`;
    for (const run of rows[r]) {
      out += "\x1b[0m";
      if (run.bold) out += "\x1b[1m";
      const fg = sgrColor(run.fg, 38);
      const bg = sgrColor(run.bg, 48);
      if (fg) out += fg;
      if (bg) out += bg;
      out += run.t;
    }
  }
  return `${out}\x1b[0m`;
}

/** `#rrggbb` → an SGR truecolor parameter; anything else is no colour. */
function sgrColor(hex, base) {
  if (typeof hex !== "string") return "";
  const m = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex);
  if (!m) return "";
  return `\x1b[${base};2;${parseInt(m[1], 16)};${parseInt(m[2], 16)};${parseInt(m[3], 16)}m`;
}

/**
 * Attach, size and paint; called after every patch. A no-op when the host and
 * the frame are unchanged.
 */
export function paintTui(board) {
  const host = document.querySelector(".tui-term");

  // Another tab is showing: tear down and forget the last paint.
  if (!host) {
    disposeTerm();
    return;
  }

  // A hidden host (the startup feed owns the space) is a no-op: a Terminal
  // opened into a hidden node measures zero and never recovers. Coming back to
  // visible re-solves the font size and repaints in full.
  const avail = host.clientWidth;
  if (!avail) {
    reappearing = Boolean(term);
    return;
  }

  // patch() may replace the node; re-attach to the one in the document.
  if (term && termHost !== host) disposeTerm();

  if (!term) {
    if (typeof globalThis.Terminal !== "function") return; // vendor script absent
    term = new globalThis.Terminal({
      cols: TUI_COLS,
      rows: TUI_ROWS,
      fontFamily: (getComputedStyle(document.documentElement).getPropertyValue("--font") || "monospace").trim(),
      fontSize: fontPx,
      lineHeight: 1,
      letterSpacing: 0,
      theme: theme(),
      // Read-only: no onData handler exists; these only stop it looking editable.
      disableStdin: true,
      cursorBlink: false,
      cursorStyle: "bar",
      cursorInactiveStyle: "none",
      convertEol: false,
      scrollback: 0,
      allowTransparency: false,
    });
    term.open(host);
    termHost = host;
    lastPaint = "";
  }

  if (reappearing) {
    reappearing = false;
    fittedFor = -1; // the width was never valid while it was hidden
    lastPaint = ""; // force a full repaint of whatever arrived meanwhile
  }

  const next = toAnsi(board?.tui?.frame ?? []);
  if (next !== lastPaint) {
    term.write(next);
    lastPaint = next;
  }
  fitTui();
}

// The DOM renderer, not WebGL: WebGL rounds cells to whole device pixels, which
// left ~9% of the card unusable at every font size.

function disposeTerm() {
  try { term?.dispose(); } catch { /* already gone */ }
  term = null;
  termHost = null;
  lastPaint = "";
  reappearing = false;
  // The solved size belongs to the old instance; the advance ratio to the font.
  fittedFor = -1;
}

/**
 * Solve the font size that makes 130 columns fill the card, once per container
 * width, from a direct measurement of the font. Not a feedback loop (that
 * twitched). Floored with a margin: overflow drops columns, undersize is invisible.
 */
const FONT_MIN = 4;
const FONT_MAX = 16;
/** Margin for probe-vs-renderer error (measured ~0.08%; this is ~4×). */
const FIT_MARGIN = 0.997;
const FIT_STEP = 0.1;

/** Container width the current font size was solved for. -1 = never solved. */
let fittedFor = -1;
/** Advance width per character, per px of font size. Measured once, cached. */
let advanceRatio = 0;
/** Row height in px (xterm's cell height at lineHeight 1) by font size. Measured once each. */
const rowHeights = new Map();

/** The size of `text` in the terminal's font, measured with a DOM span. */
function measureText(text, fontSize) {
  const el = document.createElement("span");
  el.style.cssText =
    `position:absolute;left:-9999px;top:0;visibility:hidden;white-space:pre;`
    + `font-family:${(getComputedStyle(document.documentElement).getPropertyValue("--font") || "monospace").trim()};`
    + `font-size:${fontSize}px;line-height:normal;letter-spacing:0`;
  el.textContent = text;
  document.body.appendChild(el);
  const box = el.getBoundingClientRect();
  el.remove();
  return box;
}

/** The advance ratio, at a large probe size (0 when unmeasurable). */
function measureAdvance() {
  if (!advanceRatio) advanceRatio = measureText("M".repeat(TUI_COLS), 100).width / TUI_COLS / 100;
  return advanceRatio;
}

/**
 * One row's height at a font size. Measured, never scaled: the browser rounds a
 * font's ascent and its descent to whole pixels, so 40 rows came out up to 18 px
 * taller than a ratio said, and the card cut off the agent's status line.
 */
function measureRow(font) {
  if (!rowHeights.has(font)) rowHeights.set(font, measureText("M", font).height);
  return rowHeights.get(font);
}

/**
 * The host width, in px, at which the largest font that fits the HEIGHT (all 40
 * rows in `hostHeightPx`) is also the font that fits the WIDTH — so the card can
 * be sized from its height and the terminal fills it both ways. Null before the
 * font can be measured. Pure given the two measurements; exported for tests.
 */
export function tuiHostWidthForHeight(hostHeightPx, adv = measureAdvance(), rowAt = measureRow) {
  if (!(hostHeightPx > 0) || !(adv > 0)) return null;
  // No row is lower than its font size, so the search starts there.
  let font = Math.min(FONT_MAX, Math.max(FONT_MIN, Math.floor((hostHeightPx / TUI_ROWS) * 10) / 10));
  while (font > FONT_MIN && TUI_ROWS * rowAt(font) > hostHeightPx) font = Math.round((font - FIT_STEP) * 10) / 10;
  return Math.ceil((TUI_COLS * adv * font) / FIT_MARGIN);
}

/**
 * Pure and exported for tests: cell width is linear in font size (ratio held at
 * 0.6023 ± 0.0002). Returns px, floored to a tenth and bounded.
 */
export function solveFontSize(availPx, ratio) {
  if (!(availPx > 0) || !(ratio > 0)) return null;
  const solved = ((availPx * FIT_MARGIN) / TUI_COLS) / ratio;
  return Math.min(FONT_MAX, Math.max(FONT_MIN, Math.floor(solved * 10) / 10));
}

export function fitTui() {
  if (!term || !termHost) return;
  const avail = termHost.clientWidth;
  if (!avail) return;

  // New width: solve and apply; verify on the next tick, after xterm re-renders.
  if (avail !== fittedFor) {
    const next = solveFontSize(avail, measureAdvance());
    if (next === null) return;
    fittedFor = avail;
    if (next === fontPx) return;
    fontPx = next;
    term.options.fontSize = next;
    return;
  }

  // Verify the prediction; only ever shrink (overflow is the only failure that
  // matters), bounded by FONT_MIN, so it terminates.
  const drawn = term.element?.querySelector(".xterm-screen")?.getBoundingClientRect().width;
  if (!drawn || drawn <= avail) return;
  const next = Math.max(FONT_MIN, Math.round((fontPx - FIT_STEP) * 10) / 10);
  if (next === fontPx) return;
  fontPx = next;
  term.options.fontSize = next;
}



// ── DETACH CONFIRM ──────────────────────────────────────────────────────────

function confirmModal() {
  return `
    <div class="modal-scrim" data-tui-cancel="1">
      <div class="modal tui-confirm" role="dialog" aria-modal="true">
        <span class="ttl danger">ARE YOU SURE? (Y/N)</span>
        <span class="modal-title">Detach and close this TUI session for good?</span>
        <span class="note body">This kills the PTY. The session ends, the mirror stops, and there is no reattach — the benchmark cell keeps running, but you will not see its terminal again.</span>
        <div class="confirm-actions">
          <button class="btn destroy solid" data-tui-detach-yes="1">YES — CLOSE THE SESSION</button>
          <button class="btn" data-tui-cancel="1">NO — KEEP IT OPEN</button>
        </div>
      </div>
    </div>`;
}
