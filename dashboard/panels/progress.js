// PANEL: PROGRESS — the selected run in one look: one line of words, then a picture.
//
// The picture is one axis of WORKING time, drawn from board.timeline
// (control/board/sources/timeline.mjs), which states every value used here:
//   · the bar: every try, blue while a phase is first built, red while it is fixed;
//     tries nearly touch, phases stand a little apart. NO WORDS ON IT (the operator,
//     2026-12-27: they sat on "arbitrarily chosen" blocks): the headline's dot and
//     a block's card say what a colour is. ALWAYS FULL LENGTH, from the first second
//     on (2026-12-26: "it shouldn't start and grow"): its left end is the first try,
//     its right end is the try being worked on now, and what came before draws
//     together as the run goes on. Between two tries it rests at the last one's end.
//     With no data yet it is an empty outline
//   · above it, how full the context was at every step. A green line is a
//     compaction, as long as what it freed; the dashed line is where the rule
//     compacts, drawn only when the run has such a rule
//   · under it, in a run whose agent has helpers, a thin bar for every stretch one
//     of them worked, in the colour of the try it worked in; dashed while it works
//   · below it, how many checks still failed after each try, and a tick where the
//     phase passed
//
// ALMOST NO TEXT, ON PURPOSE (the operator, 2026-12-26: "not spammed with text
// everywhere … easy to understand at a glance"). Only the phase it is in is named.
// Everything else is on the block you point at, or reach with the arrow keys.
// Before adding a word here, put it there.
//
// Everything is placed in percent, so the picture follows the window by itself.

import { esc } from "../board.js";
import { runPulse } from "./chrome.js";

/** The context band's height and the tallest failing mark, in px (index.html .prog-ctx, .prog-marks). */
const CTX_H = 58;
const MARK_H = 50;
/** A wait shorter than this leaves no mark: dev mode pauses after every grade. */
const WAIT_SHOWN_S = 60;
/** Helpers' bars: one line is 8 px, three lines are always kept free so that a second and a
 *  third helper move nothing, and more lines than fit in HELP_MOST_H get thinner instead. */
const HELP_LINE = 8;
const HELP_LINES = 3;
const HELP_MOST_H = 64;
/** The dashed frame of a helper still at work needs this much height, or many of them are a block of stripes. */
const HELP_FRAME_H = 3;
/** So many helpers are named on a try's card; the rest are counted. */
const HELPERS_NAMED = 4;

const num = (v) => typeof v === "number" && Number.isFinite(v);

// ── words ────────────────────────────────────────────────────────────────────

/** 8700 -> "2 h 25 min". */
export function worked(sec) {
  const m = Math.round(sec / 60);
  if (m < 1) return "under a minute";
  return [m >= 60 && `${Math.floor(m / 60)} h`, (m < 60 || m % 60) && `${m % 60} min`].filter(Boolean).join(" ");
}

function short(sec) {
  return sec < 60 ? `${Math.round(sec)} s` : `${Math.round(sec / 60)} min`;
}

function clock(ts) {
  const d = new Date(ts);
  return `${d.getHours() % 12 || 12}:${String(d.getMinutes()).padStart(2, "0")} ${d.getHours() < 12 ? "am" : "pm"}`;
}

/** "Layer 3 — gameplay" -> "Gameplay": the plan's own numbering is not part of the name. */
function phaseName(name) {
  const s = String(name ?? "").split(" — ").pop().trim();
  return s ? s[0].toUpperCase() + s.slice(1) : "";
}

const ENDED = { stopped: "Stopped", crashed: "Crashed", failed: "Failed" };
/** Endings that say more than how the run came out; short, for the small cards. */
const REASON = { spend_limit: "Spend limit" };

// ── the model ────────────────────────────────────────────────────────────────

/**
 * What the panel says and draws, worked out once. null when the view has no
 * timeline. `now` is the browser's clock: the board's frames do not carry one.
 */
export function progressModel(view, now = Date.now()) {
  const t = view?.timeline;
  if (!num(t?.started)) return null;
  const state = view.run?.state ?? null;
  const live = !num(t.ended) && (state === "running" || state === "stalled");
  const waiting = live && num(t.waiting_since);

  // How long it has worked. A run that left no ending stands where its record does.
  const seen = Math.max(0, t.open?.from ?? 0, t.tries.at(-1)?.to ?? 0, t.context.at(-1)?.[0] ?? 0);
  const upTo = live
    ? Math.max(seen, ((waiting ? t.waiting_since : now) - t.started - (t.waited_ms ?? 0)) / 1000)
    : Math.max(seen, t.end ?? 0);

  // The bar's two ends: its first try and its last, so it is full at any age.
  const origin = (t.tries[0] ?? t.open)?.from ?? 0;
  const end = Math.max(origin + 1, t.open ? upTo : t.tries.at(-1)?.to ?? upTo);

  const blocks = [];
  for (const x of t.tries) blocks.push({ ...x, graded: true });
  if (t.open) blocks.push({ ...t.open, to: end, graded: false, failed: null, passed: false });
  let n = 0;
  blocks.forEach((b, i) => {
    n = blocks[i - 1]?.phase === b.phase ? n + 1 : 1;
    b.first = n === 1;
    b.try = n;
  });

  const helpers = helperBars(t.helpers ?? [], blocks, live ? end : Math.min(end, t.end ?? end));

  const name = (p) => phaseName(t.phases.find((x) => x.n === p)?.name);
  const phase = blocks.at(-1)?.phase ?? null;
  // This phase's tries, back to where the run last came into it.
  const here = blocks.slice(blocks.findLastIndex((b) => b.phase !== phase) + 1);
  const graded = here.filter((b) => b.graded && num(b.failed));

  return {
    t, live, waiting, upTo, blocks, phase, name,
    stalled: live && state === "stalled",
    grading: live && !waiting && runPulse(view.run) === "grading",
    reviewing: Boolean(t.reviewing),
    origin, end,
    share: (s) => (100 * (s - origin)) / (end - origin), // where a moment lies on the bar, in percent
    helpers,
    // Now, how many work; when it is over, how many there were.
    helping: live ? new Set(helpers.filter((x) => x.open).map((x) => x.h.id)).size : (t.helpers ?? []).length,
    context: t.context.filter(([s]) => s <= end),
    cuts: t.cuts.filter((c) => c.at <= end),
    hereFrom: here[0]?.from ?? origin,
    failing: graded.at(-1)?.failed ?? null,
    firstFailing: graded[0]?.failed ?? null,
  };
}

/**
 * Every stretch a helper worked, each on the first line that is free by then:
 * { h, from, to, open, build, line }. One still at work goes on to `end`.
 */
function helperBars(list, blocks, end) {
  const free = []; // line -> when its last bar ended
  return list
    .flatMap((h) => h.spans.map((s) => ({ h, from: s.from, to: Math.max(s.from, s.to ?? end), open: s.to === null })))
    .filter((x) => x.from <= end)
    .sort((a, b) => a.from - b.from || a.to - b.to)
    .map((x) => {
      const at = free.findIndex((to) => to <= x.from);
      const line = at < 0 ? free.length : at;
      free[line] = x.to;
      const b = blocks.findLast((k) => k.from <= x.from) ?? blocks[0];
      return { ...x, line, build: b?.kind === "build" };
    });
}

/** The one line of words: `tone` colours its dot, `pill` is said in amber before it. */
export function sentence(m) {
  const { t } = m;
  const at = m.phase === null ? "" : `phase ${m.phase}${num(t.total) ? ` of ${t.total}` : ""}`;
  if (!m.live) {
    if (t.outcome === "passed") return { tone: "pass", words: num(t.total) ? `All ${t.total} phases passed` : "Every phase passed" };
    if (REASON[t.reason]) return { tone: "off", words: [REASON[t.reason], at].filter(Boolean).join(", ") };
    return { tone: "off", words: [ENDED[t.outcome] ?? "Ended", at && `in ${at}`].filter(Boolean).join(" ") };
  }
  if (m.waiting) return { pill: t.waiting_for === "service" ? "Model's service is off" : "Waiting on you", words: at };
  if (m.stalled) return { tone: "bad", words: ["No sign of life", at && `in ${at}`].filter(Boolean).join(" ") };
  if (m.reviewing) return { pill: "Learning", words: at };
  if (!at) return { tone: "off", words: "Starting" };
  if (m.grading) return { tone: "grade", words: `Checking ${at}` };
  if (!t.open && m.blocks.at(-1).passed) return { tone: "pass", words: `Passed ${at}` };
  return t.open?.kind === "build" ? { tone: "build", words: `Building ${at}` } : { tone: "fix", words: `Fixing ${at}` };
}

/** What a block says when it is pointed at: its title, then one fact a row. */
export function blockFacts(m, i) {
  const b = m.blocks[i];
  if (!b) return null;
  const rows = [[b.kind === "build" ? "building" : "fixing", short(b.to - b.from)]];
  rows.push(b.graded ? ["checks failing", b.passed ? "none, passed" : String(b.failed ?? "not recorded")] : ["checks", "not run yet"]);
  const full = m.t.context.filter(([s]) => s >= b.from && s <= b.to).map((p) => p[1]);
  if (full.length) rows.push(["context", `${Math.round(full[0])}% to ${Math.round(Math.max(...full))}%`]);
  // One made between two tries belongs to the try it followed.
  const next = m.blocks[i + 1]?.from ?? Infinity;
  for (const c of m.t.cuts) {
    if (c.at < b.from || c.at >= next) continue;
    const agent = c.who === "harness" ? "agent " : ""; // its own harness did it, mid-task
    if (c.failed) rows.push([`${agent}compaction`, "failed"]);
    else if (num(c.before) && num(c.after)) rows.push([`${agent}compacted`, `${Math.round(c.before)}% to ${Math.round(c.after)}%`]);
  }
  // Who helped in this try, and for how long.
  const mine = new Map();
  for (const x of m.helpers) if (x.from < b.to && x.to > b.from) mine.set(x.h, (mine.get(x.h) ?? 0) + Math.min(x.to, b.to) - Math.max(x.from, b.from));
  const named = [...mine].slice(0, HELPERS_NAMED);
  for (const [h, sec] of named) rows.push([h.name || h.kind || "helper", short(sec)]);
  if (mine.size > named.length) rows.push(["more helpers", String(mine.size - named.length)]);
  return { title: `${m.name(b.phase)}, try ${b.try}`, rows };
}

// ── the picture ──────────────────────────────────────────────────────────────

const f = (n) => String(Math.round(n * 1000) / 1000);

/** The context line, cut wherever it was compacted: [{ pts, to }], never blank in between. */
function contextRuns(m) {
  const cuts = m.cuts.filter((c) => !c.failed);
  const runs = [];
  let pts = [];
  let k = 0;
  for (const p of m.context) {
    while (k < cuts.length && p[0] > cuts[k].at) {
      if (pts.length) runs.push({ pts, to: cuts[k].at });
      pts = [];
      k += 1;
    }
    // From the compaction to the next step it stays where the compaction left it.
    if (!pts.length && k > 0) pts.push([Math.min(p[0], cuts[k - 1].at + (cuts[k - 1].took ?? 0)), p[1]]);
    pts.push(p);
  }
  if (pts.length) runs.push({ pts, to: cuts[k]?.at ?? m.end });
  return runs;
}

function contextHtml(m) {
  const { t } = m;
  const x = (s) => f(10 * m.share(s));
  const y = (pct) => f(CTX_H - (pct / 100) * CTX_H);
  let paths = "";
  for (const { pts, to } of contextRuns(m)) {
    const line = [...pts, [Math.max(to, pts.at(-1)[0]), pts.at(-1)[1]]].map(([s, p]) => `${x(s)} ${y(p)}`).join("L");
    paths += `<path class="prog-area" d="M${x(pts[0][0])} ${CTX_H}L${line}L${x(Math.max(to, pts.at(-1)[0]))} ${CTX_H}z"></path><path class="prog-line" d="M${line}"></path>`;
  }
  const cuts = (m.context.length ? m.cuts : [])
    .filter((c) => !c.failed && num(c.before))
    .map((c) => {
      const top = CTX_H - (c.before / 100) * CTX_H;
      const freed = num(c.after) ? ((c.before - c.after) / 100) * CTX_H : 0;
      // One that freed next to nothing is still seen.
      return `<span class="prog-cut" style="left:${f(m.share(c.at))}%;top:${f(freed < 8 ? top - 3 : top)}px;height:${f(Math.max(8, freed))}px"></span>`;
    })
    .join("");
  const rule = num(t.line)
    ? `<span class="prog-rule" style="top:${y(t.line)}px"></span><span class="prog-tag prog-right" style="top:${f(Number(y(t.line)) - 18)}px">${esc(t.line)}%</span>`
    : "";
  // While it runs, how full it is right now, at the line's end: said under the line,
  // clear of the rule's own number, or over it when the bar is too close below.
  const last = m.live ? m.context.at(-1) : null;
  const level = last ? Number(y(last[1])) : 0;
  const under = Math.max(level + 5, num(t.line) ? Number(y(t.line)) + 3 : 0);
  const full = last
    ? `<span class="prog-dot" style="top:${f(level)}px"></span><b class="prog-full" style="top:${f(under + 16 <= CTX_H + 3 ? under : level - 21)}px">${Math.round(last[1])}%</b>`
    : "";
  // A new run's window can be unknown until its first grade: nothing is missing yet.
  const word = t.context.length || (m.live && !num(t.window)) ? "context" : "context not recorded";
  return (
    `<div class="prog-ctx"><svg class="prog-svg" viewBox="0 0 1000 ${CTX_H}" preserveAspectRatio="none" aria-hidden="true">${paths}</svg>` +
    `${cuts}${rule}${full}<span class="prog-tag" style="top:${f((num(t.line) ? Number(y(t.line)) : 17) - 18)}px">${word}</span></div>`
  );
}

const TICK = `<svg class="prog-tick" viewBox="0 0 13 13" aria-hidden="true"><circle cx="6.5" cy="6.5" r="6.5"></circle><path d="M3.6 6.7l2.1 2.2 3.7-4.4"></path></svg>`;

const EMPTY_BAR = `<span class="prog-block is-empty"></span>`;

/** Before there is anything to draw: the same picture at the same size, empty. */
const EMPTY_CHART =
  `<div class="prog-chart"><div class="prog-top"></div><div class="prog-ctx"></div><div class="prog-bar">${EMPTY_BAR}</div>` +
  `<div class="prog-marks"></div><div class="prog-ends"></div></div>`;

/** The helpers' bars, and how tall they stand together: nothing for a run without helpers. */
function helpersHtml(m) {
  if (!m.t.helpers?.length) return { html: "", height: 0 };
  const lines = Math.max(HELP_LINES, ...m.helpers.map((x) => x.line + 1));
  const step = Math.min(HELP_LINE, HELP_MOST_H / lines);
  const open = ` is-open${step * 0.625 < HELP_FRAME_H ? " is-thin" : ""}`;
  const bars = m.helpers
    .map((x) =>
      `<span class="prog-help-bar ${x.build ? "is-build" : "is-fix"}${x.open ? open : ""}" style="left:${f(m.share(x.from))}%;width:${f(m.share(x.to) - m.share(x.from))}%;top:${f(x.line * step)}px;height:${f(step * 0.625)}px"></span>`)
    .join("");
  const height = Math.ceil(lines * step);
  return { html: `<div class="prog-help" style="height:${height}px">${bars}</div>`, height: height + 4 };
}

function chartHtml(m) {
  const { t } = m;
  const pct = (s) => f(m.share(s));
  const place = (from, to, trimL, trimR) => `left:calc(${pct(from)}% + ${trimL}px);width:calc(${f(m.share(to) - m.share(from))}% - ${trimL + trimR}px)`;

  const bar = m.blocks
    .map((b, i) =>
      `<span class="prog-block ${b.kind === "build" ? "is-build" : "is-fix"}${b.graded ? "" : " is-open"}" style="${place(b.from, b.to, b.first && i > 0 ? 2.5 : 0, i < m.blocks.length - 1 ? 1.5 : 0)}"></span>`)
    .join("");
  const waits = t.waits
    .filter((w) => w.waited >= WAIT_SHOWN_S)
    .map((w) => `<span class="prog-wait" style="left:${pct(w.at)}%"></span>`)
    .join("");

  const most = Math.max(1, ...m.blocks.map((b) => b.failed ?? 0));
  const marks = m.blocks
    .filter((b) => b.graded && (b.passed || num(b.failed)))
    .map((b) =>
      b.passed
        ? `<span class="prog-pass" style="left:${pct(b.to)}%">${TICK}</span>`
        : `<span class="prog-mark ${b.kind === "build" ? "is-build" : "is-fix"}" style="left:${pct(b.to)}%;height:${f(Math.max(3, (b.failed / most) * MARK_H))}px"></span>`)
    .join("");

  // A name that would run off the right edge hangs from it instead. In its first
  // phase the whole run is where it is now: there is nothing to set apart.
  const from = m.share(m.hereFrom);
  const here = m.phase === null ? "" :
    `<span class="prog-here${from > 0 ? "" : " is-all"}" style="${place(m.hereFrom, m.end, 0, 0)}"><b class="prog-name${from > 80 ? " prog-right" : ""}">${esc(m.name(m.phase))}</b></span>`;

  const help = helpersHtml(m);
  const end = m.live ? "now" : num(t.ended) ? clock(t.ended) : "";
  const ends = `<span class="prog-tag">${clock(t.started)}</span>${end && `<span class="prog-tag prog-right">${end}</span>`}`;

  return (
    `<div class="prog-chart"${help.height ? ` style="--help:${help.height}px"` : ""} tabindex="0" role="group" aria-label="The run from start to ${m.live ? "now" : "end"}. Arrow keys step through every try.">` +
    `${here}<div class="prog-top"></div>${contextHtml(m)}<div class="prog-bar">${bar || EMPTY_BAR}${waits}</div>${help.html}` +
    `<div class="prog-marks"><span class="prog-tag">failing</span>${marks}</div><div class="prog-ends">${ends}</div>` +
    `<div class="prog-over" data-preserve="progress-point" aria-live="polite"></div></div>`
  );
}

function arrowHtml(m) {
  if (m.failing === null || m.failing === m.firstFailing) return "";
  const up = m.failing > m.firstFailing;
  return (
    `<svg class="prog-arrow ${up ? "is-up" : "is-down"}" viewBox="0 0 10 10" role="img" aria-label="${up ? "more" : "fewer"} than on this phase's first try">` +
    `<path d="${up ? "M5 1l4.5 8h-9z" : "M5 9l4.5-8h-9z"}"></path></svg>`
  );
}

/** Why there is no picture, in the fewest words that are true. */
function absence(view) {
  if (!(view?.runs?.list ?? []).length) return "No run yet";
  if (view.run_view?.state === "loading") return "Loading this run";
  if (view.run_view?.state === "failed") return "This run could not be read";
  // The board and the control plane are refreshed separately (☰ REFRESH).
  if (Array.isArray(view.cell_sources) && !view.cell_sources.some((s) => s.id === "timeline")) return "Refresh the control plane to see this";
  return view.run?.state === "running" || view.active_live ? "Starting" : "This run left no record";
}

let model = null; // what is on screen; the pointer reads it

export function renderProgress(view, now = Date.now()) {
  const before = model;
  model = progressModel(view, now);
  // Another run's blocks are not the ones that were pointed at.
  if (model?.t.started !== before?.t.started) pointed = null;

  const said = model ? sentence(model) : { tone: "off", words: absence(view) };
  const failing = model !== null && num(model.failing) && model.failing > 0
    ? `<span class="prog-num">${model.failing} ${model.failing === 1 ? "check" : "checks"} failing${arrowHtml(model)}</span>` : "";
  const helping = model?.helping ? `<span class="prog-num">${model.helping} ${model.helping === 1 ? "helper" : "helpers"}</span>` : "";
  const time = model ? `<span class="prog-time">${worked(model.upTo)}</span>` : "";
  return (
    `<section class="panel progress" aria-label="PROGRESS"><div class="phead"><span class="ttl">PROGRESS</span></div>` +
    `<div class="prog-head"><span class="prog-say">` +
    (said.pill ? `<b class="prog-pill">${said.pill}</b>` : `<i class="prog-state" data-tone="${said.tone}"></i>`) +
    `<span>${esc(said.words)}</span></span><span class="prog-facts">${helping}${failing}${time}</span></div>` +
    `${model ? chartHtml(model) : EMPTY_CHART}</section>`
  );
}

// ── pointing at a block ──────────────────────────────────────────────────────
// Outside the board's render: the ring and the card live in .prog-over, whose
// children dom.js leaves alone, so a refresh under the pointer changes nothing.

let pointed = null; // a block's place in model.blocks

/** The block at a moment, or the nearest one: a try can be three pixels wide. */
export function blockAt(m, sec) {
  if (!m?.blocks.length) return null;
  let best = null;
  let gap = Infinity;
  m.blocks.forEach((b, i) => {
    const d = sec < b.from ? b.from - sec : sec > b.to ? sec - b.to : 0;
    if (d < gap) [best, gap] = [i, d];
  });
  return gap <= (m.end - m.origin) * 0.01 ? best : null;
}

export function paintPoint() {
  const over = document.querySelector(".prog-over");
  if (!over) return;
  const facts = pointed === null || !model ? null : blockFacts(model, pointed);
  if (!facts) {
    if (over.firstChild) over.replaceChildren();
    return;
  }
  const b = model.blocks[pointed];
  const make = (tag, cls, text) => {
    const el = document.createElement(tag);
    el.className = cls;
    if (text !== undefined) el.textContent = text;
    return el;
  };
  const ring = make("span", "prog-ring");
  ring.style.left = `${f(model.share(b.from))}%`;
  ring.style.width = `${f(model.share(b.to) - model.share(b.from))}%`;
  const card = make("div", "prog-card");
  card.append(make("b", "prog-card-title", facts.title));
  for (const [k, v] of facts.rows) {
    const row = make("span", "prog-card-row");
    row.append(make("span", "prog-card-key", k), make("b", "prog-card-val", v));
    card.append(row);
  }
  // Kept inside the picture at both ends.
  card.style.left = `clamp(0px, calc(${f((model.share(b.from) + model.share(b.to)) / 2)}% - 124px), calc(100% - 248px))`;
  over.replaceChildren(ring, card);
}

function point(i) {
  if (i === pointed) return;
  pointed = i;
  paintPoint();
}

function onPoint(e) {
  const chart = e.target.closest?.(".prog-chart");
  if (!chart || !model) {
    if (pointed !== null && !document.activeElement?.closest?.(".prog-chart")) point(null);
    return;
  }
  const box = chart.getBoundingClientRect();
  point(blockAt(model, model.origin + ((e.clientX - box.left) / box.width) * (model.end - model.origin)));
}

function onKey(e) {
  if (!model?.blocks.length || !e.target.closest?.(".prog-chart")) return;
  const last = model.blocks.length - 1;
  const from = pointed ?? last + 1;
  const to = { ArrowLeft: Math.max(0, from - 1), ArrowRight: Math.min(last, from + 1), Home: 0, End: last, Escape: null }[e.key];
  if (to === undefined) return;
  e.preventDefault();
  point(to);
}

/** Bound once by board.js, on the document: the panel's nodes come and go. */
export function bindProgress() {
  document.addEventListener("pointermove", onPoint, { passive: true });
  document.addEventListener("pointerdown", onPoint, { passive: true });
  document.addEventListener("keydown", onKey);
  document.addEventListener("focusout", (e) => { if (e.target.closest?.(".prog-chart")) point(null); });
}
