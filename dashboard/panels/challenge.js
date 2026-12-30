// CHALLENGES — what a run builds. The list comes from the control plane; with only one
// that can run there is nothing to choose, and the start screen doesn't ask.

const MIN_INTERVAL_MS = 5000;

let state = { loaded: false, challenges: [] };
let inFlight = false;
let lastAt = 0;

/** Fire-and-forget, read on the next render. */
export function refreshChallenges() {
  if (inFlight) return;
  const now = Date.now();
  if (state.loaded && now - lastAt < MIN_INTERVAL_MS) return;
  inFlight = true;
  fetch(`/api/challenges`)
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
    .then((body) => {
      state = {
        loaded: true,
        challenges: Array.isArray(body?.challenges) ? body.challenges : [],
      };
    })
    .catch(() => {
      // Without an answer the start names no challenge and gets the installation's own.
      state = { loaded: true, challenges: [] };
    })
    .finally(() => {
      inFlight = false;
      lastAt = Date.now();
    });
}

/** The challenges a run can build. */
export function readyChallenges() {
  return state.challenges.filter((c) => c.ready);
}
