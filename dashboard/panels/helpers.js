// PANEL: HELPERS — the agents of the selected run, listed beside its terminal.
//
// Some harnesses let the main agent hand work to helpers, each an agent with a
// context of its own. What each one did is stated by the producer
// (view.timeline.helpers, control/board/sources/timeline.mjs); this module only
// picks which of them to list and which one the board is watching:
//   · the main agent first, called Lead
//   · then the helpers of the try the run is in: those at work, then those that ended
//   · picking one points the terminal and the data feed at it. The pick belongs to its
//     run, and falls back to the Lead when that helper is no longer listed
// A run without helpers has no list: the terminal keeps the whole card.
//
// Few words, on purpose (panels/progress.js says why): a name, how full its context
// is, how long it worked. Its model, what it used and why it failed are in its tooltip.

import { esc, tok } from "../board.js";
import { progressModel, sentence, worked } from "./progress.js";

/** { cell, id }: the helper being watched, or null for the Lead. */
let picked = null;

/** Set by the click handler in board.js; an empty id is the Lead. */
export function pickHelper(cell, id) {
  picked = cell && id ? { cell, id } : null;
}

/** The watched helper's id in this run, or null for the Lead. */
export function pickedHelper(cell, timeline) {
  if (picked === null || picked.cell !== cell) return null;
  return listed(timeline).some((h) => h.id === picked.id) ? picked.id : null;
}

/** What a helper is called where one is named. */
export function helperName(h, i = null) {
  return h.name || h.kind || (i === null ? "Helper" : `Helper ${i + 1}`);
}

const atWork = (h) => h.state === "working";
const lastTo = (h) => h.spans.at(-1)?.to ?? Infinity;

/** The helpers worth listing now: any at work, and those of the last try, newest end first. */
export function listed(timeline) {
  const all = timeline?.helpers ?? [];
  const from = (timeline?.open ?? timeline?.tries?.at(-1))?.from ?? 0;
  const here = all.filter((h) => atWork(h) || h.spans.some((s) => (s.to ?? Infinity) > from));
  return [...here.filter(atWork), ...here.filter((h) => !atWork(h)).sort((a, b) => lastTo(b) - lastTo(a))];
}

/** Seconds a helper has worked in all; `upTo` is now, on the run's own axis. */
export function helperWorked(h, upTo) {
  return h.spans.reduce((sec, s) => sec + Math.max(0, (s.to ?? upTo) - s.from), 0);
}

const pct = (n) => (typeof n === "number" ? `${Math.round(n)}%` : "");

/** Everything it read and wrote, or "" while nobody has said. */
export function used(h) {
  const { turns: _, cost_usd: __, ...kinds } = h.tokens ?? {};
  const all = Object.values(kinds).reduce((sum, n) => sum + (n ?? 0), 0);
  return all ? `${tok(all)} tokens` : "";
}

/** How a helper ended, in the contract's words (docs/harness-contract.md): its dot, and what is said of it. */
const ENDED = {
  finished: { tone: "pass", said: "" },
  error: { tone: "bad", said: "failed" },
  aborted: { tone: "off", said: "stopped" },
  unknown: { tone: "off", said: "ended" }, // it is over and nobody can say how
};

function row({ id, on, tone, name, full, said, over = false, deep = false, title = "" }) {
  const cls = `crew-row${on ? " on" : ""}${over ? " is-over" : ""}${deep ? " is-deep" : ""}`;
  return (
    `<button class="${cls}" data-helper="${esc(id)}" aria-pressed="${on}"${title ? ` title="${esc(title)}"` : ""}>` +
    `<i class="prog-state" data-tone="${tone}"></i><b>${esc(name)}</b><span class="crew-pct">${full}</span>` +
    `${over ? "" : `<span class="crew-full" style="--p:${full || "0%"}"></span>`}<small>${esc(said)}</small></button>`
  );
}

/** The list, or "" for a run without helpers. */
export function renderCrew(view, cell, now = Date.now()) {
  const t = view?.timeline;
  if (!t?.helpers?.length) return "";
  const m = progressModel(view, now);
  if (!m) return "";
  const pick = pickedHelper(cell, t);
  const build = m.blocks.at(-1)?.kind === "build";
  const lead = sentence(m);
  const rows = [row({
    id: "", on: pick === null, tone: lead.pill ? "wait" : lead.tone, name: "Lead",
    full: pct(t.context.at(-1)?.[1]),
    said: m.live && t.lead_waiting === true ? "waiting for its helpers" : t.open ? worked(m.upTo - t.open.from) : lead.pill ?? lead.words,
  })];
  for (const h of listed(t)) {
    const time = worked(helperWorked(h, m.end));
    const working = m.live && atWork(h);
    // One still at work when its run ended has no ending of its own.
    const end = ENDED[h.state] ?? ENDED.unknown;
    rows.push(row({
      id: h.id, on: pick === h.id, name: helperName(h, t.helpers.indexOf(h)), deep: Boolean(h.by), over: !working,
      tone: working ? (build ? "build" : "fix") : end.tone,
      full: working ? pct(h.now) : "",
      said: !working && end.said ? `${end.said}, ${time}` : time,
      title: [h.why, h.model?.replace(/^[^/]*\//, ""), used(h), typeof h.most === "number" && `most context ${pct(h.most)}`].filter(Boolean).join("\n"),
    }));
  }
  return `<div class="crew" role="group" aria-label="The agents of this run">${rows.join("")}</div>`;
}
