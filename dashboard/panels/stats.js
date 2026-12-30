// PANEL PART: the stats strip at the head of the RUNS card.
import { esc } from "../board.js";

// THE STATS STRIP — readouts only (a label and a number). Two rows, never
// merged: BENCHMARK (true for anyone who clones this repo) and CUSTOM (true only
// where the contributor's services run). Both from GET /api/stats, derived nothing
// here (see control/runstats.mjs). Fixed slots: an unclaimed slot reads
// PLACEHOLDER; an unreachable source reads "—", never zero.

/** Positions per row. Padding is layout, so it is decided here, not in the API. */
const SLOTS = 7;

let stats = { bench: [], custom: [], custom_manifest_attached: false, loaded: false };
let statsAt = 0;
let statsInFlight = false;
const STATS_MIN_INTERVAL_MS = 5000;

/**
 * Fire-and-forget, throttled; read on the next render so the board never
 * waits on a slow service.
 */
export function maybeRefreshStats() {
  if (statsInFlight) return;
  const now = Date.now();
  if (stats.loaded && now - statsAt < STATS_MIN_INTERVAL_MS) return;
  statsInFlight = true;
  fetch(`/api/stats`)
    .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`))))
    .then((body) => {
      stats = { ...body, loaded: true };
    })
    .catch(() => {
      // The control plane failed: every slot reads unreachable.
      stats = { bench: [], custom: [], custom_manifest_attached: false, loaded: true, unreachable: true };
    })
    .finally(() => {
      statsInFlight = false;
      statsAt = Date.now();
    });
}

/** One claimed position: its label, and its reading or "—". */
function slot(st) {
  const val =
    st.state === "ok"
      ? `<span class="snum bright">${esc(String(st.value))}</span>`
      : `<span class="snum null">—</span>`;
  return `<span class="slot"><span class="kick">${esc(st.label)}</span>${val}</span>`;
}

/** One unclaimed position. It holds the geometry until a number is chosen. */
function vacant() {
  return `<span class="slot vacant"><span class="kick">PLACEHOLDER</span><span class="snum null">—</span></span>`;
}

function strip(zone, list) {
  const filled = list.slice(0, SLOTS).map(slot);
  while (filled.length < SLOTS) filled.push(vacant());
  return `
    <div class="strip ${zone.toLowerCase()}">
      <span class="kick zone">${esc(zone)}</span>
      <div class="slots">${filled.join(`<span class="sep">|</span>`)}</div>
    </div>`;
}

/** The two stat rows, as the card's leading block (.ledger-lead). */
export function renderStats() {
  return `
    <div class="ledger-lead">
      ${strip("BENCHMARK", stats.bench ?? [])}
      ${strip("CUSTOM", stats.custom ?? [])}
    </div>`;
}
