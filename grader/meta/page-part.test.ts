// THE PAGE PART: the skip decision, and the deadline that bounds it.
//
// Two pure functions in `lib/page-part.mjs` carry the whole change, and both
// have a specific failure mode that a future edit could silently reintroduce:
//
//   1. `pagePartNeeded` must decide from the pass's SCOPE — `{ layer, checks }`,
//      either field null, or `null` for a full grade — and it must use the SAME
//      membership rule the verdict uses, `gateInScope` from `gate-results.mjs`
//      (a `checks` set naming the gate by id or REQ-* key, or a `layer` at or
//      above the gate's). Deciding from the check set alone is wrong: a
//      `--layer 1 --checks-file <backend-union>` pass holds ~60 layer-1 page
//      gates, and skipping the page left them `not_run` — a FAIL with zero
//      problems. The invariant case below pins the page decision to
//      `gateInScope`, so a second membership rule fails loudly.
//   2. `createPageBudget` must bound the page part exactly: `assert()` throws
//      when the budget is exceeded and `race(promise)` rejects when a single
//      await outlives it, both read from an injectable clock and injectable
//      timers. A sleep-and-race implementation would make this file slow and
//      flaky, and would decide the deadline by when the test happened to wake
//      rather than by elapsed time. The clock is moved and the timer is fired
//      here; nothing sleeps.
//
// Both are pure: no runner, no target, no server, no real timers.
import { describe, expect, it } from "vitest";

import { gateInScope } from "../gate-results.mjs";
import {
  PAGE_BUDGET_MARKER,
  PAGE_CLOSE_CAP_MS,
  abortAware,
  createPageBudget,
  isPagePartGateKey,
  pageGateIds,
  pagePartNeeded,
} from "../lib/page-part.mjs";

// A small roster shaped like the real one: conformance gates carry the
// `checks.json` setup-row KEY (which is what classifies them) and the layer
// `layers.json` stamps them at, so a layer scope is judged; code gates carry
// `key: null` and no layer. Every id below starts with `c-` so a scope naming an
// ID can never be mistaken for one naming a key.
const roster = {
  gates: [
    { id: "c-boot", key: "REQ-BIND/boot", phase: "conformance", layer: 3 },
    { id: "c-state", key: "REQ-STATE/state.{x}", phase: "conformance", layer: 3 },
    { id: "c-checker", key: "REQ-RENDER/checker", phase: "conformance", layer: 2 },
    { id: "c-testid", key: "REQ-TESTID/testid.{x}", phase: "conformance", layer: 1 },
    { id: "c-dom", key: "REQ-TESTID/dom", phase: "conformance", layer: 1 },
    { id: "c-pregate", key: "REQ-TESTID/pregate", phase: "conformance", layer: 1 },
    { id: "G01", key: null, phase: "backend" },
  ],
};

// ─────────────────────────────────────────────────────────────────────────────
// 1. THE SKIP DECISION — from the pass's SCOPE (layer ∪ checks), by the verdict's
//    own `gateInScope` rule
// ─────────────────────────────────────────────────────────────────────────────

describe("pagePartNeeded — the page part runs when any conformance page gate is in scope", () => {
  it("runs for a full grade: no scope at all may hold page checks", () => {
    // `null` is the full grade. It is not a scope that excluded the page: it may
    // hold anything, so the page part must be available.
    expect(pagePartNeeded(roster, null)).toBe(true);
  });

  it("skips a check set of API-only conformance keys", () => {
    // Boot is measured over HTTP. Scoping to ONLY it must not start a browser.
    expect(pagePartNeeded(roster, { checks: new Set(["REQ-BIND/boot"]) })).toBe(false);
    // The `{x}` template is a page-family key but this one is state, not page.
    expect(pagePartNeeded(roster, { checks: new Set(["REQ-STATE/state.{x}"]) })).toBe(false);
  });

  it("skips a check set of backend code checks", () => {
    expect(pagePartNeeded(roster, { checks: new Set(["G01"]) })).toBe(false);
  });

  it("runs for a selected page singleton key", () => {
    expect(pagePartNeeded(roster, { checks: new Set(["REQ-RENDER/checker"]) })).toBe(true);
  });

  it("runs for a selected page template key", () => {
    expect(pagePartNeeded(roster, { checks: new Set(["REQ-TESTID/testid.{x}"]) })).toBe(true);
  });

  it("runs when a page gate is selected BY ID, not by key", () => {
    // `gateInScope` names a gate by `checks.has(gate.id) || checks.has(gate.key)` —
    // a scope addressing the gate by its roster id is just as authoritative as
    // one addressing it by its key.
    expect(pagePartNeeded(roster, { checks: new Set(["c-checker"]) })).toBe(true);
  });

  it("skips the pregate harness-integrity check — it carries a page prefix but opens no page", () => {
    expect(pagePartNeeded(roster, { checks: new Set(["REQ-TESTID/pregate"]) })).toBe(false);
  });

  it("runs for a LAYER that puts page gates in scope, even when the check set names none", () => {
    // THE BUG this pins. A layer phase graded `--layer 1 --checks-file
    // <backend-union>` names no page key, yet ~60 layer-1 page gates are in scope
    // (layer ∪ checks). Deciding from the check set alone skipped the page part
    // and left every one of them `not_run` — FAIL with zero problems.
    expect(pagePartNeeded(roster, { layer: 1, checks: new Set(["G01", "REQ-BIND/boot"]) })).toBe(true);
  });

  it("runs for a layer alone, with no check set", () => {
    expect(pagePartNeeded(roster, { layer: 1, checks: null })).toBe(true);
    // c-checker is layer 2: a layer-2 scope grades everything at or below 2, so
    // it reaches c-checker too — the layer is a CEILING, not an exact match.
    expect(pagePartNeeded(roster, { layer: 2, checks: null })).toBe(true);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 1b. THE INVARIANT — the page decision IS `gateInScope`, never a second rule
//
// The verdict decides what was graded with `gateInScope`; the pregate decides
// whether to open a page with `pagePartNeeded`. If the two ever disagree, page
// gates come out `not_run` (a FAIL with no problem to tell) or a browser is paid
// for nothing. So the page decision is pinned to the verdict's own predicate for
// every scope shape — a future hand-rolled membership check fails here.
// ─────────────────────────────────────────────────────────────────────────────

describe("pagePartNeeded — the page decision is the verdict's own membership rule", () => {
  it("equals `any conformance page-part gate in scope` for every scope shape", () => {
    const scopes: Array<[string, unknown]> = [
      ["full grade", null],
      ["layer 1", { layer: 1, checks: null }],
      ["layer 2", { layer: 2, checks: null }],
      ["layer 3", { layer: 3, checks: null }],
      ["checks: backend only", { checks: new Set(["G01"]) }],
      ["checks: API conformance only", { checks: new Set(["REQ-BIND/boot"]) }],
      ["layer 1 ∪ backend union", { layer: 1, checks: new Set(["G01", "REQ-BIND/boot"]) }],
      ["checks: pregate only", { checks: new Set(["REQ-TESTID/pregate"]) }],
    ];

    for (const [label, scope] of scopes) {
      // `gateInScope` destructures its scope, so `null` cannot be handed to it;
      // the full grade is the empty selector — both bounds null ⇒ every gate is
      // in scope, which is the same answer the predicate gives for `{}`.
      const expected = roster.gates.some(
        (g) => g.phase === "conformance" && isPagePartGateKey(g.key) && gateInScope(g, scope ?? {}),
      );
      expect(pagePartNeeded(roster, scope), label).toBe(expected);
    }
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 2. KEY CLASSIFICATION — the prefixes, minus the one exception
// ─────────────────────────────────────────────────────────────────────────────

describe("isPagePartGateKey — a page prefix, minus the pregate exception", () => {
  it("classifies a render key as the page part", () => {
    expect(isPagePartGateKey("REQ-RENDER/checker")).toBe(true);
  });

  it("classifies a test-id key as the page part", () => {
    expect(isPagePartGateKey("REQ-TESTID/dom")).toBe(true);
  });

  it("excludes the pregate key despite its page prefix", () => {
    expect(isPagePartGateKey("REQ-TESTID/pregate")).toBe(false);
  });

  it("excludes a state key that is measured without a page", () => {
    expect(isPagePartGateKey("REQ-STATE/state.pip")).toBe(false);
  });

  it("excludes a null key (a code gate carries no conformance key)", () => {
    expect(isPagePartGateKey(null)).toBe(false);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 3. THE RESPONSIBILITY SET — exactly the gates the page part owns
// ─────────────────────────────────────────────────────────────────────────────

describe("pageGateIds — the conformance gates the page part is responsible for", () => {
  it("holds the page-part gates and only those", () => {
    const ids = pageGateIds(roster);
    expect(ids.has("c-checker")).toBe(true);
    expect(ids.has("c-testid")).toBe(true);
    expect(ids.has("c-dom")).toBe(true);
    // The pregate exception, the API gate, the state gate: not page-part.
    expect(ids.has("c-pregate")).toBe(false);
    expect(ids.has("c-boot")).toBe(false);
    expect(ids.has("c-state")).toBe(false);
    // A backend code gate is never in the conformance page part.
    expect(ids.has("G01")).toBe(false);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 4. THE DEADLINE — thrown exactly past the budget, on an injected clock
//
// `now` is a function the test owns, so the clock jumps instead of the test
// sleeping. A sleep-based implementation cannot satisfy this ordering: the
// boundary case (`elapsed === budget`) does not throw, one millisecond later
// does, and no real timer is ever started. The budget is an OBJECT now —
// `assert`, `race`, `remaining` and `deadline` all read the same
// `start`-anchored clock, so a test can pin all four against one `t`.
// ─────────────────────────────────────────────────────────────────────────────

describe("createPageBudget — throws exactly when the budget is exceeded", () => {
  it("passes inside the budget, passes on the boundary, throws one millisecond past it", () => {
    let t = 0;
    const budget = createPageBudget({ now: () => t, budgetMs: 100, start: 0 });

    t = 50;
    expect(() => budget.assert()).not.toThrow();

    // The boundary is inclusive: elapsed === budgetMs has not exceeded it.
    t = 100;
    expect(() => budget.assert()).not.toThrow();

    // One millisecond past, and the marker is thrown — loud and greppable so the
    // report can turn an exceeded budget into a problem of its own.
    t = 101;
    expect(() => budget.assert()).toThrow(PAGE_BUDGET_MARKER);
  });

  it("reports the deadline and the remaining time off the same clock", () => {
    let t = 0;
    const budget = createPageBudget({ now: () => t, budgetMs: 100, start: 0 });

    // The deadline is the absolute time; `remaining()` is deadline − now().
    expect(budget.deadline).toBe(100);

    t = 50;
    expect(budget.remaining()).toBe(50);

    t = 100;
    expect(budget.remaining()).toBe(0);

    // Past the deadline the remainder goes negative — the raw figure, not a
    // clamped zero, so the report can quote how far over the part ran.
    t = 101;
    expect(budget.remaining()).toBe(-1);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 5. THE ANCHOR — the deadline is measured from ENTRY, not from the page part
//
// The budget starts where the caller says (`start` = beforeAll entry in
// production), so the page part's own slice is `deadline − pre_page`. Anchoring
// the deadline at the page part instead would hand the page a full budget ON TOP
// of the pre-page cost and blow the hook it is meant to bound.
// ─────────────────────────────────────────────────────────────────────────────

describe("createPageBudget — the deadline is anchored at entry and beats the hook", () => {
  it("keeps the remaining page budget inside the deadline after a pre-page cost", () => {
    let t = 0;
    const budget = createPageBudget({ now: () => t, budgetMs: 26_000, start: 0 });

    // A pre-page cost is spent before the page part starts. The page's slice is
    // what is LEFT of the entry-anchored deadline, not a fresh 26 s.
    t = 7_000;
    expect(budget.remaining()).toBe(19_000);

    // The largest measured legitimate page part (18.1 s) still fits.
    t = 7_000 + 18_100;
    expect(() => budget.assert()).not.toThrow();

    // One millisecond past the anchored deadline it throws.
    t = 26_001;
    expect(() => budget.assert()).toThrow(PAGE_BUDGET_MARKER);

    // The deadline plus the measured abort path (~28 ms) stays under the
    // Playwright beforeAll hook it exists to bound.
    expect(budget.deadline).toBe(26_000);
    expect(budget.deadline + 28).toBeLessThan(30_000);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 6. THE RACE — ONE never-settling await is interrupted at the deadline
//
// `assert` only fires at a cooperative checkpoint, so a single await that never
// settles would hang the hook. `race` puts an injected timer beside the step, so
// a test fires the deadline by hand: instant, deterministic, and no real timer.
// ─────────────────────────────────────────────────────────────────────────────

describe("createPageBudget — race aborts a single never-settling step", () => {
  it("rejects with the marker when the deadline passes before the step settles", async () => {
    let t = 0;
    let fire: (() => void) | undefined;
    const budget = createPageBudget({
      now: () => t,
      budgetMs: 100,
      start: 0,
      // Capture the budget timer's callback; a fake id is enough.
      setTimer: (fn) => {
        fire = fn;
        return 1;
      },
      clearTimer: () => {},
    });

    const never = new Promise(() => {});
    const raced = budget.race(never);
    expect(typeof raced.then).toBe("function");

    // The clock passes the deadline and the budget timer fires — the race must
    // reject even though the step it wraps never settles.
    t = 101;
    fire?.();

    await expect(raced).rejects.toThrow(PAGE_BUDGET_MARKER);
  });

  it("resolves with the step's value when the step wins before the deadline", async () => {
    let t = 0;
    let fire: (() => void) | undefined;
    let cleared = false;
    const budget = createPageBudget({
      now: () => t,
      budgetMs: 100,
      start: 0,
      setTimer: (fn) => {
        fire = fn;
        return 1;
      },
      clearTimer: () => {
        cleared = true;
      },
    });

    await expect(budget.race(Promise.resolve(7))).resolves.toBe(7);

    // The budget timer is cleared when the step wins, so no dangling timer is
    // left to fire later; the captured callback is now a harmless no-op.
    expect(cleared).toBe(true);
    expect(() => fire?.()).not.toThrow();
  });

  it("rejects immediately when already past the deadline", async () => {
    let t = 500;
    const budget = createPageBudget({
      now: () => t,
      budgetMs: 100,
      start: 0,
      setTimer: () => 1,
      clearTimer: () => {},
    });

    // Already past the deadline: the step is never awaited at all.
    await expect(budget.race(Promise.resolve(1))).rejects.toThrow(PAGE_BUDGET_MARKER);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 7. THE TEARDOWN BOUND — a never-settling close is cut at the tighter of the
//    remaining budget and the fixed cap; it never rejects and never latches
//    the abort flag (a slow close is not a page-part abort).
// ─────────────────────────────────────────────────────────────────────────────

describe("createPageBudget — bounded teardown", () => {
  it("cuts a never-settling close at the fixed cap and reports false", async () => {
    let t = 0;
    let fire: (() => void) | undefined;
    let timerMs: number | undefined;
    const budget = createPageBudget({
      now: () => t,
      budgetMs: 26_000,
      start: 0,
      setTimer: (fn, ms) => {
        fire = fn;
        timerMs = ms;
        return 1;
      },
      clearTimer: () => {},
    });

    // One second in, plenty of budget left: the cap is the fixed 2 s.
    t = 1_000;
    const never = new Promise(() => {});
    const bounded = budget.bounded(never, PAGE_CLOSE_CAP_MS);
    expect(typeof bounded.then).toBe("function");
    expect(timerMs).toBe(PAGE_CLOSE_CAP_MS);

    fire?.();
    await expect(bounded).resolves.toBe(false);
  });

  it("caps at the remaining budget when less than the close cap", async () => {
    let t = 0;
    let fire: (() => void) | undefined;
    let timerMs: number | undefined;
    const budget = createPageBudget({
      now: () => t,
      budgetMs: 26_000,
      start: 0,
      setTimer: (fn, ms) => {
        fire = fn;
        timerMs = ms;
        return 1;
      },
      clearTimer: () => {},
    });

    // 500 ms left of the 26 s budget: the cap tightens to that, not 2 s.
    t = 25_500;
    const never = new Promise(() => {});
    const bounded = budget.bounded(never, PAGE_CLOSE_CAP_MS);
    expect(timerMs).toBe(500);

    fire?.();
    await expect(bounded).resolves.toBe(false);
  });

  it("resolves true when the close settles inside the cap and clears the timer", async () => {
    let t = 0;
    let fire: (() => void) | undefined;
    let cleared = false;
    const budget = createPageBudget({
      now: () => t,
      budgetMs: 26_000,
      start: 0,
      setTimer: (fn) => {
        fire = fn;
        return 1;
      },
      clearTimer: () => {
        cleared = true;
      },
    });

    t = 1_000;
    await expect(budget.bounded(Promise.resolve(undefined), PAGE_CLOSE_CAP_MS)).resolves.toBe(true);
    expect(cleared).toBe(true);
    expect(() => fire?.()).not.toThrow();
  });

  it("resolves false immediately when already past the deadline without arming a timer", async () => {
    let armed = false;
    const budget = createPageBudget({
      now: () => 26_001,
      budgetMs: 26_000,
      start: 0,
      setTimer: () => {
        armed = true;
        return 1;
      },
      clearTimer: () => {},
    });

    await expect(budget.bounded(new Promise(() => {}), PAGE_CLOSE_CAP_MS)).resolves.toBe(false);
    expect(armed).toBe(false);
  });

  it("never latches the abort flag on a teardown timeout", async () => {
    let t = 0;
    let fire: (() => void) | undefined;
    const budget = createPageBudget({
      now: () => t,
      budgetMs: 26_000,
      start: 0,
      setTimer: (fn) => {
        fire = fn;
        return 1;
      },
      clearTimer: () => {},
    });

    expect(budget.aborted()).toBe(false);
    t = 1_000;
    const bounded = budget.bounded(new Promise(() => {}), PAGE_CLOSE_CAP_MS);
    fire?.();
    await expect(bounded).resolves.toBe(false);
    expect(budget.aborted()).toBe(false);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 8. THE ABORT FLAG — latched the moment the budget fires, and a mutator wrapped
//    in abortAware writes nothing once it has
// ─────────────────────────────────────────────────────────────────────────────

describe("createPageBudget — abort flag latches the moment the budget fires", () => {
  it("is false before, and true after the deadline timer fires", async () => {
    let t = 0;
    let fire: (() => void) | undefined;
    const budget = createPageBudget({
      now: () => t,
      budgetMs: 100,
      start: 0,
      setTimer: (fn) => {
        fire = fn;
        return 1;
      },
      clearTimer: () => {},
    });

    expect(budget.aborted()).toBe(false);

    const raced = budget.race(new Promise(() => {}));
    t = 101;
    fire?.();
    await expect(raced).rejects.toThrow(PAGE_BUDGET_MARKER);

    expect(budget.aborted()).toBe(true);
  });

  it("latches when assert() throws past the deadline", () => {
    const budget = createPageBudget({ now: () => 101, budgetMs: 100, start: 0 });
    expect(budget.aborted()).toBe(false);
    expect(() => budget.assert()).toThrow(PAGE_BUDGET_MARKER);
    expect(budget.aborted()).toBe(true);
  });

  it("latches when race() is called already past the deadline", async () => {
    const budget = createPageBudget({
      now: () => 101,
      budgetMs: 100,
      start: 0,
      setTimer: () => 1,
      clearTimer: () => {},
    });
    await expect(budget.race(Promise.resolve(1))).rejects.toThrow(PAGE_BUDGET_MARKER);
    expect(budget.aborted()).toBe(true);
  });

  it("abort() latches the flag for an out-of-band not-graded throw", () => {
    const budget = createPageBudget({ now: () => 0, budgetMs: 100, start: 0 });
    expect(budget.aborted()).toBe(false);
    budget.abort();
    expect(budget.aborted()).toBe(true);
  });
});

describe("abortAware — a mutator after the budget fires writes nothing", () => {
  it("passes writes through before abort and drops them after", () => {
    const written: unknown[][] = [];
    let aborted = false;
    const record = abortAware((...args: unknown[]) => {
      written.push(args);
    }, () => aborted);

    record("REQ-TESTID/checker — …", "want", "observed");
    expect(written).toHaveLength(1);

    aborted = true;
    record("REQ-RENDER/checker — …", "want", "late write after abort");
    expect(written).toHaveLength(1);
  });

  it("a mutator wired to the budget writes nothing after the budget fires", async () => {
    let t = 0;
    let fire: (() => void) | undefined;
    const budget = createPageBudget({
      now: () => t,
      budgetMs: 100,
      start: 0,
      setTimer: (fn) => {
        fire = fn;
        return 1;
      },
      clearTimer: () => {},
    });

    const written: unknown[][] = [];
    const record = abortAware((...args: unknown[]) => {
      written.push(args);
    }, budget.aborted);

    record("REQ-TESTID/checker — …", "want", "observed");
    expect(written).toHaveLength(1);

    const raced = budget.race(new Promise(() => {}));
    t = 101;
    fire?.();
    await expect(raced).rejects.toThrow(PAGE_BUDGET_MARKER);

    record("REQ-RENDER/checker — …", "want", "late write after abort");
    expect(written).toHaveLength(1);
  });
});
