// ─────────────────────────────────────────────────────────────────────────────
// THE PAGE PART — which conformance gates need a browser, and how long they get.
//
// The conformance pregate runs two kinds of check: the API part (boot, health,
// state shape, debug) which talks HTTP, and the page part (test ids, rendered
// structure, on-page hints) which needs a browser. When a grade selects only API
// checks there is no reason to start one — and when the page part does run, it
// gets a DEADLINE measured from a caller-chosen `start` (beforeAll entry in
// production) so one wedged build page cannot eat the whole cell's hook.
//
// A deadline alone only fires at cooperative checkpoints, so the budget offers
// two forms: `assert()` — throws `PAGE_BUDGET_MARKER` at a checkpoint — and
// `race(promise)` — rejects with `PAGE_BUDGET_MARKER` when the deadline passes
// before that single await settles, so a never-settling await is interrupted too.
//
// Both decisions are pure and live here so `.mjs` runners and `.ts` specs read
// the SAME rule: a second copy is how the runner and the verdict come to
// disagree about what was graded.
// ─────────────────────────────────────────────────────────────────────────────

import { gateInScope } from "../gate-results.mjs";

// The REQ-* setup-row prefixes whose check is measured THROUGH a browser page.
// A roster gate's `key` is the `checks.json` setup row's key, so the prefix is
// the classification: `REQ-RENDER/checker`, `REQ-TESTID/testid.{x}`, …
export const PAGE_PART_PREFIXES = ["REQ-TESTID/", "REQ-RENDER/", "REQ-HINT/"];

/** Does this conformance key name a check that looks at the page? */
export function isPageGateKey(key) {
  return typeof key === "string" && PAGE_PART_PREFIXES.some((p) => key.startsWith(p));
}

/**
 * Does this key need the browser PAGE part of the pregate?
 *
 * `REQ-TESTID/pregate` is the one exception: it is the harness-integrity check
 * that "the conformance run completes", measured with no browser at all. It
 * carries a page prefix but never opens a page.
 */
export function isPagePartGateKey(key) {
  return isPageGateKey(key) && key !== "REQ-TESTID/pregate";
}

/**
 * Will this pass run the page part?
 *
 * `scope` is the pass's selector — `{ layer, checks }` with either field null,
 * or `null` for a full grade. The page part runs when any conformance
 * page-part gate is IN SCOPE, judged by the SAME membership rule the verdict
 * uses (`gateInScope`, `gate-results.mjs`): a `checks` set naming the gate by id
 * or REQ-* key, or a `layer` at or above the gate's. Deciding from the check set
 * alone was wrong: a `--layer 1 --checks-file <backend-union>` pass holds ~60
 * layer-1 page gates, and skipping the page left them `not_run` — a FAIL with
 * zero problems.
 */
export function pagePartNeeded(roster, scope) {
  if (scope == null) return true;
  return roster.gates.some(
    (g) => g.phase === "conformance" && isPagePartGateKey(g.key) && gateInScope(g, scope),
  );
}

/** The ids of the conformance gates the page part is responsible for. */
export function pageGateIds(roster) {
  return new Set(
    roster.gates.filter((g) => g.phase === "conformance" && isPagePartGateKey(g.key)).map((g) => g.id),
  );
}

// The marker the deadline throws. The report finds it by these exact words and
// turns an exceeded page budget into a problem of its own, never a silent extra
// runner. The words reach the model through REQ-TESTID/dom's line, so they say
// what happened, not what the grader calls it.
export const PAGE_BUDGET_MARKER = "it was still waiting on your page when its time ran out";

// The pregate deadline, measured from beforeAll entry. Sized by two measurements:
// `deadline + abort_path < 30_000` (the Playwright beforeAll hook — abort path
// measured at ~28 ms) AND `deadline − pre_page > 18_100` (the largest measured
// legitimate page part — pre-page measured at ~135 ms). 26_000 clears both.
export const DEFAULT_PREGATE_DEADLINE_MS = 26_000;

// The fixed ceiling on a best-effort teardown close (browser/page close). It is
// a cap, not a deadline: `bounded()` races the close against the tighter of this
// and whatever is left of the page budget, and never latches the page abort —
// every page check above was already measured, so a slow close is not an abort.
export const PAGE_CLOSE_CAP_MS = 2_000;

/**
 * Make the page part's deadline.
 *
 * `budgetMs` is measured from `start` (caller-chosen; beforeAll entry in
 * production). Returns:
 *
 *   `assert()` — a cooperative checkpoint: throws `PAGE_BUDGET_MARKER` once the
 *   deadline has passed (strictly past it; exactly at it does not throw), else
 *   returns silently.
 *
 *   `race(promise)` — interrupts ONE awaitable: resolves with the step's value,
 *   or rejects with `PAGE_BUDGET_MARKER` when the deadline passes first, so a
 *   single await that never settles is still cut off.
 *
 *   `bounded(promise, capMs)` — best-effort teardown bound: races `promise`
 *   against the tighter of `remaining()` and `capMs`, resolves `true`/`false`,
 *   never rejects, never latches the abort flag.
 *
 *   `aborted()` — true once the deadline has fired (or `abort()` was called);
 *   `abort()` — latches the flag now, for a page-path throw that marks checks
 *   not-graded outside a budget race.
 *
 *   `remaining()` — milliseconds left (negative once past the deadline), and
 *   `deadline` — the absolute time.
 *
 * `now`, `budgetMs`, `start`, `setTimer` and `clearTimer` are injectable so a
 * test can move the clock and drive the race with no real sleep.
 */
export function createPageBudget({
  now = Date.now,
  budgetMs = DEFAULT_PREGATE_DEADLINE_MS,
  start = now(),
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (id) => clearTimeout(id),
} = {}) {
  const deadline = start + budgetMs;
  const remaining = () => deadline - now();
  let aborted = false;
  function markAborted() {
    aborted = true;
  }
  function isAborted() {
    return aborted;
  }

  function assert() {
    if (remaining() < 0) {
      markAborted();
      throw new Error(PAGE_BUDGET_MARKER);
    }
  }

  // Race one awaitable against the deadline. Resolves with the step's value, or
  // rejects with PAGE_BUDGET_MARKER when the deadline passes first. Only the
  // losing step's SETTLEMENT is swallowed here: its continuation keeps running
  // after its own awaits, so a step whose body writes findings must guard those
  // writes with `aborted()` (pregate.ts's countedElement does). The budget timer
  // is cleared when the step wins so a fast page part leaves no dangling timer.
  function race(promise) {
    const ms = remaining();
    if (ms <= 0) {
      markAborted();
      return Promise.reject(new Error(PAGE_BUDGET_MARKER));
    }
    return new Promise((resolve, reject) => {
      let settled = false;
      let timer;
      const finish = (fn, value) => {
        if (settled) return;
        settled = true;
        if (timer !== undefined) clearTimer(timer);
        fn(value);
      };
      timer = setTimer(() => {
        markAborted();
        finish(reject, new Error(PAGE_BUDGET_MARKER));
      }, ms);
      Promise.resolve(promise).then(
        (v) => finish(resolve, v),
        (e) => finish(reject, e),
      );
    });
  }

  // Best-effort teardown bound: race `promise` against the tighter of the
  // remaining page budget and a fixed cap. Never rejects and never latches the
  // abort flag — a slow teardown is not a page-part abort (every page check
  // above was already measured). Resolves true when the promise settles first,
  // false when the cap/deadline wins or the promise rejects.
  function bounded(promise, capMs) {
    const cap = Math.min(Math.max(0, remaining()), capMs);
    if (cap <= 0) return Promise.resolve(false);
    return new Promise((resolve) => {
      let settled = false;
      let timer;
      const done = (value) => {
        if (settled) return;
        settled = true;
        if (timer !== undefined) clearTimer(timer);
        resolve(value);
      };
      timer = setTimer(() => done(false), cap);
      Promise.resolve(promise).then(
        () => done(true),
        () => done(false),
      );
    });
  }

  return { assert, race, remaining, deadline, aborted: isAborted, abort: markAborted, bounded };
}

/**
 * Wrap a mutator so it becomes a no-op once the budget has aborted. The page
 * part's `countedElement` passes its `add` through this so a raced-but-losing
 * call that resumes after an internal await cannot append a finding after the
 * budget has already aborted and the partial findings were spliced.
 */
export function abortAware(fn, isAborted) {
  return (...args) => {
    if (isAborted()) return;
    return fn(...args);
  };
}
