// PANEL: CELLS — the run strip: a small live view of every run, and which one the
// rest of the board is showing.
//
// ── WHAT A CARD SAYS ────────────────────────────────────────────────────────
//
// Runs go side by side, so the strip has to answer three things for each without
// a click: where it is, whether it gets anywhere, and whether it needs the
// operator. A card is PROGRESS in small, from the same model (panels/progress.js
// progressModel, sentence): the run's name and its one line of words, the checks
// still failing, the time it has worked, and its bar. The operator picked this over
// a row of figures (2026-12-28); the figures it had are in the card's tooltip.
//
// The strip lists the runs of the current tree (board.runs, built by
// control/board/sources/runs.mjs). Picking a card re-renders the board beneath it
// against that run.
//
// ── A RUN THAT ENDED IS STILL SELECTABLE ────────────────────────────────────
//
// It is dimmed, never hidden and never removed. A run that died is exactly where
// an operator finds out WHY it died, and a strip that quietly dropped its
// failures would present four samples with the confidence of six.

import { esc, nul } from "../board.js";
import { progressModel, sentence, worked } from "./progress.js";

/** The selected run's cellKey `${run_dir}::${sequence_index}`, or null for
 *  "follow the live cell". */
let selected = null;

export function selectedCell() {
  return selected;
}

/** Set by the click handler in board.js. Re-render is the caller's job. */
export function setSelectedCell(key) {
  selected = key || null;
}

/**
 * A card's address: `${run_dir}::${sequence_index}` — the SAME format as
 * board.js's cellKey. Deliberately local: board.js imports this module, so
 * importing cellKey from there would be a cycle.
 */
function cellKeyOf(c) {
  return `${c.run_dir}::${c.sequence_index}`;
}

/**
 * Which run the board is drawing. The operator's pick when they made one and
 * it is still on the strip; otherwise the newest live run (the producer sorts
 * newest-tree-first, so the first live card is the newest), then the first
 * card. Never a stale address: a pick that no longer exists falls back rather
 * than rendering an empty board.
 */
export function activeCell(board) {
  const list = board?.runs?.list ?? [];
  if (!list.length) return null;
  if (selected !== null) {
    const hit = list.find((c) => cellKeyOf(c) === selected);
    if (hit) return hit;
  }
  return list.find((c) => c.status === "live") ?? list[0];
}

/** "local-llm-proxy/fern-30b-a-bench" → "fern-30b-a"; null stays null. */
function modelName(model) {
  return String(model ?? "").split("/").pop().replace(/-bench$/, "") || null;
}

/** Context tokens as the tooltip states them: 262144 → "262k". */
function compact(n) {
  return n >= 1000 ? `${Math.round(n / 1000)}k` : String(n);
}

/** The run's address, and its figures: only those somebody recorded. */
function tooltip(c) {
  const has = Number.isFinite;
  return [
    cellKeyOf(c),
    has(c.problems_before) && has(c.problems_after) && `problems ${c.problems_before} → ${c.problems_after}`,
    has(c.context_peak) && has(c.context_window) && `most context ${compact(c.context_peak)} of ${compact(c.context_window)}`,
    has(c.loop_errors) && `loop errors ${c.loop_errors}`,
    has(c.stalled_limit_errors) && `stalls or limits ${c.stalled_limit_errors}`,
  ].filter(Boolean).join("\n");
}

const f = (n) => String(Math.round(n * 100) / 100);

/** The run's bar in small: the same blocks at the same places, full length at any age. */
function bar(m) {
  return m.blocks
    .map((b) =>
      `<i class="cc-block ${b.kind === "build" ? "is-build" : "is-fix"}${b.graded ? "" : " is-open"}" style="left:${f(m.share(b.from))}%;width:calc(${f(m.share(b.to) - m.share(b.from))}% - 1px)"></i>`)
    .join("");
}

function card(c, board, now) {
  const key = cellKeyOf(c);
  const live = c.status === "live";
  const own = board.by_cell?.[key];
  const m = progressModel({ timeline: own?.timeline, run: { ...own?.run, state: own?.run?.state ?? (live ? "running" : null) } }, now);
  const said = m ? sentence(m) : { tone: "off", words: live ? "Starting" : "No record" };
  const name = modelName(c.model);
  // The folder of tools it works with; and where one model runs more than once, which run
  // this is (each start has a folder of its own, .../run-3).
  const twins = board.runs.list.filter((x) => modelName(x.model) === name && (x.setup ?? null) === (c.setup ?? null)).length > 1;
  const number = twins ? /\/run-(\d+)$/.exec(c.run_dir ?? "")?.[1] : null;
  const which = [c.setup, number && `run ${number}`].filter(Boolean).join(", ");
  const seq = which ? `<span class="cc-seq">${esc(which)}</span>` : "";
  const failing = m?.failing > 0 ? `${m.failing} failing` : "";
  const on = key === cellKeyOf(activeCell(board));
  return (
    `<button class="cellcard${live ? "" : " is-over"}${on ? " on" : ""}" data-cell-pick="${esc(key)}" aria-pressed="${on}" title="${esc(tooltip(c))}">` +
    `<span class="cc-name"><i class="prog-state" data-tone="${said.pill ? "wait" : said.tone}"></i><b>${name ? esc(name) : nul("model unobserved")}</b>${seq}</span>` +
    `<b class="cc-failing">${failing}</b>` +
    `<span class="cc-say">${said.pill ? `<b class="prog-pill">${esc(said.pill)}</b>` : ""}<span>${esc(said.words)}</span></span>` +
    `<span class="cc-time">${m ? worked(m.upTo) : ""}</span>` +
    `<span class="cc-bar">${m ? bar(m) : ""}</span></button>`
  );
}

export function renderCells(board, now = Date.now()) {
  const list = board?.runs?.list ?? [];
  // The strip ALWAYS renders — one run is the board's ordinary state, and
  // zero runs is a designed absence it states, not a hidden section.
  return `
    <section class="cells" aria-label="runs">
      <div class="cells-scroll">
        ${list.length ? list.map((c) => card(c, board, now)).join("") : `<span class="note">${nul("no runs recorded")}</span>`}
      </div>
    </section>`;
}

/**
 * Fade only the edges that actually have cards beyond them.
 *
 * A fixed both-edge mask dims the first card when there is nothing to its
 * left, and a right-only mask leaves a hard cut after the operator scrolls —
 * both read as a rendering fault rather than an affordance. So the edges are
 * classes, set from the real scroll position.
 *
 * Called after each render (board.js). `patch()` morphs the tree in place, so
 * the listener is attached once per element and marked; re-running this is
 * cheap and idempotent.
 */
export function observeCellStrip() {
  const el = document.querySelector(".cells-scroll");
  if (!el) return;
  const mark = () => {
    const max = el.scrollWidth - el.clientWidth;
    el.classList.toggle("at-start", el.scrollLeft <= 1);
    el.classList.toggle("at-end", max <= 1 || el.scrollLeft >= max - 1);
  };
  if (!el.dataset.edgeBound) {
    el.addEventListener("scroll", mark, { passive: true });
    el.dataset.edgeBound = "1";
  }
  mark();
}
