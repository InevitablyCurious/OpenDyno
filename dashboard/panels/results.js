// PANEL: RUNS — one line per run: what it ran, how it ended, what it cost, and the
// fingerprint of what it ran on. Two lines are never set against each other here:
// comparing is the work of whoever ran them (docs/comparing.md).

import { dur, esc, nul, tok } from "../board.js";
import { maybeRefreshStats, renderStats } from "./stats.js";
import { renderResetButton } from "./treereset.js";
import { renderRestoreButton } from "./restore.js";

/** Lines whose whole fingerprint is on show (view state, off the payload). */
const open = new Set();

export function toggleResult(run) {
  if (!open.delete(run)) open.add(run);
}

const day = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const when = (iso) => { const t = new Date(iso ?? ""); return Number.isNaN(t.getTime()) ? nul("—") : esc(day.format(t)); };
const shown = (v, format) => (v === null || v === undefined ? nul("—") : esc(format(v)));

/** How the run came out, in as few words as it takes. */
function outcome(r) {
  const { steps } = r;
  const at = r.step === null ? "" : `step ${r.step}${steps ? ` of ${steps}` : ""}`;
  if (r.running) return `<span class="rs-going">running${at ? `, ${esc(at)} passed` : ""}</span>`;
  if (r.why_not) return `<span class="rs-not">${esc(r.why_not)}${at ? `, ${esc(at)} passed` : ""}</span>`;
  if (r.passed) return `<span class="rs-ok">finished${steps ? `, ${steps} of ${steps}` : ""}</span>`;
  return `<span>${esc(at ? `${at} passed` : "no step passed")}${r.ending ? `, ${esc(r.ending)}` : ""}</span>`;
}

const COLUMNS = ["Started", "Model", "Harness", "Result", "Cost", "Tokens", "Turns", "Time", "Fingerprint"];

function line(r) {
  const code = r.fingerprint;
  return `
    <button type="button" class="rs-line${open.has(r.run) ? " open" : ""}" data-k="${esc(r.run)}" data-result="${esc(r.run)}" aria-expanded="${open.has(r.run)}">
      <span>${when(r.started_at)}</span>
      <span class="rs-model">${shown(r.model, String)}<small>${esc(r.provider ?? "")}</small></span>
      <span class="rs-model">${shown(r.harness, (h) => h.replace("@", " "))}<small>${esc(r.setup ? `with ${r.setup}` : "")}</small></span>
      <span>${outcome(r)}</span>
      <span class="rs-cost">${shown(r.cost_usd, (n) => `$${n < 0.1 && n > 0 ? n.toFixed(3) : n.toFixed(2)}`)}</span>
      <span>${shown(r.tokens, tok)}</span>
      <span>${shown(r.turns, (n) => n.toLocaleString("en-US"))}</span>
      <span>${shown(r.seconds, dur)}</span>
      <span class="rs-code">${shown(code, (c) => (open.has(r.run) ? c : c.slice(0, 8)))}</span>
    </button>`;
}

function body(results) {
  if (!results) return `<div class="ledger-empty">The control plane didn't answer, so the runs can't be shown.</div>`;
  if (!results.length) return `<div class="ledger-empty">No runs yet. START opens the first one.</div>`;
  return `
    <div class="rs-cols">${COLUMNS.map((c) => `<span>${esc(c)}</span>`).join("")}</div>
    <div>${results.map(line).join("")}</div>`;
}

export function renderResults(board) {
  maybeRefreshStats();
  return `
    <section class="ledger">
      ${renderStats()}
      <div class="ledger-head">
        <span class="ttl">RUNS</span>
        <span class="spacer"></span>
        ${renderRestoreButton(board)}
        ${renderResetButton(board)}
      </div>
      ${body(board.results ?? null)}
    </section>`;
}
