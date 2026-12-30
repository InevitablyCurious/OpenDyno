// SWITCHES — the drawer's switches. A switch shows a state by its position.
// SERVER-OWNED switches (DEV MODE — control.capabilities.dev_mode) are rendered
// and POSTed, never copied locally. Browser-local launch preferences (the
// grading-machine share) live in localStorage.
// localStorage can throw on access (private windows, blocked storage); every read
// and write is wrapped and falls back to the default.

import { esc } from "../board.js";

const GRADER_WORKER_TARGET_KEY = "bench.graderWorkerTarget";

/** The default, also the container's fallback when nothing is sent. */
export const GRADER_TARGET_DEFAULT = 0.7;

/** Coarse on purpose: a dial, not a tuning surface. */
export const GRADER_TARGET_CHOICES = [0.25, 0.5, 0.7, 0.9, 1];

/**
 * How much of the grading machine to use, default 70%. This is not a measurement
 * variable: it changes how many grading workers start, never the verdicts
 * (scripts/verify_worker_parity.py checks this). A share of what is free at
 * grading time.
 */
export function graderWorkerTarget() {
  try {
    const raw = Number(window.localStorage.getItem(GRADER_WORKER_TARGET_KEY));
    if (Number.isFinite(raw) && raw > 0 && raw <= 1) return raw;
  } catch {
    /* Storage blocked: use the default. */
  }
  return GRADER_TARGET_DEFAULT;
}

/** Persist it. Silent no-op when storage is unavailable. */
export function setGraderWorkerTarget(fraction) {
  const n = Number(fraction);
  if (!Number.isFinite(n) || n <= 0 || n > 1) return;
  try {
    window.localStorage.setItem(GRADER_WORKER_TARGET_KEY, String(n));
  } catch {
    /* Storage blocked: the choice just won't stick. */
  }
}

// ── debounce ── a switch gets double-tapped; repeat activations of the same
// control inside the window are swallowed (for dev mode a second POST would race
// the refreshing poll).

const lastFired = new Map();
export const SWITCH_DEBOUNCE_MS = 350;

export function debounced(key, ms = SWITCH_DEBOUNCE_MS) {
  const now = Date.now();
  const prev = lastFired.get(key) ?? 0;
  if (now - prev < ms) return true;
  lastFired.set(key, now);
  return false;
}

// ── render ──

/**
 * One switch row: state is "on" | "off" | "unknown". Unknown (no answer from
 * the control plane) is never drawn as off.
 */
export function renderSwitch({ name, desc, state, attr, disabled = false, note = null, warn = null }) {
  const unknown = state === "unknown";
  const on = state === "on";
  const off = !on && !unknown;
  return `
    <div class="sw-row" data-state="${unknown ? "unknown" : on ? "on" : "off"}">
      <div class="sw-text">
        <span class="sw-name">${esc(name)}</span>
        <span class="sw-desc">${esc(desc)}</span>
      </div>
      <button class="sw${on ? " on" : ""}${unknown ? " unknown" : ""}"
              role="switch"
              aria-checked="${unknown ? "mixed" : String(on)}"
              aria-label="${esc(name)}"
              ${attr}="${on ? "off" : "on"}"
              ${disabled || unknown ? "disabled" : ""}>
        <span class="sw-track"><span class="sw-knob"></span></span>
      </button>
    </div>
    ${unknown ? `<div class="sw-note bad">${esc("no answer from the control plane — this is not OFF, it is no answer")}</div>` : ""}
    ${note ? `<div class="sw-note bad">${esc(note)}</div>` : ""}
    ${warn ? `<div class="sw-warn" role="note">${esc(warn)}</div>` : ""}`;
  void off;
}
