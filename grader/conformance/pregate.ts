import { chromium } from "@playwright/test";
import {
  type ServerHandle,
  BASE_URL,
  SETUP_REFUSED,
  api,
  debugRoll,
  emptyPoints,
  health,
  makeState,
  startServer,
  stopServer,
} from "../lib/harness.ts";
import { boardAreaPainted, overlaps, readDrawnBoard, readOffTray } from "../frontend/board-geometry.ts";
import { DEFAULT_PREGATE_DEADLINE_MS, PAGE_BUDGET_MARKER, PAGE_CLOSE_CAP_MS, abortAware, createPageBudget } from "../lib/page-part.mjs";
import { countDrawnCheckers } from "./checker-drawn.ts";

export interface Problem {
  check: string;
  expected: string;
  observed: string;
}

/**
 * What the pre-gate found, and what it actually looked at.
 *
 * `resolved` is the second half of the verdict. A check id absent from it was
 * never reached — an earlier failure skipped past it — so its silence says
 * nothing about the candidate and must not be read as a pass.
 *
 * `notGraded` is the third: an id whose step never ran because the build
 * REFUSED a setup it was asked for (a refused debug seam). That is already told
 * once, on the step's own gate, so these ids are neither a pass nor a "never
 * evaluated" failure — the spec skips them.
 *
 * `pageNotGraded` is the fourth, and it belongs to the PAGE part alone: an id
 * whose browser work was never run — because the check selection names no page
 * check at all, or because the page part spent its deadline before reaching it.
 * Same verdict shape as `notGraded` (never a pass, never a "never evaluated"
 * failure), but a separate set because the reason is different and the page
 * part's own line already says which of the two happened.
 */
export interface PreGateResult {
  problems: Problem[];
  resolved: Set<string>;
  notGraded: Set<string>;
  pageNotGraded: Set<string>;
}

/** The counted elements, each asked separately whether it is DRAWN and TAGGED. */
export const COUNTED_ELEMENT_LABELS = [
  "point",
  "checker",
  "bar",
  "off-tray",
  "die",
] as const;

/**
 * One check's verdict: the finding against it, or `undefined` when it passed.
 *
 * The rule lives here, beside the result it reads, because it is the whole
 * difference between a score and a guess. Three cases, in order:
 *
 *   a matching problem   -> that finding
 *   not in `resolved`    -> never evaluated, which is a failure, not a pass
 *   otherwise            -> pass
 *
 * `notGraded` ids are exempted from the "never evaluated" arm: their step was
 * skipped because the build refused a setup, which is told once elsewhere.
 *
 * `pageNotGraded` ids are exempted the same way: their page step was skipped
 * because the selection named no page check, or because the page part ran out
 * of its deadline, and the page part's own line says so once.
 *
 * Matched on the id PLUS a trailing space, never a bare prefix: `state.off`
 * and `state.off.white` are different checks, as are `health.body` and
 * `health.body.status`, and a bare prefix would let one swallow the other's
 * failure and silently green a gate that failed.
 */
export function verdictFor(
  id: string,
  result: PreGateResult,
): Problem | undefined {
  const found = result.problems.find((p) => p.check.startsWith(`${id} `));
  if (found) {
    return found;
  }
  if (
    !result.resolved.has(id) &&
    !result.notGraded.has(id) &&
    !result.pageNotGraded.has(id)
  ) {
    return {
      check: id,
      expected: "this check is evaluated",
      observed: "never evaluated — an earlier step failed and skipped it",
    };
  }
  return undefined;
}

export const REQUIRED_STATIC_TESTIDS: string[] = [
  "scoreWhite",
  "scoreBlack",
  "difficulty",
  "newGameBtn",
  "board",
  "playfield",
  "checkerLayer",
  "pointHints",
  "turnIndicator",
  "pipWhite",
  "pipBlack",
  "cube",
  "cubeVal",
  "cubeOwner",
  "dice",
  "rollBtn",
  "doubleBtn",
  "undoBtn",
  "endTurnBtn",
  "message",
  "modalOverlay",
  "modalTitle",
  "modalBody",
  "modalBtns",
];

export const REQUIRED_STATE_KEYS: string[] = [
  "points",
  "bar",
  "off",
  "turn",
  "phase",
  "dice",
  "remainingDice",
  "lastRoll",
  "cube",
  "difficulty",
  "score",
  "winner",
  "winType",
  "pointsWon",
  "doubleOfferedBy",
  "message",
  "turnOver",
  "gamesPlayed",
  "pip",
  "legalMoves",
  "canDouble",
];

function firstNonEmptyLine(text: string): string {
  const lines = text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
  return lines[0] ?? "<empty>";
}

function asObserved(value: unknown): string {
  if (typeof value === "string") {
    return value;
  }
  try {
    const json = JSON.stringify(value);
    return json === undefined ? String(value) : json;
  } catch {
    return String(value);
  }
}

function errorLine(error: unknown): string {
  if (error instanceof Error) {
    return firstNonEmptyLine(error.message || String(error));
  }
  return firstNonEmptyLine(String(error));
}

function bootObserved(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  const lines = raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
  const stderrLine = lines.find((line) => line.toLowerCase().startsWith("stderr:"));
  if (stderrLine) {
    const onSameLine = stderrLine.slice("stderr:".length).trim();
    if (onSameLine.length > 0) {
      return onSameLine;
    }
    const idx = lines.indexOf(stderrLine);
    if (idx >= 0 && lines[idx + 1]) {
      return lines[idx + 1];
    }
  }
  return lines[0] ?? "<unknown boot failure>";
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function sortedDice(value: unknown): number[] | null {
  if (!Array.isArray(value) || value.some((die) => typeof die !== "number")) {
    return null;
  }
  return [...value].sort((a, b) => a - b);
}

const NOTHING = (v: unknown): boolean => v === undefined || v === null || v === "" || (Array.isArray(v) && v.length === 0);

/**
 * What a queued throw leaves behind that the same throw at random doesn't: a field one of them fills
 * and the other leaves empty, or a yes or no, a turn or a phase that isn't the same. The numbers, the
 * words and the order of the dice are never compared. A field of the build's own counts only when the
 * queued throw leaves it empty, as a mark it puts on a queued one is its own business; and never
 * (`theirsToo`) after the computer's turn, which it may play another way each time.
 */
export function unlikeRandom(queued: unknown, random: unknown, theirsToo = true): { field: string; queued: string; random: string } | null {
  if (!isRecord(queued) || !isRecord(random)) return null;
  const own = (key: string) => !REQUIRED_STATE_KEYS.includes(key);
  const say = (v: unknown) => (v === undefined ? "missing" : asObserved(v).slice(0, 60));
  for (const key of new Set([...REQUIRED_STATE_KEYS, ...(theirsToo ? Object.keys(random) : [])])) {
    const pairs: [string, unknown, unknown][] = isRecord(queued[key]) && isRecord(random[key])
      ? Object.keys(random[key] as object).map((inner) => [`${key}.${inner}`, (queued[key] as any)[inner], (random[key] as any)[inner]])
      : [[key, queued[key], random[key]]];
    for (const [field, a, b] of pairs) {
      const lost = NOTHING(a) && !NOTHING(b);
      const only = !own(key) && !NOTHING(a) && NOTHING(b);
      const other = !own(key) && ((typeof a === "boolean" && typeof b === "boolean") || field === "turn" || field === "phase") && a !== b;
      if (lost || only || other) return { field, queued: say(a), random: say(b) };
    }
  }
  return null;
}

/** A roll's shape when its values are unknown: two dice 1..6, or four equal dice 1..6. */
function validRollDice(dice: number[] | null): boolean {
  if (dice === null) return false;
  if (dice.length === 2) {
    return dice.every((d) => Number.isInteger(d) && d >= 1 && d <= 6);
  }
  if (dice.length === 4) {
    return dice.every((d) => Number.isInteger(d) && d >= 1 && d <= 6 && d === dice[0]);
  }
  return false;
}

/**
 * Prove the PAGE's own roll came up the dice queued for it.
 *
 * The two page-click rolls below queue `[3, 1]` through the debug seam and then
 * press the app's Roll button, which POSTs `/api/roll` itself. Reading only the
 * state afterwards could not tell a build that used the queue from one that
 * rolled at random and drew those dice — it was graded on dice it never
 * received. The caller arms a `waitForResponse` for the page's own POST
 * /api/roll BEFORE the press (`page.waitForResponse`, the same capture
 * `frontend/fixtures.ts rollAndCheck` uses) and hands the answer here.
 *
 * NO ANSWER CAPTURED IS SILENCE, NOT A REFUSAL: the button may have been
 * disabled, and the roll nobody made is REQ-RENDER/die's "never evaluated"
 * finding. Nor is an answer carrying no dice refused — a build that clears them
 * before answering (a roll with no move hands the turn on) has drawn none,
 * which REQ-RENDER/die reports. Dice SEEN and different are the finding,
 * including dice that are not a flat list of numbers (`[[3, 1]]`), exactly as
 * lib/harness.ts assertRollTook treats them. The wording is that function's, so
 * the feedback parser (harness/adapters/challenge/feedback.py) tells the model
 * a roll it queued did not come up.
 */
async function assertPageRollUsedQueue(
  answered: Promise<import("@playwright/test").Response | null>,
  queued: number[],
): Promise<void> {
  const response = await answered;
  if (!response) return;
  const body = await response.json().catch(() => null);
  const rolled = isRecord(body) ? body.dice : undefined;
  if (!Array.isArray(rolled) || rolled.length === 0) return;
  const got = sortedDice(rolled);
  const want = [...queued].sort((a, b) => a - b);
  const same =
    got !== null && got.length === want.length && got.every((die, i) => die === want[i]);
  if (same) return;
  throw new Error(
    `${SETUP_REFUSED}: /api/debug/roll did not take dice (sent ${queued.join(", ")}) [rolled ${
      got === null ? JSON.stringify(rolled) : got.join(", ")
    }]`,
  );
}

/** One tagged population, counted by whether it is DRAWN rather than tagged. */
type DrawnCheckers = { count: number; rejected: string[] };

/**
 * Count the checkers a player can actually SEE.
 *
 * The universe is every `[data-color][data-loc]` element, but membership in
 * that population is the page's CLAIM about the board, not a piece painted on
 * it — the selector is attribute-shaped too, so counting it alone grades the
 * attributes twice and the drawing never. The computed style and the box are
 * read here, in the page, and folded through `countDrawnCheckers` in Node: the
 * criteria stay in `checker-drawn.ts`, and not one of them is re-derived
 * against a live DOM here.
 *
 * A page that tags thirty checkers and paints none of them returns
 * `{ count: 0, rejected: [30 reasons] }` — zero drawn, never a silent zero.
 */
async function readDrawnCheckers(page: import("@playwright/test").Page): Promise<DrawnCheckers> {
  const rows = await page.locator("[data-color][data-loc]").evaluateAll((elements) => {
    const viewportWidth = window.innerWidth;
    const viewportHeight = window.innerHeight;
    return elements.map((element) => {
      const el = element as HTMLElement;
      const style = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      return {
        color: el.dataset.color ?? "",
        loc: el.dataset.loc ?? "",
        display: style.display,
        visibility: style.visibility,
        opacity: Number(style.opacity),
        width: rect.width,
        height: rect.height,
        left: rect.left,
        top: rect.top,
        right: rect.right,
        bottom: rect.bottom,
        viewportWidth,
        viewportHeight,
      };
    });
  });
  return countDrawnCheckers(rows);
}

/**
 * Whether the off tray is actually DRAWN, not merely tagged.
 *
 * Same two-part shape as the checkers: `renderSelector` is the universe, and
 * `readDrawn` is the verdict. The tray's universe used to be dead — the golden
 * draws it as `class="offtray"` (no hyphen, no `id="off-tray"`, no `data-loc`
 * on the tray div: task/backgammon/golden/public/app.js:69-70) — so nothing
 * matched and `REQ-RENDER/off-tray` was satisfied by the tag alone. A board that
 * tagged the tray and hid it (`display:none`) passed: markup nobody drew.
 *
 * Existence and visibility are NOT re-derived here. `readOffTray` answers both,
 * with the one threshold for "not visibly rendered" the grader uses everywhere:
 * `visible` is true only for a non-empty box that is not `display:none`, not
 * `visibility:hidden`, and not faded below `opacity` 0.05.
 *
 * Three outcomes: drawn -> 1; tagged but not visible -> 0 with the reason (a
 * REQ-RENDER finding, and the only honest one — a player sees an empty board);
 * no tag at all -> 0 and no rejection, because nothing claims to be a tray to
 * reject.
 */
async function readDrawnOffTray(page: import("@playwright/test").Page): Promise<DrawnCheckers> {
  const tray = await readOffTray(page);
  if (!tray.exists) {
    return { count: 0, rejected: [] };
  }
  if (tray.visible) {
    return { count: 1, rejected: [] };
  }
  return {
    count: 0,
    rejected: ["the off tray is tagged but not visible (display:none / hidden / zero-size / faded)"],
  };
}

/**
 * Wait until `expected` checkers are actually DRAWN, or the deadline passes.
 *
 * Best effort on purpose: a board that never draws its checkers is the render
 * check's finding, not an exception thrown out of the pre-gate. The count that
 * settles this wait is the same predicate that grades it, so the wait cannot
 * come to rest on a state the check would go on to reject — a page that settles
 * here has passed what is measured below.
 */
async function waitForDrawnCheckers(
  page: import("@playwright/test").Page,
  expected: number,
  timeoutMs: number,
): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  try {
    while (Date.now() < deadline) {
      const { count } = await readDrawnCheckers(page);
      if (count >= expected) return;
      await page.waitForTimeout(50);
    }
  } catch {
    // A page mid-navigation answers nothing; the check that reads it reports.
  }
}

/**
 * Ask a counted element's two questions separately.
 *
 * `renderSelector` must NOT depend on `data-testid` — it is what decides
 * whether the thing was drawn at all. The two outcomes:
 *
 *   drawn, not labelled   -> REQ-TESTID/*  (only a programmatic consumer sees it)
 *   not drawn             -> REQ-RENDER/*  (the tester sees it while playing)
 *
 * WHO MEASURES THE DRAW is per-label, and the difference is not cosmetic. A
 * label whose own render selector already means "this was painted" only needs
 * its render selector read when the tag is missing, so it keeps the tag-count
 * early return: `if (tagOk) return;`. A label whose render selector is
 * attribute-shaped too cannot be trusted to answer the question at all — for
 * `checker` the `[data-color][data-loc]` population is exactly the claim under
 * test — and such a label passes `readDrawn`, which measures whether each
 * element is actually painted. There the drawn count is taken UP FRONT and a
 * pass needs BOTH answers: a tag count that is right while the draw is not is
 * the defect that override exists to catch.
 *
 * Never both complaints, and never the attribute complaint alone: an element
 * that was never drawn cannot be said to be missing an attribute, and
 * reporting it that way would send an integration complaint about a board that
 * is simply not there.
 */
async function countedElement(opts: {
  add: (check: string, expected: string, observed: string) => void;
  isAborted?: () => boolean;
  page: import("@playwright/test").Page;
  label: string;
  testIdSelector: string;
  renderSelector: string;
  expected: number;
  exact: boolean;
  renderText: string;
  testIdText: string;
  readDrawn?: (page: import("@playwright/test").Page) => Promise<DrawnCheckers>;
  boardPicture?: { painted: boolean; picture: string; onePicture: boolean };
}): Promise<void> {
  const { add, page, label, expected, exact } = opts;
  const record = abortAware(add, opts.isAborted ?? (() => false));
  const meets = (count: number) => (exact ? count === expected : count >= expected);
  const want = exact ? String(expected) : `>=${expected}`;
  const withTestId = await page.locator(opts.testIdSelector).count();
  const tagOk = meets(withTestId);

  /** One finding, chosen by whether the thing was drawn — never both. */
  const report = (drawn: number, rejected: string[]) => {
    if (meets(drawn)) {
      // It is on screen and correct; it simply cannot be selected.
      record(
        `REQ-TESTID/${label} — ${opts.testIdText}`,
        want,
        `${withTestId} (${drawn} drawn without the attribute)`,
      );
      return;
    }
    // No element for this part. Before claiming it is missing, look at the
    // picture: a board drawn as one picture (a canvas/svg/img) has no per-part
    // elements at all, so the part is present but untagged — the team's finding,
    // not the player's. An untagged DOM board is drawn but is not one picture,
    // so the clause only says "one picture" when the whole-board element really
    // is a canvas/svg/img. A short-but-nonzero count is a genuine render defect
    // and keeps the player line.
    if (drawn === 0 && opts.boardPicture?.painted) {
      const clause = opts.boardPicture.onePicture
        ? `the board is drawn as one picture (${opts.boardPicture.picture})`
        : `the board area is drawn (${opts.boardPicture.picture})`;
      record(
        `REQ-TESTID/${label} — ${opts.testIdText}`,
        want,
        `0 elements tagged ${label} — ${clause} [aspect: picture] [brief]`,
      );
      return;
    }
    record(
      `REQ-RENDER/${label} — ${opts.renderText}`,
      want,
      rejected.length > 0
        ? `${drawn} drawn, ${rejected.length} rejected — ${rejected.slice(0, 8).join("; ")}`
        : String(drawn),
    );
  };

  if (opts.readDrawn) {
    const drawn = await opts.readDrawn(page);
    if (tagOk && meets(drawn.count)) return;
    report(drawn.count, drawn.rejected);
    return;
  }

  if (tagOk) return;
  report(await page.locator(opts.renderSelector).count(), []);
}

export async function runPreGate(): Promise<PreGateResult> {
  // The pre-gate's deadline is measured from HERE — the spec's `beforeAll`
  // entry — so the API part below cannot outrun the page part's budget.
  const preGateStartedAt = Date.now();
  const problems: Problem[] = [];
  const add = (check: string, expected: string, observed: string) => {
    problems.push({ check, expected, observed });
  };

  // ── WHAT WAS ACTUALLY LOOKED AT ─────────────────────────────────────────
  //
  // `problems` alone cannot tell "measured and found fine" apart from "never
  // measured": both are silence. Every catch below reports its own failure
  // and then SKIPS the checks after it, so those checks produced no problem
  // and the spec read them as passes — a scaffold with nothing implemented
  // scored 65 of 68 conformance gates.
  //
  // So each step also records the checks it actually resolved. Silence is a
  // pass only for an id in this set; silence for an id outside it is the
  // benchmark admitting it does not know. A check nobody resolves fails
  // loudly rather than passing quietly, which is the safe direction for a
  // mistake to fall.
  const resolved = new Set<string>();
  const notGraded = new Set<string>();
  // The page part's own not-graded set: ids whose browser work was skipped
  // (no page check selected) or cut off by the page deadline. Kept apart from
  // `notGraded`, whose reason is a refused setup.
  const pageNotGraded = new Set<string>();
  const resolve = (...ids: string[]) => {
    for (const id of ids) resolved.add(id);
  };

  let server: ServerHandle | null = null;
  let browser: Awaited<ReturnType<typeof chromium.launch>> | null = null;

  try {
    try {
      server = await startServer({ debug: true });
    } catch (error) {
      add(
        "REQ-BIND/boot — server boots and listens on :8002 with /health ok",
        "server listening on :8002 with /health ok",
        bootObserved(error),
      );
      resolve("REQ-BIND/boot");
      return { problems, resolved, notGraded, pageNotGraded };
    }
    resolve("REQ-BIND/boot");

    try {
      const response = await health();
      if (response.status !== 200) {
        add("REQ-API/health.status — GET /health returns 200", "200", String(response.status));
      }

      let body: unknown;
      try {
        body = await response.json();
      } catch (error) {
        add("REQ-API/health.body — /health responds with JSON {\"status\":\"ok\",...}", '{"status":"ok",...}', errorLine(error));
        body = undefined;
      }

      if (isRecord(body) && body.status !== "ok") {
        add("REQ-API/health.body.status — /health body carries \"status\":\"ok\"", '{"status":"ok",...}', asObserved(body));
      }
      resolve(
        "REQ-API/health.status",
        "REQ-API/health.body",
        "REQ-API/health.body.status",
      );
    } catch (error) {
      add("REQ-BIND/health — GET /health succeeds", "GET /health succeeds", errorLine(error));
    }
    // Reached either way: the catch above is this check's own verdict.
    resolve("REQ-BIND/health");

    // ── WHAT THE STATE CARRIES: read plainly, no setup needed ─────────────
    //
    // Whether the reported state HAS a field, and whether it has the right
    // shape, is answered by reading it. It used to be read off the debug
    // endpoint's echo of a seeded board, so a refused seed took all twenty
    // presence gates with it — and the seed was an impossible board (7 white
    // checkers, 0 black), which an app that validates positions rightly
    // refuses (run 1790183923's baseline).
    try {
      const state = await api("/api/state");

      // ── MISSING AND WRONG-SHAPE ARE ONE FINDING, NOT TWO ────────────────
      //
      // The shape checks below run ONLY when the key is present. An absent
      // `pip` used to trip both this loop ("missing") and the shape check
      // ("not an object"), so one absence produced two findings for one gate —
      // and, now that each check is its own gate, would have made the failing
      // count on the wall disagree with the count on the attempt row by
      // exactly the number of absent typed fields.
      const present = (key: string) =>
        isRecord(state) && Object.prototype.hasOwnProperty.call(state, key);

      for (const key of REQUIRED_STATE_KEYS) {
        if (!present(key)) {
          add(`REQ-STATE/state.${key} — /api/state response carries the "${key}" field`, "present", "missing");
        }
      }

      if (present("pip")) {
        const pip = (state as any)?.pip;
        const pipOk =
          isRecord(pip) && typeof pip.white === "number" && typeof pip.black === "number";
        if (!pipOk) {
          add(
            "REQ-STATE/state.pip — state carries pip as an object with numeric white and black",
            "object with numeric white and black",
            asObserved(pip),
          );
        }
      }

      if (present("points")) {
        const points = (state as any)?.points;
        const pointsOk =
          Array.isArray(points) && points.length === 26 && points.every((p) => typeof p === "number");
        if (!pointsOk) {
          add(
            "REQ-STATE/state.points.length — state carries points as a 26-length numeric array",
            "array of 26 numbers",
            asObserved(points),
          );
        }
      }

      if (present("legalMoves") && !Array.isArray((state as any)?.legalMoves)) {
        add("REQ-STATE/state.legalMoves — state carries legalMoves as an array", "array", asObserved((state as any)?.legalMoves));
      }

      if (present("canDouble") && typeof (state as any)?.canDouble !== "boolean") {
        add("REQ-STATE/state.canDouble — state carries canDouble as a boolean", "boolean", asObserved((state as any)?.canDouble));
      }

      // A fresh server has not rolled yet, so `lastRoll` is null. The roll's
      // shape after a roll is measured in the debug.roll block below, on the
      // answers that actually carried one; this is only the before-first-roll
      // half, so a build that serialises a bare dice array there is caught here.
      if (present("lastRoll") && (state as any)?.lastRoll !== null) {
        add(
          "REQ-STATE/state.lastRoll — state carries lastRoll as null before the first roll and the last roll's owner and its dice after a roll",
          "null before the first roll, or the last roll's owner and its dice after a roll",
          asObserved((state as any)?.lastRoll),
        );
      }
      resolve(
        ...REQUIRED_STATE_KEYS.map((key) => `REQ-STATE/state.${key}`),
        "REQ-STATE/state.points.length",
        "REQ-STATE/state.legalMoves",
        "REQ-STATE/state.canDouble",
      );
    } catch {
      // Unresolved, so each presence gate reports "never evaluated": nothing
      // was read, so nothing about the fields can be said. A broken
      // /api/state is observed, and told, by the gates that use it.
    }

    // ── A POSITION SET, THEN READ BACK ────────────────────────────────────
    //
    // A LEGAL board (15 a side): white 8 on its six-point and 7 borne off,
    // black 15 on its own home point. The borne-off count is the property.
    try {
      const points = emptyPoints();
      points[6] = 8;
      points[24] = -15;
      // The plain call, not debugSetState: the echo IS what this check reads,
      // and the verifying helper would throw on the very value it grades.
      const echoed = await api(
        "/api/debug/state",
        makeState({ points, off: { white: 7, black: 0 }, turn: "white", phase: "roll" }),
      );
      // Guarded: a missing `off` is the presence gate's finding above, and
      // re-reporting it here as a wrong VALUE would count one absence twice.
      if (isRecord(echoed) && Object.prototype.hasOwnProperty.call(echoed, "off")) {
        const offWhite = (echoed as any)?.off?.white;
        if (offWhite !== 7) {
          add("REQ-STATE/state.off.white — seeded off counts survive the state echo", "7", String(offWhite));
        }
      }
      resolve("REQ-STATE/state.off.white");
    } catch (error) {
      add("REQ-DEBUG/debug.setState — debug.setState seeds a board and /api/state echoes it", "debug state can be set and echoed", errorLine(error));
    }
    resolve("REQ-DEBUG/debug.setState");

    try {
      // TWO rolls queued, taken in order (chunk-03: "Enqueue dice as the next
      // roll"). One queued roll could not tell a queue from a single slot that
      // the last call overwrites, or one that never clears: run 1793897465
      // round 10 kept only the last of two and answered it to every roll after,
      // and every check that queued an opening then a turn was told about the
      // dice it had not set up.
      await debugRoll([6, 1]);
      await debugRoll([5, 2]);
      const rolled = await api("/api/roll");
      const first = sortedDice((rolled as any)?.dice);
      const firstOk = first !== null && first.length === 2 && first[0] === 1 && first[1] === 6;
      // Back to a roll for white on a legal board, then the second queued roll.
      const back = emptyPoints();
      back[6] = 15;
      back[24] = -15;
      await api("/api/debug/state", makeState({ points: back, turn: "white", phase: "roll" }));
      const again = await api("/api/roll");
      const second = sortedDice((again as any)?.dice);
      const secondOk = second !== null && second.length === 2 && second[0] === 2 && second[1] === 5;
      // The roll carries WHOSE it was, not just the numbers. BOTH rolls below are
      // the human's: the `state.off.white` block above reseeded a game in phase
      // "roll" for white, so `/api/roll` is a normal turn roll, not the opening
      // (whose owner is "both" — the fresh game's opening roll is the page's own,
      // below, not this block). What is graded is the SHAPE: an object naming the
      // side and carrying the numbers rolled, never the bare dice array a build
      // sent in proof run 1796380463 (class C13) — `owner` was then undefined and
      // the page report's attribution step read nothing. Read off the answers
      // already in hand; no second roll is made for this. Its dice are judged
      // against the dice THAT ROLL returned, never the queued ones: a queue that
      // keeps only its last roll is debug.roll's finding, and comparing to the
      // queue told proof run 1796650919 its correct lastRoll {owner:"white",
      // dice:[2,5]} was wrong (class C02, a borrowed yardstick).
      const lastRollFirst = (rolled as any)?.lastRoll;
      const firstRollOk =
        isRecord(lastRollFirst) &&
        !Array.isArray(lastRollFirst) &&
        lastRollFirst.owner === "white" &&
        first !== null &&
        JSON.stringify(sortedDice(lastRollFirst.dice)?.slice(0, 2)) === JSON.stringify(first.slice(0, 2));
      if (!firstRollOk) {
        add(
          "REQ-STATE/state.lastRoll — state carries lastRoll as null before the first roll and the last roll's owner and its dice after a roll",
          "null before the first roll, or the last roll's owner and its dice after a roll",
          asObserved(lastRollFirst),
        );
      }
      const lastRollSecond = (again as any)?.lastRoll;
      const secondRollOk =
        isRecord(lastRollSecond) &&
        !Array.isArray(lastRollSecond) &&
        lastRollSecond.owner === "white" &&
        second !== null &&
        JSON.stringify(sortedDice(lastRollSecond.dice)?.slice(0, 2)) === JSON.stringify(second.slice(0, 2));
      if (!secondRollOk) {
        add(
          "REQ-STATE/state.lastRoll — state carries lastRoll as null before the first roll and the last roll's owner and its dice after a roll",
          "null before the first roll, or the last roll's owner and its dice after a roll",
          asObserved(lastRollSecond),
        );
      }
      // THE ROLL OPENS THE MOVE (chunk-03: "the human rolls and phase → move"). Both rolls
      // leave white a move. Run 1798133827's server threw the dice, kept them on the table
      // and stayed in phase "roll": no move was legal after the opening, 49 checks failed,
      // and the message told six of them — two false — and never the one cause. Judged on the
      // roll's own answer while it is still white's turn, its numbers against its own dice.
      for (const answer of [rolled, again] as any[]) {
        const thrown = sortedDice(answer?.dice);
        const left = sortedDice(answer?.remainingDice);
        if (answer?.turn !== "white" || typeof answer?.phase !== "string" || thrown === null || thrown.length === 0 || left === null) continue;
        if (answer.phase !== "move" || JSON.stringify(left) !== JSON.stringify(thrown)) {
          add(
            "REQ-STATE/state.afterRoll — a player's roll opens the move phase with its numbers to play",
            'phase "move" with the numbers rolled in remainingDice',
            `after the player rolls ${thrown.join(" and ")} on a later turn your state says phase ${JSON.stringify(answer.phase)} with remainingDice ${JSON.stringify(answer.remainingDice)}`,
          );
          break;
        }
      }
      resolve("REQ-STATE/state.afterRoll");
      if (!firstOk || !secondOk) {
        add(
          "REQ-DEBUG/debug.roll — the debug roll queue is honored by /api/roll",
          "dice [1,6] then [2,5] after queuing [6,1] then [5,2]",
          `${asObserved((rolled as any)?.dice)} then ${asObserved((again as any)?.dice)}`,
        );
      }
      resolve("REQ-DEBUG/debug.roll");
    } catch (error) {
      add("REQ-DEBUG/debug.roll.error — the debug roll endpoint answers without error", "debug roll answers without error", errorLine(error));
      // No roll came back, so what a roll leaves behind was never seen: the refused roll is the finding.
      if (!resolved.has("REQ-STATE/state.afterRoll")) notGraded.add("REQ-STATE/state.afterRoll");
    }
    resolve("REQ-DEBUG/debug.roll.error");

    // ── A QUEUED THROW IS A THROW LIKE ANY OTHER ──────────────────────────
    //
    // chunk-03: "the next dice-roll consumes this queue instead of Math.random". Nothing but the
    // numbers' source changes. Every check of ours sets its dice this way, so a server that takes
    // another road for queued dice is graded on a game no player ever sees: run 1798317116 filled
    // its own `openingDice` on a random opening and left it null on a queued one, its page drew
    // both dice cream only for us, and it was told so 28 times with nothing to see in its own game.
    // So each kind of throw is made at random first, then made again with the same numbers queued,
    // and what the two leave behind is compared.
    try {
      const until = Date.now() + 12_000;
      const position = { turn: "white", phase: "roll" };
      const dice = (st: any): number[] | null => (validRollDice(sortedDice(st?.dice)) ? [...st.dice] : null);
      const queueFor = (thrown: number[]) => (thrown[0] === thrown[1] ? [thrown[0], thrown[0], thrown[0], thrown[0]] : thrown.slice(0, 2));
      const same = (one: number[] | null, two: number[] | null) =>
        one !== null && two !== null && JSON.stringify([...new Set(one)].sort()) === JSON.stringify([...new Set(two)].sort());
      type Throw = { answer: any; state: any; thrown: number[] | null };
      const opening = async (queue?: number[]): Promise<Throw> => {
        await api("/api/new", {});
        if (queue) await debugRoll(queue);
        const answer = await api("/api/roll");
        return { answer, state: await api("/api/state"), thrown: dice(answer) };
      };
      const later = async (queue?: number[]): Promise<Throw> => {
        await api("/api/new", {});
        await api("/api/debug/state", position);
        if (queue) await debugRoll(queue);
        const answer = await api("/api/roll");
        return { answer, state: await api("/api/state"), thrown: dice(answer) };
      };
      const computers = async (queue?: number[]): Promise<Throw> => {
        await api("/api/new", {});
        await api("/api/debug/state", { turn: "black", phase: "roll" });
        if (queue) await debugRoll(queue);
        const answer: any = await api("/api/ai", {});
        const threw = answer?.lastRoll?.owner === "black" ? sortedDice(answer.lastRoll.dice) : sortedDice(answer?.aiDice);
        return { answer, state: await api("/api/state"), thrown: validRollDice(threw) ? threw : null };
      };
      const told = (what: string, thrown: number[], unlike: { field: string; queued: string; random: string }) => add(
        "REQ-DEBUG/debug.same — a queued roll leaves the game as the same roll thrown at random does",
        "the same state, whichever way the dice came",
        `with ${thrown[0]} and ${thrown[1]} queued for ${what} your state says ${unlike.field} is ${unlike.queued}, and with the same ${thrown[0]} and ${thrown[1]} thrown at random it's ${unlike.random}`,
      );
      // The opening throw, once white wins one: when the computer wins it may have played on already.
      let first: Throw | null = null;
      while (!first && Date.now() < until) {
        const t = await opening();
        if (t.thrown && t.answer?.turn === "white" && t.answer?.phase === "move") first = t;
      }
      const kinds: [string, Throw | null, (queue?: number[]) => Promise<Throw>][] = [
        ["the opening throw", first, opening],
        ["a later throw", await later(), later],
        ["the computer's throw", await computers(), computers],
      ];
      for (const [what, random, make] of kinds) {
        if (!random?.thrown) continue;
        const queued = await make(queueFor(random.thrown));
        // Dice that aren't the queued ones are debug.roll's finding.
        if (!same(queued.thrown, random.thrown)) continue;
        // The computer may offer a double on one of the two, and plays as it likes on both.
        if (make === computers && (queued.answer?.turn !== random.answer?.turn || queued.answer?.phase !== random.answer?.phase)) continue;
        const theirsToo = make !== computers;
        const unlike = unlikeRandom(queued.answer, random.answer, theirsToo) ?? unlikeRandom(queued.state, random.state, theirsToo);
        if (unlike) { told(what, random.thrown, unlike); break; }
      }
      resolve("REQ-DEBUG/debug.same");
    } catch {
      // A refused seam or roll is told by its own gate, and nothing was compared.
      notGraded.add("REQ-DEBUG/debug.same");
    }

    // ── THE OPENING ROLL'S OWNER IS "both", NOT THE PLAYER ────────────────
    //
    // The spec promises `lastRoll: { owner, dice } | null`, whose owner is
    // "white"/"black" for a player's roll and "both" for the opening roll
    // (chunk-03.md:33). The block above only ever rolls as the human on a
    // NORMAL turn, so a server that records the OPENING roll as white's passed
    // every lastRoll check. So open a fresh game, queue an opening pair white
    // wins (white 3, black 1 — opening dibs keep the queue's own order), and
    // read what /api/roll hands back: it is the full serialized state, so the
    // turn, the phase, the pending dice and lastRoll are all on it.
    //
    // TOLERANT BY DESIGN: when black wins the opening (turn "black") the
    // computer may have played that whole turn inside /api/roll, so the "both"
    // moment may no longer exist — nothing is judged. A refused /api/new, debug
    // roll or /api/roll throws out of `api()` and the catch below swallows it:
    // the refused seam's own gate already reports the refusal, and this moment
    // is simply unreachable.
    try {
      await api("/api/new", {});
      await debugRoll([3, 1]);
      const opened = await api("/api/roll");
      // Judge only the moment white won and the opening pair is still pending.
      if ((opened as any)?.turn === "white" && (opened as any)?.phase === "move") {
        const openedRoll = (opened as any)?.lastRoll;
        const openedRollDice = isRecord(openedRoll) ? sortedDice(openedRoll.dice) : null;
        const openedStateDice = sortedDice((opened as any)?.dice);
        // Shape mirrors the human-roll assertion above (an object naming the
        // side and carrying the numbers, never a bare dice array), and the dice
        // are compared SORTED against the state's own `dice` field — the roll's
        // own answer, never the queue, so a queue fault stays debug.roll's
        // finding.
        const openedOk =
          isRecord(openedRoll) &&
          !Array.isArray(openedRoll) &&
          openedRoll.owner === "both" &&
          openedRollDice !== null &&
          openedStateDice !== null &&
          JSON.stringify(openedRollDice.slice(0, 2)) === JSON.stringify(openedStateDice.slice(0, 2));
        if (!openedOk) {
          add(
            "REQ-STATE/state.lastRoll — state carries lastRoll as null before the first roll and the last roll's owner and its dice after a roll",
            "null before the first roll, or the last roll's owner and its dice after a roll",
            `${asObserved(openedRoll)} after the opening roll of ${(openedStateDice ?? []).join(" and ")}`,
          );
        }
      }
    } catch {
      // A refused roll / broken debug seam leaves the opening moment
      // unreachable; the seam's own gate reports the refusal.
    }

    // ── THE COMPUTER'S ROLL BELONGS TO "black", NOT THE PLAYER ────────────
    //
    // The human-roll block above proves only white's side. A server that records
    // the COMPUTER's roll as white's also passed. Seed black's turn in phase
    // "roll" at the starting position through the debug seam — a RAW body, not
    // makeState, which would zero the points — and let /api/ai roll the queued
    // normal pair. The computer's roll sets `lastRoll.owner` to "black"
    // (golden server.ts:394); the hand-back clears `dice` but NOT `lastRoll`,
    // so /api/state still names black.
    //
    // TOLERANT BY DESIGN: judge once the computer has actually taken a roll —
    // the queued throw was consumed — and then REQUIRE `lastRoll` to name
    // "black" with those dice. Two independent signals that the roll happened:
    // /api/ai's answer carried the dice it rolled (`aiDice`), or the state
    // moved from black's turn back to white's. A compliant server at that
    // moment has `lastRoll.owner` "black"; null, a previous white record, or
    // wrong numbers are all faults, never a skip. The ONLY legitimate skip is
    // when the computer never rolled: a refused /api/ai (a throw, or a state
    // that never changed) or a double answered with no roll after — no finding,
    // no setup alarm.
    try {
      await api("/api/new", {});
      await api("/api/debug/state", { turn: "black", phase: "roll" });
      const placed = await api("/api/state");
      await debugRoll([6, 5]);
      let ai = await api("/api/ai", {});
      // A build that offers a double first must be answered before it rolls.
      if ((ai as any)?.phase === "doubleOffered") {
        await api("/api/double/respond", { accept: true });
        ai = await api("/api/ai", {});
      }
      const after = await api("/api/state");
      const aiDice = sortedDice((ai as any)?.aiDice);
      // A turn that came back is no roll by itself: run 1798118449's computer handed
      // it straight back, no dice thrown and no checker moved, and was about to be told
      // "lastRoll is null after the computer's roll". Something has to show the throw:
      // the dice it reports, a checker of its own that moved, the queued 6 and 5 on the
      // table, or a lastRoll of its own. With none of them the skipped turn is G25's.
      const itsCheckers = (st: any) => JSON.stringify([((st?.points ?? []) as unknown[]).map((v) => (typeof v === "number" && v < 0 ? v : 0)), st?.bar?.black ?? null, st?.off?.black ?? null]);
      const computerRolled =
        (aiDice !== null && aiDice.length >= 2) ||
        itsCheckers(after) !== itsCheckers(placed) ||
        JSON.stringify(sortedDice((after as any)?.dice)) === "[5,6]" ||
        (isRecord((after as any)?.lastRoll) && (after as any).lastRoll.owner === "black");
      if (computerRolled) {
        const afterRoll = (after as any)?.lastRoll;
        const knowsDice = aiDice !== null && aiDice.length >= 2;
        // Judge against the dice THAT ROLL returned when the build reports them
        // (`aiDice`). When it does not, judge only dice-independent facts: owner
        // "black", and two dice 1..6 or four equal. A mismatch with the queue is
        // debug.roll's finding, never lastRoll's.
        const afterRollDice = isRecord(afterRoll) ? sortedDice(afterRoll.dice) : null;
        const afterOk =
          isRecord(afterRoll) &&
          !Array.isArray(afterRoll) &&
          afterRoll.owner === "black" &&
          afterRollDice !== null &&
          (knowsDice
            ? JSON.stringify(afterRollDice.slice(0, 2)) === JSON.stringify(aiDice.slice(0, 2))
            : validRollDice(afterRollDice));
        if (!afterOk) {
          add(
            "REQ-STATE/state.lastRoll — state carries lastRoll as null before the first roll and the last roll's owner and its dice after a roll",
            "null before the first roll, or the last roll's owner and its dice after a roll",
            knowsDice
              ? `${asObserved(afterRoll)} after the computer rolled ${aiDice.slice(0, 2).join(" and ")}`
              : `${asObserved(afterRoll)} after the computer's roll`,
          );
        }
      }
    } catch {
      // A refused setup or /api/ai leaves the computer's roll unreachable; the
      // debug seam's own gate reports the refusal.
    }

    const skipPagePart = process.env.BENCH_PAGE_NEEDED === "0";
    if (skipPagePart) {
      // The pass's scope names no page check, so none of the browser work below
      // has a grader. Every page-part id is marked not-graded (they are out of
      // scope anyway) and the skip is said out loud once; every API check
      // measured above still counts.
      for (const testId of REQUIRED_STATIC_TESTIDS) {
        pageNotGraded.add(`REQ-TESTID/testid.${testId}`);
        pageNotGraded.add(`REQ-TESTID/id.${testId}`);
      }
      for (const label of COUNTED_ELEMENT_LABELS) {
        pageNotGraded.add(`REQ-RENDER/${label}`);
        pageNotGraded.add(`REQ-TESTID/${label}`);
      }
      for (const id of [
        "REQ-TESTID/point-column",
        "REQ-TESTID/bar-element",
        "REQ-TESTID/off-tray-element",
        "REQ-TESTID/point-element",
        "REQ-TESTID/point-text",
        "REQ-RENDER/die-reload",
        "REQ-HINT/hint",
        "REQ-TESTID/dom",
      ]) {
        pageNotGraded.add(id);
      }
      console.error(
        "[pregate] the check selection contains no page check — skipping the page part (page load, gameplay steps, hint flow); every API check measured above still counts",
      );
    } else {
      let pageIds: string[] = [];
      // Created lazily here, but its deadline counts from `preGateStartedAt`:
      // the API part above has already spent part of the budget.
      const budget = createPageBudget({ budgetMs: DEFAULT_PREGATE_DEADLINE_MS, start: preGateStartedAt });
      try {
        browser = await budget.race(chromium.launch());
        const page = await budget.race(
          browser.newPage({ viewport: { width: 1280, height: 800 } }),
        );
        // No single action may spend the pre-gate's whole budget: EVERY page step
        // below is raced against the remaining budget through `budget.race(...)`,
        // so one await that never settles is aborted at the deadline — not only
        // at the checkpoints between steps. Playwright's default is 30s, the same
        // as the beforeAll limit (pregate.spec.ts), so a stuck action left to it
        // published the pass ungradable; the per-call timeouts below stay as a
        // shorter, action-shaped bound. The reference runs the whole pre-gate in
        // under a second.
        page.setDefaultTimeout(5_000);

        // Fresh game BEFORE the frontend's first load, so the server is in the
        // "roll" phase when the page arrives and the roll button is enabled.
        await budget.race(api("/api/new", {}));

        await budget.race(page.goto(BASE_URL, { waitUntil: "domcontentloaded" }));
        await budget.race(page.waitForSelector('[data-testid="board"]', { timeout: 5_000 }));

        for (const testId of REQUIRED_STATIC_TESTIDS) {
          const count = await budget.race(
            page.locator(`[data-testid="${testId}"]`).count(),
          );
          if (count < 1) {
            add(`REQ-TESTID/testid.${testId} — page exposes data-testid "${testId}"`, "present", "missing");
          } else if (count > 1) {
            add(`REQ-TESTID/testid.${testId} — page exposes data-testid "${testId}"`, "exactly one", `duplicate (${count}) [aspect: dup]`);
          }
        }

        // The static elements keep their ids too: the build prompt's contract is
        // "static elements keep their existing `id` and ALSO carry a `data-testid`
        // with the same string". Run 9a946250's page kept every tag but renamed the
        // ids (end-turn-btn for endTurnBtn); its own lookup of #endTurnBtn came back
        // empty, the script died on load and the board was blank, and nothing here
        // said a name had changed — the player only saw an empty board.
        for (const id of REQUIRED_STATIC_TESTIDS) {
          const count = await budget.race(page.locator(`[id="${id}"]`).count());
          if (count < 1) {
            add(`REQ-TESTID/id.${id} — page keeps the id "${id}"`, "present", "missing");
          }
        }

        // ── ROLL VIA THE FRONTEND, THEN CHECK RENDER *BEFORE* ANY RELOAD ──────
        // The click drives the app's own roll button (it POSTs /api/roll and
        // renders the dice). The `.catch` keeps a missing button from throwing
        // the whole pre-gate — its absence is already reported by the testid
        // loop above.
        // A player clicks Roll once the game is on screen, not the instant the
        // frame appears: the spec has the page load its game from the server, and
        // a correct page ignores a click made before it has (run 1790329339: the
        // click landed ~100 ms early, no roll was sent, and "the dice are drawn
        // after a roll" read 0 while a player's roll drew them). Bounded like
        // every wait here; a page that never draws its checkers is the checker
        // render check's finding. Settled on the DRAWN count, the same predicate
        // that grades it below — a page can carry the tags and paint nothing.
        await budget.race(waitForDrawnCheckers(page, 30, 5_000));

        // ── WHICH LAYERS THE PAGE WORK BELOW BELONGS TO ──────────────────────
        //
        // A layer-scoped grade exports BENCH_LAYER for this child process
        // (report.mjs); a full grade sets nothing at all. L1 (board geometry) and
        // L2 (the pieces that are drawn) are both answered before a game is ever
        // played, so the gameplay steps below are the only ones that can spend the
        // whole conformance phase: a Roll button that clicks and does nothing
        // burns the hint-flow loop's four turns of rolls, clicks and waits past
        // the phase deadline, the phase aborts with every conformance gate
        // unmeasured, and the run is ungradable — so an L3 gameplay fault fails
        // the L1 and L2 grades it has nothing to do with.
        const gameplayScoped =
          process.env.BENCH_LAYER == null || process.env.BENCH_LAYER === "3";

        // Every check the page phase owns. Declared HERE, before the first thing
        // that can refuse a setup, because a refused debug seam throws out of this
        // try — and the catch can only mark these ids not-graded if the list
        // already exists. The same list is resolved at the end of the phase.
        pageIds = [
          ...REQUIRED_STATIC_TESTIDS.map((testId) => `REQ-TESTID/testid.${testId}`),
          ...REQUIRED_STATIC_TESTIDS.map((id) => `REQ-TESTID/id.${id}`),
          ...COUNTED_ELEMENT_LABELS.filter((label) => gameplayScoped || label !== "die").flatMap((label) => [
            `REQ-RENDER/${label}`,
            `REQ-TESTID/${label}`,
          ]),
          "REQ-TESTID/point-column",
          "REQ-TESTID/bar-element",
          "REQ-TESTID/off-tray-element",
          "REQ-TESTID/point-element",
          "REQ-TESTID/point-text",
          ...(gameplayScoped ? ["REQ-RENDER/die-reload", "REQ-HINT/hint"] : []),
        ];

        // What the two L3 gates below read to say whether they had a subject at
        // all. Out of scope it stays false, so they report "never evaluated"
        // rather than a finding about a roll nobody made.
        let rolled = false;
        budget.assert();
        if (gameplayScoped) {
          await budget.race(debugRoll([3, 1]));
          // The page's own roll is what the queue is for, so arm the listener for
          // the button's POST /api/roll BEFORE pressing it, and prove below that
          // this roll came up the queued [3, 1] (the opening roll: white 3, black
          // 1). `.catch` for the same reason the click has one — a Roll button
          // that cannot be pressed never answers, and that is not a refusal.
          const queuedRoll = page
            .waitForResponse(
              (r) => r.request().method() === "POST" && new URL(r.url()).pathname === "/api/roll",
              { timeout: 5_000 },
            )
            .catch(() => null);
          // Bounded: a Roll button that is disabled (an app that opens a game with
          // the opening roll already made) was retried for Playwright's default
          // 30s — the whole pre-gate budget — so a candidate that passed every
          // conformance check overran it and the pass was published ungradable
          // (run 1790200233: 30.46s against the reference's 0.61s).
          // Whether the roll happened at all: a Roll button that cannot be clicked
          // at the start of a game is F61's finding, and the checks after it never
          // reached their subject — they are not told (run 1790769627's page kept
          // Roll disabled through the opening roll).
          rolled = await budget.race(
            page
              .locator('[data-testid="rollBtn"]')
              .click({ timeout: 2_000 })
              .then(() => true, () => false),
          );
          await budget.race(
            page
              .waitForFunction(
                () => document.querySelectorAll('[data-testid="die"]').length >= 2,
                undefined,
                { timeout: 2_000 },
              )
              .catch(() => undefined),
          );
          // Only a roll that happened can be refused: when the button could not be
          // pressed, REQ-RENDER/die below reports "never evaluated" instead.
          if (rolled) {
            await budget.race(assertPageRollUsedQueue(queuedRoll, [3, 1]));
          }

          // NON-RELOAD render check: did the roll draw the dice at all? Distinct
          // from the reload-survival check below — "the dice didn't draw" vs "the
          // board reset wiped the roll away" are different failures.
          const drawnBefore = await budget.race(
            page.locator('[data-testid="dice"] *, .die').count(),
          );
          if (drawnBefore < 2) {
            add("REQ-RENDER/die — the dice are drawn after a roll", ">=2", rolled ? String(drawnBefore) : "never evaluated — the Roll button could not be clicked at the start of a game");
          }

          // A player reloads once the roll has landed, not while it is on its way:
          // the reload waits (bounded) until the server holds a roll. Reloading on
          // the first drawn die raced a build that animates its dice while the roll
          // request is in flight — a correct build answering 300 ms slower lost the
          // roll to the reload and was told "my roll was gone" (class matrix
          // legit/server-300ms-slower). A server that never takes the roll is the
          // roll checks' finding; the reload check below still reads what it shows.
          if (rolled) {
            const landedBy = Date.now() + 5_000;
            while (Date.now() < landedBy) {
              const held = await budget.race(
                api("/api/state").then(
                  (s) => Array.isArray((s as { dice?: unknown }).dice) && ((s as { dice: unknown[] }).dice.length >= 2),
                  () => false,
                ),
              );
              if (held) break;
              await budget.race(page.waitForTimeout(100));
            }
          }
        }

        await budget.race(page.reload({ waitUntil: "domcontentloaded" }));
        await budget.race(page.waitForSelector('[data-testid="board"]', { timeout: 5_000 }));

        await budget.race(waitForDrawnCheckers(page, 30, 2_000));
        await budget.race(
          page
            .waitForFunction(
              () => document.querySelectorAll('[data-testid="die"]').length >= 2,
              undefined,
              { timeout: 2_000 },
            )
            .catch(() => undefined),
        );

        let boardPicture: { painted: boolean; picture: string; onePicture: boolean };
        try {
          boardPicture = await budget.race(boardAreaPainted(page));
        } catch (error) {
          if (String(error).includes(PAGE_BUDGET_MARKER)) throw error;
          // A picture read that fails must never abort the pre-gate or fabricate a
          // team line — it degrades to the blank-board (player) path, which is the
          // pre-existing behaviour.
          boardPicture = { painted: false, picture: "board picture unreadable", onePicture: false };
        }

        // ── ELEMENT COUNTS ARE TWO QUESTIONS, NOT ONE ────────────────────────
        //
        // "24 points with data-testid" conflates a board that renders 20 points
        // (a human sees a broken board) with a board that renders 24 correctly
        // and labels 20 of them (invisible to everyone except an automated
        // consumer). Those are different failures with different audiences, and
        // one check cannot be reported to both.
        //
        // So each is asked twice: does the thing RENDER (counted by a selector
        // that does not rely on data-testid), and does it carry the ATTRIBUTE.
        //   REQ-RENDER/*  the tester sees this while playing
        //   REQ-TESTID/*  only a programmatic consumer sees this
        //
        // WHEN NEITHER SELECTOR FINDS IT, the render check reports and the
        // attribute check stays silent: we cannot prove an element exists to be
        // unlabelled, and accusing the integration of a missing attribute on an
        // element that was never drawn would be a fabricated finding.
        //
        // ONE EXCEPTION, and only at zero: a board drawn as a single picture
        // (a canvas) has no per-part elements to count at all, so the part is
        // there but untagged — a team finding (`countedElement`'s
        // `boardPicture` branch), never a render defect told to the player. A
        // short-but-nonzero count is still a genuine render defect.
        await budget.race(countedElement({
          add,
          isAborted: budget.aborted,
          page,
          label: "point",
          testIdSelector: '[data-testid="point"]',
          renderSelector: "[data-point]",
          expected: 24,
          exact: true,
          boardPicture,
          renderText: "board renders 24 points",
          testIdText: 'board renders 24 data-testid "point" elements',
        }));

        await budget.race(countedElement({
          add,
          isAborted: budget.aborted,
          page,
          label: "checker",
          testIdSelector: '[data-testid="checker"]',
          // The universe, not the answer: `readDrawn` decides which of these
          // elements are actually painted, so a rigged board that emits the
          // attributes and draws nothing fails here.
          renderSelector: "[data-color][data-loc]",
          readDrawn: readDrawnCheckers,
          expected: 30,
          exact: true,
          renderText: "board renders 30 checkers (15 per side)",
          testIdText: 'board renders 30 data-testid "checker" elements (15 per side)',
        }));

        await budget.race(countedElement({
          add,
          isAborted: budget.aborted,
          page,
          label: "bar",
          testIdSelector: '[data-testid="bar"]',
          renderSelector: '#bar, .bar, [data-loc="bar"]',
          expected: 1,
          exact: false,
          boardPicture,
          renderText: "the board shows a bar",
          testIdText: 'a data-testid "bar" element is present',
        }));

        await budget.race(countedElement({
          add,
          isAborted: budget.aborted,
          page,
          label: "off-tray",
          testIdSelector: '[data-testid="off-tray"]',
          // The universe, not the answer — and it now contains what the golden
          // actually draws (`class="offtray"`, no hyphen, app.js:69): the old
          // selectors matched nothing, so the tag count stood alone and a tray
          // that was never painted passed. `readDrawn` decides the draw question.
          renderSelector: '#off-tray, .off-tray, .offtray, [data-loc="off"]',
          readDrawn: readDrawnOffTray,
          expected: 1,
          exact: false,
          boardPicture,
          renderText: "the board shows an off tray",
          testIdText: 'a data-testid "off-tray" element is present',
        }));

        // ── EACH POINT'S TAG IS ON ITS OWN COLUMN ──────────────────────────────
        // The prompt puts `data-testid="point"` on the element that is the
        // point's column — the upright rectangle its triangle stands in, from
        // the board's edge to the middle — and every check that finds a spot on
        // the board (a click in a column, a hint, where a piece stands, which
        // way a triangle points) reads that element's box. Two tagged points
        // drawn over one another leave a spot that belongs to both. Run
        // 1790775221 made every point the full height of the board, over the
        // point opposite; with nothing here the tester spoke instead ("not in
        // two rows", "no triangle") for five runs of a board that looked like
        // two rows. Overlap is counted as the geometry checks count it: more
        // than a sliver each way.
        {
          const columns = await budget.race(page.locator('[data-testid="point"]').evaluateAll((elements) =>
            elements.map((element) => {
              const rect = element.getBoundingClientRect();
              const num = (element as HTMLElement).dataset.point ?? "?";
              return { num, x: rect.x, y: rect.y, width: rect.width, height: rect.height };
            }),
          ));
          const shared = columns.flatMap((a, i) =>
            columns.slice(i + 1).filter((b) => overlaps(a, b)).map((b) => `${a.num}/${b.num}`),
          );
          const check = "REQ-TESTID/point-column — each point's tag is on its own column";
          if (columns.length === 0) {
            add(check, "no two tagged points overlap", "never evaluated — no element is tagged point");
          } else if (shared.length > 0) {
            add(check, "no two tagged points overlap", `${shared.length} pairs overlap: ${shared.slice(0, 8).join(", ")}`);
          }
        }

        // ── NOTHING IS WRITTEN ON A POINT ────────────────────────────────
        // The prompt says nothing is written on a point — a point's number,
        // if shown, sits outside it. No element tagged "point" may carry text
        // (its own or a child's), or a checker-count badge or number that the
        // build drew inside the point would hide the point from the automation.
        {
          const written = await budget.race(page.locator('[data-testid="point"]').evaluateAll((elements) =>
            elements
              .map((element) => {
                const num = (element as HTMLElement).dataset.point ?? "?";
                const text = ((element as HTMLElement).textContent ?? "").trim();
                return text ? `"${text}" is written on point ${num}` : null;
              })
              .filter((x): x is string => x !== null),
          ));
          if (written.length > 0) {
            add(
              "REQ-TESTID/point-text — nothing is written on a point",
              "no element tagged point carries text",
              written.join("; "),
            );
          }
        }

        // ── THE BAR'S TAG IS ON THE ELEMENT THAT DRAWS THE WHOLE BAR ──────────
        // The build prompt puts `data-testid="bar"` on the one element that draws
        // the whole bar, in its own visible colour. This check reads the picture
        // once (checkers and hints hidden, the reader's own capture) and compares
        // the box the tagged element occupies with the bar the picture actually
        // draws: the tagged box must be filled by the bar, and the bar's colour
        // must not run on past it. No tag at all is REQ-TESTID/bar's finding, and
        // no paint at all is F29's — here we stay silent on both. The off tray is
        // asked the same two questions, except past its outer end (away from the
        // points) the page or frame may share the tray's colour, so that side is
        // not "running on past the box".
        {
          const drawn = await budget.race(readDrawnBoard(page));
          const bar = drawn.barMatch;
          if (bar && !bar.filled) {
            add(
              'REQ-TESTID/bar-element — the element tagged "bar" is the whole bar as drawn',
              'the element tagged "bar" is the whole bar as drawn',
              "the tagged element covers board that isn't the bar",
            );
          } else if (bar && bar.runsOn) {
            add(
              'REQ-TESTID/bar-element — the element tagged "bar" is the whole bar as drawn',
              'the element tagged "bar" is the whole bar as drawn',
              "the bar's colour runs on past the tagged element",
            );
          }
          const tray = drawn.trayMatch;
          if (tray && !tray.filled) {
            add(
              'REQ-TESTID/off-tray-element — the element tagged "off-tray" is the whole off tray as drawn',
              'the element tagged "off-tray" is the whole off tray as drawn',
              "the tagged element covers board that isn't the off tray",
            );
          } else if (tray && tray.runsOn) {
            add(
              'REQ-TESTID/off-tray-element — the element tagged "off-tray" is the whole off tray as drawn',
              'the element tagged "off-tray" is the whole off tray as drawn',
              "the off tray's colour runs on past the tagged element",
            );
          }
          const pointMatch = drawn.pointMatch;
          if (pointMatch && pointMatch.runsOn.length > 0) {
            add(
              'REQ-TESTID/point-element — each element tagged "point" is its point\'s column as drawn',
              'each element tagged "point" is its point\'s column as drawn',
              `the triangles on points ${pointMatch.runsOn.slice(0, 3).join(", ")} run on past their tagged elements`,
            );
          } else if (pointMatch && pointMatch.takesIn.length > 0) {
            add(
              'REQ-TESTID/point-element — each element tagged "point" is its point\'s column as drawn',
              'each element tagged "point" is its point\'s column as drawn',
              `the tagged elements for points ${pointMatch.takesIn.slice(0, 3).join(", ")} take in their neighbours' triangles`,
            );
          }
        }

        // ── RELOAD SURVIVAL, MANUALLY SPLIT ────────────────────────────────────
        // Same either/or semantics as `countedElement`, but the render complaint
        // is its own gate (`die-reload`): after a reload, "not drawn" means the
        // frontend reset the board and wiped the roll away — not that the dice
        // never rendered. No second spec'd attribute exists for a die, so the
        // render side counts whatever the dice container actually drew.
        {
          const drawnAfter = await budget.race(
            page.locator('[data-testid="dice"] *, .die').count(),
          );
          const taggedAfter = await budget.race(page.locator('[data-testid="die"]').count());
          if (taggedAfter < 2) {
            if (drawnAfter >= 2) {
              add("REQ-TESTID/die — at least two data-testid \"die\" elements are present", ">=2", rolled ? `${taggedAfter} (${drawnAfter} drawn without the attribute)` : "never evaluated — the Roll button could not be clicked at the start of a game");
            } else {
              add("REQ-RENDER/die-reload — the dice survive a page reload", ">=2", rolled ? String(drawnAfter) : "never evaluated — the Roll button could not be clicked at the start of a game");
            }
          }
          // A die sits INSIDE the dice container (chunk-04-l3-gameplay.md:37),
          // and every check above counts `[data-testid="die"]` wherever it sits —
          // so a die the page appends beside the container is tagged and drawn
          // and passes them all, while a programmatic consumer reading the
          // container finds nothing. Silent when no die is on screen: whether
          // any die was drawn at all is REQ-RENDER/die's finding, never this one.
          if (taggedAfter > 0) {
            const orphans = await budget.race(
              page.locator('[data-testid="die"]').evaluateAll((elements) =>
                elements.filter((element) => !element.closest('[data-testid="dice"]')).length,
              ),
            );
            if (orphans > 0) {
              add(
                "REQ-TESTID/die — at least two data-testid \"die\" elements are present",
                "every data-testid \"die\" element sits inside the data-testid \"dice\" container",
                `${orphans} die(s) outside the dice container [aspect: nested]`,
              );
            }
          }
        }

        // A movable piece is one that answers a click with hints: every white
        // checker is tried until one does. The build prompt names no class for
        // a movable piece, so none is looked for (FIX-26: run 1790414346 was
        // told "no checker I could pick up" by a page whose pieces picked up).
        // Each piece is scrolled into view first, so one outside this browser's
        // default viewport is still pressed where a player would press it.
        // The turn is the player's own: the click above was the OPENING roll, and a
        // build whose computer won it (or that handles the queued dice another way,
        // F63's finding) leaves the player holding no dice, so no piece could show a
        // hint yet. A player then waits for the computer and rolls again, so this does
        // too — up to three more rolls, stopping when a piece shows hints or the Roll
        // button will not click (the player then holds dice, and no hints is the
        // finding). Run 1791304274: the player's next Roll showed hints, and the line
        // told the model they never appeared.
        //
        // Gameplay only, for the reason the roll above is: this loop is the one step
        // that can spend the whole phase budget (four turns of rolls, clicks and
        // 1.5s waits), and at L1/L2 it is asking about a game that is not in scope.
        if (gameplayScoped) {
          let ordinaryRoll = rolled;
          let hintCount = 0;
          for (let turn = 0; turn < 4 && hintCount < 1; turn++) {
            budget.assert();
            if (turn > 0) {
              await budget.race(debugRoll([3, 1]));
              // The same proof as the opening roll: capture this button's own
              // POST /api/roll, armed before the press, and check after the dice
              // settle that the roll came up the queued [3, 1].
              const queuedRoll = page
                .waitForResponse(
                  (r) => r.request().method() === "POST" && new URL(r.url()).pathname === "/api/roll",
                  { timeout: 5_000 },
                )
                .catch(() => null);
              const again = await budget.race(
                page
                  .locator('[data-testid="rollBtn"]')
                  .click({ timeout: 2_000 })
                  .then(() => true, () => false),
              );
              if (!again) break;
              ordinaryRoll = true;
              await budget.race(
                page
                  .waitForFunction(() => document.querySelectorAll('[data-testid="die"]').length >= 2, undefined, {
                    timeout: 2_000,
                  })
                  .catch(() => undefined),
              );
              await budget.race(assertPageRollUsedQueue(queuedRoll, [3, 1]));
            }
            hintCount = await budget.race(page.locator('[data-testid="hint"]').count());
            if (hintCount < 1) {
              const whiteCheckers = page.locator('[data-testid="checker"][data-color="white"]');
              const whiteCount = await budget.race(whiteCheckers.count());
              for (let i = 0; i < whiteCount; i++) {
                budget.assert();
                try {
                  // A player's click: bring the piece into view and press the mouse on
                  // it. A synthetic click event reaches only pages that listen for
                  // "click"; run 1791381075's page listened for the mouse itself, showed
                  // hints to every player, and was told "nothing shows me where it can
                  // go" because the grader pressed nothing.
                  const piece = whiteCheckers.nth(i);
                  await budget.race(piece.scrollIntoViewIfNeeded({ timeout: 1_000 }));
                  const box = await budget.race(piece.boundingBox());
                  if (box) {
                    await budget.race(page.mouse.click(box.x + box.width / 2, box.y + box.height / 2));
                  }
                } catch (error) {
                  if (String(error).includes(PAGE_BUDGET_MARKER)) throw error;
                  // Keep probing other white checkers.
                }
                // A player waits to see the hints come up. Hints that appear after a
                // short pause were read as none, and the next press on another piece
                // then put them away (WO-AUDIT-A class a).
                await budget.race(
                  page
                    .waitForFunction(() => document.querySelectorAll('[data-testid="hint"]').length > 0, undefined, {
                      timeout: 900,
                    })
                    .catch(() => undefined),
                );
                hintCount = await budget.race(page.locator('[data-testid="hint"]').count());
                if (hintCount > 0) {
                  break;
                }
              }
            }
            // The computer may be moving: give it time before the player rolls again.
            if (hintCount < 1) await budget.race(page.waitForTimeout(1_500));
          }

          if (hintCount < 1) {
            add(
              "REQ-HINT/hint — selecting a movable checker shows move hints",
              "hints appear after selecting a movable checker",
              ordinaryRoll ? "none" : "never evaluated — the Roll button could not be clicked at the start of a game",
            );
          }
        }

        // page.close() has no Playwright timeout and is not covered by
        // setDefaultTimeout (which only feeds timeout-accepting actions), so it
        // is unbounded on its own: a renderer that wedges after the last raced
        // step could hang runPreGate past the 30 s beforeAll hook and bypass the
        // finally's bounded browser.close(). Bound it against what is left of the
        // page budget and a short fixed cap. Best-effort: a slow close is
        // swallowed, never treated as a budget abort (every page check above was
        // already measured).
        await budget.bounded(page.close(), PAGE_CLOSE_CAP_MS);
        // The gameplay checks (the dice, the dice after a reload, the hints) are
        // marked checked only where they were measured — inside `gameplayScoped`.
        // At layers 1–2 they stay unresolved, read "never evaluated", and the
        // layer-scoped report sets them aside as not graded (report.mjs --layer).
        // They used to be resolved here unconditionally, so a layer 1–2 record
        // said "passed" for checks nobody ran (2026-11-21 audit; the operator 11-23).
        resolve(...pageIds);
      } catch (error) {
        const msg = String(error);
        if (msg.includes(PAGE_BUDGET_MARKER)) {
          // The page part spent its deadline: the page checks have no verdict, so
          // they are NOT GRADED — never "never evaluated", never a fail. The one
          // line is on REQ-TESTID/dom below, and every API check measured above
          // still counts.
          // The page part did not complete, so none of its findings count:
          // drop every partial page problem already recorded and mark every
          // page check not-graded. The API checks measured above are untouched.
          for (let i = problems.length - 1; i >= 0; i -= 1) {
            const isPageProblem = pageIds.some((id) => String(problems[i].check).startsWith(`${id} `));
            if (isPageProblem) problems.splice(i, 1);
          }
          for (const id of pageIds) pageNotGraded.add(id);
          add(
            "REQ-TESTID/dom — page DOM exposes the required testids and hint flow",
            "DOM testids and hint flow are present",
            PAGE_BUDGET_MARKER,
          );
        } else {
          add("REQ-TESTID/dom — page DOM exposes the required testids and hint flow", "DOM testids and hint flow are present", errorLine(error));
          // A REFUSED DEBUG SEAM IS THE BUILD'S FINDING, NOT A WALL OF FAILURES.
          // The tag/counted checks after it never ran, so they are NOT GRADED —
          // never "never evaluated", never a fail. The one team line is the
          // SETUP REFUSED recorded on REQ-TESTID/dom above, which already says
          // what was sent versus what came back.
          if (String(error).includes(SETUP_REFUSED)) {
            budget.abort();
            for (const id of pageIds) notGraded.add(id);
          }
        }
      }
      resolve("REQ-TESTID/dom");
    }
  } catch (error) {
    // The browser or the run itself would not start: the grader's fault, so an alarm to
    // the operator and never a line to the model.
    add("REQ-TESTID/pregate — conformance pre-gate completes without errors", "pre-gate completes", `[setup] ${errorLine(error)}`);
  } finally {
    if (browser) {
      try {
        // The abort path must be bounded: a renderer stuck in a synchronous loop
        // (the single-never-settling-step case) cannot answer Browser.close, so
        // an unbounded close would hold runPreGate past the beforeAll hook. Race
        // the close against a short allowance; a truly wedged browser is left to
        // die on its own and cannot block the report.
        let timer: ReturnType<typeof setTimeout> | undefined;
        await Promise.race([
          browser.close(),
          new Promise<never>((_, reject) => {
            timer = setTimeout(
              () => reject(new Error("browser close exceeded the abort allowance")),
              2_000,
            );
          }),
        ]);
        if (timer !== undefined) clearTimeout(timer);
      } catch {
        // best effort
      }
    }
    if (server) {
      try {
        await stopServer(server);
      } catch {
        // best effort
      }
    }
  }

  resolve("REQ-TESTID/pregate");
  return { problems, resolved, notGraded, pageNotGraded };
}
