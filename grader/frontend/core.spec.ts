import { type Locator, type Page, type Route } from "@playwright/test";
import { boardUp, expect, expectPopupShown, hintPositions, nothingMovedByItself, pickUpAPiece, pictureChange, playerClick, playerClickUntilShown, playMoveThroughServer, playTheHint, press, rollAndCheck, seedRolled, settledHintPositions, setupState, test } from "./fixtures.ts";
import { readColumnBox, readDrawnBoard, numbersOnMarkers, readPointBoxes, sampleBoxContrast, sampleBoxStandout, sampleBoxMedianColour, waitForBoardSettled, waitForDiceSettled, diceAppearance, diceBackdropBox, luminance, effectiveDieOpacities, recoverFill, dieBodies, noDiceInWords } from "./board-geometry.ts";
import {
  clickedInWords,
  diceInWords,
  listInWords,
  noPieceInWords,
  pointsInWords,
  quotedAround,
  seenMarker,
  standsInWords,
  timesInWords,
} from "./player-words.ts";
import { EVERY_LEAD, FURTHEST, LEADS, raceAt, type Race } from "../lib/cube-parts.ts";
import { leavesOut } from "../lib/harness.ts";

type Player = "white" | "black";
type Difficulty = "easy" | "medium" | "hard";
type Move = { from: number; to: number; die: number };

interface ApiState {
  remainingDice: number[];
  legalMoves: Move[];
  turnOver: boolean;
  phase: "openingRoll" | "roll" | "move" | "gameover" | "doubleOffered";
  difficulty: Difficulty;
  message: string;
  pip: { white: number; black: number };
  cube: { value: number; owner: Player | null };
  turn: Player;
  winner: Player | null;
  score: { white: number; black: number };
  dice: number[];
  canDouble: boolean;
  points: number[];
  bar: { white: number; black: number };
  off: { white: number; black: number };
  // Whose the last roll was and its dice, from the game's own state — the only
  // attribution a check may use (F97): the message line is display text.
  lastRoll?: { owner: "white" | "black" | "both"; dice: number[] } | null;
}

const BAR = 0;
const OFF = 25;

async function postJson<T>(page: Page, path: string, data: unknown = {}): Promise<T> {
  const response = await page.request.post(path, { data });
  expect(response.ok(), `POST ${path} failed (${response.status()})`).toBeTruthy();
  return (await response.json()) as T;
}

async function readState(page: Page): Promise<ApiState> {
  return postJson<ApiState>(page, "/api/state", {});
}

async function openApp(page: Page): Promise<void> {
  await page.goto("/");
  await boardUp(page, "when I opened the game");
}

// The first Roll of a new game. A Roll button that cannot be clicked at the
// start of a game is F61's finding (its [aspect: roll]); the checks that only
// ride on the opening roll defer to it rather than tell their own line — run
// 1790769627's page kept Roll shut through the opening.
async function clickOpeningRoll(page: Page): Promise<void> {
  const canRoll = await page
    .getByTestId("rollBtn")
    .click({ trial: true, timeout: 5_000 })
    .then(() => true, () => false);
  expect(canRoll, `[aspect: noroll] [needs: F61] ${seenMarker("at the start of a game")} the Roll button could not be clicked at the start of a game`).toBe(true);
  await page.getByTestId("rollBtn").click();
}

function locAttr(from: number): string {
  return from === BAR ? "bar" : String(from);
}

async function clickTopWhiteChecker(page: Page, from: number): Promise<boolean> {
  const checker = page.locator(
    `[data-testid="checker"][data-color="white"][data-loc="${locAttr(from)}"]`,
  );
  const count = await checker.count();
  if (count === 0) return false;
  await playerClick(checker.last());
  return true;
}

async function waitForHints(page: Page, timeout = 1500): Promise<boolean> {
  try {
    await expect
      .poll(async () => page.getByTestId("hint").count(), { timeout })
      .toBeGreaterThan(0);
    return true;
  } catch {
    return false;
  }
}

async function revealHints(page: Page, legalMoves: Move[], preferredFrom?: number): Promise<void> {
  const orderedFroms = [
    preferredFrom,
    ...legalMoves.map((m) => m.from),
  ].filter((value, index, list): value is number => {
    return typeof value === "number" && list.indexOf(value) === index;
  });

  const before = await readState(page);
  for (const from of orderedFroms) {
    const empty = (await page.getByTestId("hint").count()) === 0;
    const clicked = await clickTopWhiteChecker(page, from);
    if (!clicked) continue;

    const shown = await waitForHints(page);
    if (shown) return;
    if (empty) await nothingMovedByItself(page, from, before);
  }

  throw new Error(`[aspect: nohints] [needs: F03 F45] ${seenMarker(`with ${diceInWords(before.remainingDice)} to play, I clicked every piece that could move and nothing showed where it could go`)} tried from ${orderedFroms.join(", ")}`);
}

function normalizeHint(raw: string): string {
  return raw.replace(/\s+/g, "").toLowerCase();
}

// The words a hint's label is made of: "3", "off", or "3" and "10" from
// "3→10". The checks that look for the hint of one die read its words, so a
// "1" is never found inside a "10" and a "3→10" hint is still the 3's. Whether
// a label says more than its die is F04's finding alone.
function hintWords(raw: string): string[] {
  return normalizeHint(raw).split(/[^0-9a-z]+/).filter(Boolean);
}

// Wait until the hint count inside pointHints has been unchanged for a full
// window, then return it. The roll's client-side handling renders dice, then
// runs its roll-time hint logic a moment later; this waits past that, so a
// build that paints hints right after the roll shows a non-zero count here.
async function waitForEarlyHintsStable(page: Page): Promise<number> {
  const deadline = Date.now() + 3000;
  const windowMs = 600;
  let previous = -1;
  let unchangedSince = Date.now();
  let last = 0;
  while (Date.now() < deadline) {
    last = await page.getByTestId("pointHints").getByTestId("hint").count();
    if (last === previous) {
      if (Date.now() - unchangedSince >= windowMs) return last;
    } else {
      previous = last;
      unchangedSince = Date.now();
    }
    await page.waitForTimeout(100);
  }
  return last;
}

// True when the hints on screen have genuinely relocated to a DIFFERENT set of
// points: every current hint sits more than a point-width away from every
// first hint. A switch from one piece to another moves each hint to a
// different destination point (tens of pixels), while a re-render that keeps
// the same piece shifts everything by a few pixels — which must not count as a
// change. A hint that is still in its old spot (the first piece's hints never
// cleared) fails this, as does no hint at all.
function hintsMovedAway(
  first: { x: number; y: number }[],
  now: { x: number; y: number }[],
): boolean {
  if (now.length === 0) return false;
  const MIN_DIST = 40; // a full point is ~68px across; 40px is a clear relocation
  return now.every((n) =>
    first.every((f) => Math.hypot(n.x - f.x, n.y - f.y) > MIN_DIST),
  );
}

// The cube's number as a player reads it, wherever it sits in the element: "2",
// "×2" and "x2" all read 2 (the brief asks only that the cube value is on screen
// and matches the API — "just the number" is the pip counters' contract alone).
// A 12 or a 32 is not a 2.
function showsNumber(n: number): RegExp {
  return new RegExp(`(^|[^0-9])${n}([^0-9]|$)`);
}

function emptyPoints(): number[] {
  return new Array(26).fill(0);
}

// The pip counts of the position a state holds, counted by the grader: white
// travels 24 → 1, black 1 → 24, and a checker on the bar is 25 from home.
function pipsOf(state: ApiState): { white: number; black: number } {
  let white = 25 * state.bar.white;
  let black = 25 * state.bar.black;
  for (let p = 1; p <= 24; p++) {
    const n = state.points[p];
    if (n > 0) white += n * p;
    else if (n < 0) black += -n * (25 - p);
  }
  return { white, black };
}

// Layer 1 is the board and the buttons, with no pieces yet (the operator, 2026-11-09:
// the layered run 1794248721 drew its pieces while it was still on layer 1).
// Its own check, in the last first-look stage, so it is told only once the
// board and buttons are right (the operator, 2026-11-11: big picture first — no talk
// of pieces while the board and the buttons are wrong). Only a layer-1 pass
// asks; every later pass needs the pieces.
test("[F91] REQ-RENDER — no pieces before the pieces layer", async ({ page }) => {
  await page.goto("/");
  await boardUp(page, "when I opened the game");
  if (process.env.BENCH_LAYER === "1") {
    await page.waitForTimeout(1_500);
    const drawn = await page.locator('[data-testid="checker"]').evaluateAll(
      (els) => els.filter((el) => (el as HTMLElement).checkVisibility()).length,
    );
    // Judges the brief's "Draw NO pieces in this phase", handed back with the line ([brief], respec/F91.md).
    expect(drawn, `[brief] at layer 1 ${drawn} pieces are drawn on the board`).toBe(0);
  }
});

test("[F03] REQ-HINT — clicking a piece shows its moves", async ({ page }) => {
  await openApp(page);

  await postJson<ApiState>(page, "/api/new", {});
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [6, 5] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  await rollAndCheck(page, [6, 5], () => clickOpeningRoll(page));
  await expect
    .poll(async () => page.getByTestId("die").count(), `[aspect: nodice] [needs: REQ-RENDER/die F61] ${seenMarker("none came up")}`)
    .toBeGreaterThanOrEqual(2);

  const state = await readState(page);
  // A roll that leaves no move is the movable-checker gate's complaint when it
  // fails too (a needs marker, harness/adapters/challenge/stages.py).
  expect(state.legalMoves.length, `[aspect: nolegal] [needs: REQ-HINT/hint] ${seenMarker("the opening roll was mine")}`).toBeGreaterThan(0);
  // What the click itself did, judged on what the hints look like before and
  // after it. A board that already shows hints before any pick (F84's
  // complaint) passed here on its stray hints alone, and every gate waiting on
  // this one was told as if picking a piece up worked: run 1792491065 round 3
  // and run 1792503711 round 4 — the layer holding the pieces took no mouse
  // events, so no click ever picked a piece up, the model was told "when I
  // click a piece / pick up a piece …", believed picking up worked, and gated
  // hints on a selection that could never happen (WO-LI-HINT-DELETION-WHY).
  const hints = page.getByTestId("hint");
  const where = async () =>
    JSON.stringify(
      (
        await hints.evaluateAll((els) =>
          els
            .filter((el) => (el as HTMLElement).checkVisibility())
            .map((el) => {
              const r = el.getBoundingClientRect();
              return `${Math.round(r.x + r.width / 2)},${Math.round(r.y + r.height / 2)}`;
            }),
        )
      ).sort(),
    );
  await waitForEarlyHintsStable(page);
  const before = await where();
  const beforeCount = (await hints.count()) > 0;
  // The piece about to be clicked, as it looks before: a click that leaves the
  // hints where they were may still visibly pick the piece up (run 1795215909
  // a3: a yellow ring round it), and that is not "nothing was picked up".
  const firstFrom = state.legalMoves[0]?.from;
  const firstPiece = page.locator(`[data-testid="checker"][data-color="white"][data-loc="${locAttr(firstFrom ?? -1)}"]`).last();
  const pieceBox = firstFrom === undefined ? null : await firstPiece.boundingBox().catch(() => null);
  const pieceClip = pieceBox
    ? { x: Math.max(0, pieceBox.x - pieceBox.width / 4), y: Math.max(0, pieceBox.y - pieceBox.height / 4), width: pieceBox.width * 1.5, height: pieceBox.height * 1.5 }
    : null;
  const pieceBefore = pieceClip ? await page.screenshot({ clip: pieceClip }).catch(() => null) : null;
  try {
    await revealHints(page, state.legalMoves, state.legalMoves[0]?.from);
  } catch (err) {
    // A click that never landed is CLICK MISSED's, told as it is: swallowed here,
    // the hint poll below told "clicking a piece shows no moves" of a piece the
    // click never reached (2026-11-26 class matrix c21steps, c21-click-covered).
    // So is a click that played a move instead of picking a piece up.
    if (/CLICK MISSED|played a move$|with a move left to make$/m.test(String((err as Error)?.message ?? err))) throw err;
    // Anything else is judged below, with its marker.
  }
  // No hints for any piece is the setup check's complaint too (REQ-HINT/hint,
  // "selecting a movable checker shows move hints"): when both fail it is one
  // fault, told once, by the setup check (run 1792491065 round 4 told the model
  // the same thing twice). This gate tells it when only the played-game path
  // shows nothing.
  await expect
    .poll(async () => hints.count(), `[aspect: nohints] [needs: REQ-HINT/hint] ${seenMarker("I clicked every piece that had a move")} clicking a movable piece showed no hints`)
    .toBeGreaterThan(0);
  // Hints were up before the click: the click must have changed them to the
  // picked piece's own — otherwise nothing was picked up.
  // The hints up before the click could be the very piece's own: then a second,
  // different piece is clicked, whose moves cannot be the same set.
  if (beforeCount) {
    const changedWithin = async (ms: number) => {
      for (const end = Date.now() + ms; Date.now() < end; ) {
        if ((await where()) !== before) return true;
        await page.waitForTimeout(150);
      }
      return false;
    };
    let changed = await changedWithin(1_500);
    // Judged on the first piece before a second is tried (a second click may move
    // the highlight away). The mouse leaves first, so a hover look is not a pick-up.
    let litUp = false;
    if (!changed && pieceClip && pieceBefore) {
      await page.mouse.move(0, 0);
      await page.waitForTimeout(300);
      const pieceAfter = await page.screenshot({ clip: pieceClip }).catch(() => null);
      litUp = pieceAfter !== null && (await pictureChange(page, pieceBefore, pieceAfter)) > 0.02;
    }
    if (!changed) {
      const froms = [...new Set(state.legalMoves.map((m) => m.from))];
      const other = froms.find((f) => f !== (state.legalMoves[0]?.from ?? -1));
      if (other !== undefined && (await clickTopWhiteChecker(page, other))) changed = await changedWithin(1_500);
    }
    if (!changed) {
      expect(!litUp, "[aspect: stale] clicking a piece lit it up, but left the hints exactly as they were before the click").toBe(true);
    }
    expect(changed, "[aspect: nochange] clicking a piece left the hints exactly as they were before the click").toBe(true);
  }
});

test("[F84] REQ-HINT — a roll alone draws no hints", async ({ page }) => {
  // The operator, playing run 1792044236's round-2 build, saw green hint dots on 7
  // points the moment the roll landed — before he'd selected anything — and
  // clicking a checker changed nothing. The hints live in the pointHints layer
  // (the build prompt tags the move-hint container pointHints); before any
  // click there must be no hint in it. Its own gate (was F04's [aspect: early]):
  // a board hinting everything at once leaves a player unable to tell which
  // hints belong to the piece they pick, so F75 waits on it (the operator, run
  // 1792253230 round 3: "hints appear for everything").
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [5, 3] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await rollAndCheck(page, [5, 3], () => clickOpeningRoll(page));
  await expect
    .poll(async () => page.getByTestId("die").count(), `[aspect: nodice] [needs: REQ-RENDER/die F61] ${seenMarker("none came up")}`)
    .toBeGreaterThanOrEqual(2);
  // The roll's effects land on the client after the roll response: the page
  // animates the dice, re-renders, and only then runs any roll-time hint logic
  // (~500ms later). Wait until the hint count is STABLE — no change across a
  // window — so a build that paints hints shortly after the roll is caught
  // here, not passed on a board still mid-roll.
  const earlyHints = await waitForEarlyHintsStable(page);
  expect(earlyHints, "[aspect: early] [needs: REQ-RENDER/die] move hints are shown before any piece is selected").toBe(0);
});

test("[F04] REQ-HINT — legal-move affordance + die attribution", async ({ page }) => {
  await openApp(page);

  await postJson<ApiState>(page, "/api/new", {});
  // The opening roll is [playerDie, computerDie], unsorted: the player's 5 must
  // come FIRST to win the opening and play both numbers (a forced [3,5] hands
  // the turn — and the 3 and 5 — to the computer).
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [5, 3] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  await rollAndCheck(page, [5, 3], () => clickOpeningRoll(page));
  await expect
    .poll(async () => page.getByTestId("die").count(), `[aspect: nodice] [needs: REQ-RENDER/die F61] ${seenMarker("none came up")}`)
    .toBeGreaterThanOrEqual(2);

  // The roll's effects land on the client after the roll response; wait until
  // the board has settled before picking a piece up. Hints shown before any
  // pick are F84's.
  await waitForEarlyHintsStable(page);

  const state = await readState(page);
  // A roll that leaves no move, or a checker that shows no hints, is the
  // complaint of the gates that test those steps when they fail too
  // (a needs marker, harness/adapters/challenge/stages.py).
  expect(state.legalMoves.length, `[aspect: nolegal] [needs: REQ-HINT/hint] ${seenMarker("the opening roll was mine")}`).toBeGreaterThan(0);
  // The back piece on 13 first: at the opening a 3 and a 5 both move it, to
  // 10 and to 8, open on every board. Any other piece when it shows nothing.
  // Clicked again when a click lands while the dice still roll, as a player
  // does (fixtures.ts playerClickUntilShown): one click left 13 unjudged on
  // every build that takes clicks only once the dice land (FIX-27b: M88).
  const back = page.locator('[data-testid="checker"][data-color="white"][data-loc="13"]');
  const backCount = await back.count();
  if (backCount > 0) await playerClickUntilShown(back.last(), page.getByTestId("hint"));
  const on13 = (await page.getByTestId("hint").count()) > 0;
  if (!on13) {
    try {
      await revealHints(page, state.legalMoves, state.legalMoves[0]?.from);
    } catch (err) {
      if (/played a move$|with a move left to make$/m.test(String((err as Error)?.message ?? err))) throw err;
      // No hints must fail on the marked assertion below, not the helper's throw.
    }
  }

  const hints = page.getByTestId("hint");
  await expect
    .poll(async () => hints.count(), `[aspect: nohints] [needs: REQ-HINT/hint F03] ${seenMarker("I clicked every piece that had a move")}`)
    .toBeGreaterThan(0);

  const hintTexts = (await hints.allInnerTexts()).map(normalizeHint).filter(Boolean);
  // The hints are there but carry no number: a player sees dots and cannot tell
  // which die each one uses (run 1792224699, round 3: two bare green dots).
  expect(hintTexts.length, `[aspect: label] [needs: F03] ${seenMarker("there's nothing written on them")} the hints show no die number`).toBeGreaterThan(0);

  // Only the piece picked up shows its moves (the build prompt: picking up a
  // piece "shows its hints"). The back piece's two numbers are two hints; a
  // board that shows the moves of every piece at once (run 1791304274's, which
  // showed them before anything was picked up) leaves the player unable to tell
  // which piece a hint belongs to. Judged on the piece on 13, as above.
  if (on13) {
    expect(
      hintTexts.length <= 2,
      `[aspect: others] [needs: F03] ${seenMarker(`my piece on 13 has two moves, and ${hintTexts.length} hints came up`)} after picking up the back piece on 13 there are ${hintTexts.length} hints on the board`,
    ).toBe(true);
    // A hint for each die the piece can use (the build prompt, chunk-04: "A
    // hint appears for each playable die when a movable checker is selected").
    // Run 1790414346's game offered its first die only: the piece on 13 showed
    // a 3, and its 5 came up only once the 3 was played. Judged on the piece on
    // 13 only, whose two moves are open on every board.
    const dice = new Set(hintTexts.flatMap((text) => hintWords(text)));
    expect(
      dice.has("3") && dice.has("5"),
      `[aspect: perdie] [needs: F03] ${seenMarker(`I rolled a 3 and a 5, and my piece on 13 showed no hint for the ${listInWords(["3", "5"].filter((d) => !dice.has(d)))}`)} after rolling 3-5 the back piece on 13 shows hints for: ${[...dice].join(", ")}`,
    ).toBe(true);

    // (switch) selecting a DIFFERENT piece must update the hints to that piece
    // immediately. The operator: "i want to see the hints appear as soon as i select
    // any piece and update IMMEDIATELY when i select another piece." A second
    // movable source is taken from the server's own legal-move list — never a
    // destination of the first (so the click is a pick-up, not a move), and
    // never the computer's choice. The hints move to a different set of
    // destination points, so the change is judged from where the hints sit on
    // screen, not from die labels (every piece uses the same 3 and 5).
    const firstPositions = await hintPositions(page);
    const firstSource = on13 ? 13 : state.legalMoves[0]?.from;
    const firstDests = new Set(
      state.legalMoves.filter((m) => m.from === firstSource).map((m) => m.to),
    );
    const secondSource = state.legalMoves
      .map((m) => m.from)
      .find((f) => f !== firstSource && !firstDests.has(f));
    if (secondSource !== undefined) {
      const secondTop = page.locator(
        `[data-testid="checker"][data-color="white"][data-loc="${locAttr(secondSource)}"]`,
      );
      const secondCount = await secondTop.count();
      if (secondCount > 0) {
        await playerClick(secondTop.last());
        await expect
          .poll(
            async () => hintsMovedAway(firstPositions, await hintPositions(page)),
            {
              message:
                "[aspect: switch] [needs: REQ-RENDER/die F03] the hints did not update to the newly selected piece within 1000ms",
              timeout: 1000,
            },
          )
          .toBe(true);
      }
    }
  }

  // Each hint's text is the die it uses (the build prompt: "a hint's visible
  // text is the die value it would use, or "off" for bearing off"). A label
  // with no 3 or 5 in it (run 1790641632's "10" and "8", the landing points)
  // tells the player nothing. One that says more than its die is its own
  // complaint: the operator, playing run 1790661859's build, found its "2→11" very
  // confusing. Judged on the back piece's hints, as above.
  for (const text of hintTexts) {
    if (text === "off") continue;
    expect(
      hintWords(text).some((word) => word === "3" || word === "5"),
      `[aspect: label] [needs: F03] ${seenMarker(`one reads "${text}"`)} hint "${text}" names no die it uses`,
    ).toBe(true);
    expect(text === "3" || text === "5", `[aspect: extra] [needs: F03] ${seenMarker(`one reads "${text}"`)} hint "${text}" says more than its die`).toBe(true);
  }
});

test("[F45] REQ-HINT — clicking where a piece can go plays the move", async ({ page }) => {
  // The build prompt: "Clicking one of your checkers shows you where it can
  // go, and clicking one of those destinations plays that move." The other
  // move checks click the hint itself. The operator, playing run 1790661859's build,
  // clicked the point the piece could go to: the game put the piece back down,
  // and only a small circle drawn half off the bottom of the screen played the
  // move. A player clicks where the piece will sit — on the destination point,
  // as far in from the board's edge as the first piece of each stack in that
  // row (a point's checkers stack from the edge). A game that draws its hint
  // there, as the reference does, or that plays the move from a click on the
  // point, passes.
  //
  // One spot proves too little: a build that only makes the hint token itself
  // playable passes it while a click elsewhere on the destination's column
  // does nothing. So the click lands on three distinct spots up point 11's
  // column — near its middle-ward end, its centre, and its edge-ward end —
  // all away from the hint token, which sits at the very edge (~0.9+ of the
  // way down). A successful click CONSUMES the move (the piece arrives, the
  // selection clears, the dice advance), so each spot gets its own fresh
  // setup.
  for (const f of [0.25, 0.5, 0.75]) {
    await openApp(page);

    await postJson<ApiState>(page, "/api/new", {});
    await postJson<ApiState>(page, "/api/debug/roll", { dice: [2, 1] });
    await page.reload();
    await boardUp(page, "after I reloaded the page");

    await rollAndCheck(page, [2, 1], () => clickOpeningRoll(page));
    await expect
      .poll(async () => page.getByTestId("die").count(), `[aspect: nodice] [needs: REQ-RENDER/die F61] ${seenMarker("none came up")}`)
      .toBeGreaterThanOrEqual(2);

    // With 2-1 at the opening the back piece on 13 has one move, to the empty 11
    // (black holds 12). A game that doesn't offer it is the dice checks' finding.
    const before = await readState(page);
    expect(before.legalMoves.some((m) => m.from === 13 && m.to === 11), `[aspect: missingmove] [needs: G03 G31] ${leavesOut(before, "13 to 11 with the 2")}`).toBe(true);

    const hints = page.getByTestId("hint");
    const back = page.locator('[data-testid="checker"][data-color="white"][data-loc="13"]');
    const backCount = await back.count();
    if (backCount > 0) await playerClickUntilShown(back.last(), hints);
    await expect.poll(async () => hints.count(), `[aspect: nohints] [needs: REQ-HINT/hint F03 F60] ${seenMarker("my piece on point 13, with a 2 to play")}`).toBeGreaterThan(0);

    // Point 11 sits in the bottom row: its column runs from the board's middle
    // (box.y, the triangle's tip) down to the board's edge (box.y + box.height,
    // where the stack and the hint token sit).
    const box = await readColumnBox(page, 11);
    expect(box, `[aspect: nopoint] [needs: REQ-TESTID/point REQ-TESTID/checker F03] ${seenMarker("point 11")}`).not.toBeNull();
    await page.mouse.click(box!.centerX, box!.y + box!.height * f);

    // A game whose hints play no move either is told that first (F92).
    const arrives = (timeout: number) =>
      expect.poll(async () => (await readState(page)).points[11], { timeout }).toBeGreaterThan(0).then(() => true, () => false);
    if (!(await arrives(3_000))) {
      // Which click does work is the whole of it: run 1798120159 played the move from the hint and from nowhere
      // else on the point, and "it didn't move there" sends a model to try the hint and find nothing wrong.
      const hint = await hints.first().boundingBox().catch(() => null);
      if (hint) await page.mouse.click(hint.x + hint.width / 2, hint.y + hint.height / 2);
      const byHint = hint !== null && (await arrives(2_000));
      expect(false, `[aspect: arrived] [needs: F03] ${byHint ? seenMarker("clicking the hint moves it, but clicking the point itself does nothing") : clickedInWords(13, 11)} a click on point 11's column did not play the piece there${byHint ? "; a click on its hint did" : ""}`).toBe(true);
    }
  }

  // The same where pieces of the player's own already stand: "the point itself …, a stack of
  // pieces on it, or its hint". The three clicks above go to an empty point, and run 1798223686's
  // page passed them while a click on any point of ours only picked up the piece there (its
  // answer to a line of ours that said a click on a piece picks it up). At the 5-3 opening the
  // back piece on 13 goes to 8 with the 5, where three of ours stand.
  for (const where of ["the bare part of point 8", "one of my pieces standing on point 8"]) {
    await openApp(page);
    await postJson<ApiState>(page, "/api/new", {});
    await postJson<ApiState>(page, "/api/debug/roll", { dice: [5, 3] });
    await page.reload();
    await boardUp(page, "after I reloaded the page");
    await rollAndCheck(page, [5, 3], () => clickOpeningRoll(page));
    const before = await readState(page);
    expect(before.legalMoves.some((m) => m.from === 13 && m.to === 8), `[aspect: missingmove] [needs: G03 G31] ${leavesOut(before, "13 to 8 with the 5")}`).toBe(true);
    const hints = page.getByTestId("hint");
    const back = page.locator('[data-testid="checker"][data-color="white"][data-loc="13"]');
    if ((await back.count()) > 0) await playerClickUntilShown(back.last(), hints);
    await expect.poll(async () => hints.count(), `[aspect: nohints] [needs: REQ-HINT/hint F03 F60] ${seenMarker("my piece on point 13, with a 5 and a 3 to play")}`).toBeGreaterThan(0);
    const box = await readColumnBox(page, 8);
    expect(box, `[aspect: nopoint] [needs: REQ-TESTID/point REQ-TESTID/checker F03] ${seenMarker("point 8")}`).not.toBeNull();
    // Away from every hint: a click on one is F92's. The bare part is above the stack, which
    // grows up from the board's bottom edge.
    const spot = await page.evaluate(
      ({ box, bare }) => {
        const boxes = (sel: string) => [...document.querySelectorAll(sel)].map((el) => el.getBoundingClientRect()).filter((r) => r.width > 0);
        const pieces = boxes('[data-testid="checker"][data-loc="8"]'), dots = boxes('[data-testid="hint"]');
        const clear = (x: number, y: number) => !dots.some((r) => x >= r.x - 2 && x <= r.right + 2 && y >= r.y - 2 && y <= r.bottom + 2);
        if (bare) {
          const top = Math.min(...pieces.map((r) => r.y), ...dots.filter((r) => Math.abs(r.x + r.width / 2 - box.centerX) < box.width / 2).map((r) => r.y));
          return { x: box.centerX, y: (box.y + top) / 2 };
        }
        const free = pieces.map((r) => ({ x: r.x + r.width / 2, y: r.y + r.height / 2 })).filter((c) => clear(c.x, c.y));
        return free.sort((a, b) => a.y - b.y)[0] ?? null;
      },
      { box: box!, bare: where.startsWith("the bare") },
    );
    if (spot === null) continue; // every piece there lies under a hint
    await page.mouse.click(spot.x, spot.y);
    const went = await expect
      .poll(async () => (await readState(page)).points[8], { timeout: 3_000 })
      .toBeGreaterThan(before.points[8])
      .then(() => true, () => false);
    expect(went, `[aspect: occupied] [needs: F03] ${seenMarker(`I clicked ${where}, and my piece stayed on 13`)} a click on ${where} did not play the piece from 13 there`).toBe(true);
  }
});

test("[F60] REQ-HINT — picking a piece up from its column", async ({ page }) => {
  // The build prompt: "Clicking one of your checkers shows you where it can
  // go." A player aims at the piece, but a piece is a small disc standing in a
  // tall column, and a click that lands on the column away from the disc is
  // still a click on that piece's point: it must pick the piece up, not
  // silently do nothing. With nothing selected, click point 13's column near
  // its middle-ward end — its checkers stack from the top edge down, so the
  // spot is away from every one of them — and require the hints.
  await openApp(page);

  await postJson<ApiState>(page, "/api/new", {});
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [2, 1] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  await rollAndCheck(page, [2, 1], () => clickOpeningRoll(page));
  await expect
    .poll(async () => page.getByTestId("die").count(), `[aspect: nodice] [needs: REQ-RENDER/die F61] ${seenMarker("none came up")}`)
    .toBeGreaterThanOrEqual(2);

  // At the 2-1 opening the back piece on 13 is a movable source.
  const state = await readState(page);
  expect(state.legalMoves.some((m) => m.from === 13), `[aspect: missingmove] [needs: G03 G31] ${leavesOut(state, "every move of the checkers on 13")}`).toBe(true);

  // Point 13 is a top-row point: its checkers stack from the top edge (box.y)
  // downward. The opening 5-checker stack fills most of the column, so a fixed
  // fraction lands on a checker. Click just below the deepest checker's bottom
  // edge instead — a bare stretch of the point's own column (the triangle tip
  // end, toward the board's middle) — so only the column can pick the piece up.
  const box = await readColumnBox(page, 13);
  expect(box, `[aspect: nopoint] [needs: REQ-TESTID/point REQ-TESTID/checker] ${seenMarker("point 13")}`).not.toBeNull();
  const spot = await page.evaluate(() => {
    const point = document.querySelector('[data-testid="point"][data-point="13"]');
    if (!point) return null;
    const pb = point.getBoundingClientRect();
    let deepest = pb.y;
    for (const el of document.querySelectorAll('[data-testid="checker"][data-loc="13"]')) {
      const r = el.getBoundingClientRect();
      deepest = Math.max(deepest, r.y + r.height);
    }
    // A few pixels below the deepest checker's bottom, clamped inside the column.
    return { x: pb.x + pb.width / 2, y: Math.min(deepest + 6, pb.y + pb.height - 4) };
  });
  expect(spot, `[aspect: nopoint] [needs: REQ-TESTID/point] ${seenMarker("point 13, past the pieces on it")}`).not.toBeNull();
  const x = spot!.x;
  const y = spot!.y;

  // Click the spot the way a player does when the game is not ready yet:
  // click, look for the hints, click again if none came up — the dice are
  // still rolling for a moment after they are on screen, and a game that
  // ignores a click in that moment is right (playerClickUntilShown's rule,
  // at a bare column spot).
  const hints = page.getByTestId("hint");
  for (let i = 0; i < 8; i++) {
    await page.mouse.click(x, y);
    try {
      await expect(hints.first()).toBeAttached({ timeout: 1500 });
      break;
    } catch {
      // not ready yet — a player would click again
    }
  }

  await expect
    .poll(
      async () => hints.count(),
      `[needs: REQ-HINT/hint F03] ${seenMarker(`I clicked point 13, which holds ${state.points[13]} of my pieces, at the end nearer the middle, and no hints came up`)}`,
    )
    .toBeGreaterThan(0);
});

// Black's pieces as the state places them: points, bar and off. Changes only
// when a black piece moves.
function blackOf(state: ApiState): string {
  return JSON.stringify([state.points.map((v) => Math.min(v, 0)), state.bar.black, state.off.black]);
}

// The opening arrangement, set through the debug seam when a check needs a
// later turn from the standard position.
function startingPoints(): number[] {
  const points = emptyPoints();
  points[24] = 2;
  points[13] = 5;
  points[8] = 3;
  points[6] = 5;
  points[1] = -2;
  points[12] = -5;
  points[17] = -3;
  points[19] = -5;
  return points;
}

test("[F89] REQ-ROLL — pressing Roll rolls the dice", async ({ page }) => {
  // WO-LI-HIDDEN-FREEZE-SWEEP: a Roll that does nothing was told as whatever the
  // gate checked next, in seven places, because the roll helper took "no roll
  // made" for fine. Roll is pressed in nearly every game the grader plays, so a
  // dead Roll is its own stage-1 gate; the helper's own finding waits on this
  // one (fixtures.ts rollAndCheck, the ROLL DEAD marker). Pressed twice, as a
  // player meets it: at the start of a game, and on the player's turn later on.
  test.setTimeout(60_000);
  await openApp(page);
  // `setUp` names a position the check set through /api/debug/state rather than one reached by play. A page
  // that will not roll from it is the team's to tell, with what they set and what they saw: run 1795034166
  // round 10's build never makes phase "roll" (it starts the player's turn as phase "move" with no dice left),
  // so its Roll stayed off on the set-up turn while it rolled on every later turn of a real game — and the
  // player was told "I pressed Roll and nothing happened", which no one playing it could meet. The press at
  // the start of a new game is reached by play: still the player's.
  const pressRoll = async (when: string, setUp = "") => {
    const answered = page
      .waitForResponse((r) => r.request().method() === "POST" && new URL(r.url()).pathname === "/api/roll", { timeout: 8_000 })
      .catch(() => null);
    let pressed = true;
    try {
      await page.getByTestId("rollBtn").click({ timeout: 5_000 });
    } catch {
      pressed = false;
    }
    const response = await answered;
    expect(
      response !== null,
      // Roll that could not be pressed because it is hidden or covered is F38's
      // "I can't find the Roll button", never "I pressed Roll and nothing
      // happened" (run 1793119227 round 4: the board covered the panel and
      // both were told).
      setUp
        ? `[aspect: seeded] ${pressed ? "" : "[needs: REQ-TESTID/testid.rollBtn P501 P601] "}${setUp}, ${pressed ? "pressing Roll sent no roll" : "the Roll button could not be pressed"}`
        : pressed
          ? `${when}, pressing Roll made no roll`
          : `[aspect: rollbutton] [needs: REQ-TESTID/testid.rollBtn P501 P601] ${when}, Roll could not be pressed`,
    ).toBe(true);
  };
  await postJson<ApiState>(page, "/api/new", {});
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await pressRoll("at the start of a game");

  await setupState(page, {
    points: startingPoints(),
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await pressRoll(
    "on my turn later in the game",
    'with the game set through /api/debug/state to white\'s turn in phase "roll" and the page reloaded',
  );
});

test("[F85] REQ-OPENING — a tied opening never freezes the game", async ({ page }) => {
  // The operator, run 1792269501 round 3: the opening tied 2-2, the page said "Tie —
  // roll again", he pressed Roll "like it tells me. nothing happens … game is
  // left in a frozen state" — and "no other problems would appear because the
  // player cannot get through the opening sequence". Every pause now opens on a
  // tie (hold_ui.py), so a game that freezes there blocks everything a player
  // could meet. Stage 1, so it is told before anything past the opening. Not
  // stuck: a press of Roll, as the tie message invites, gets past it. A page
  // that rolls again by itself is not stuck either — that it should wait for
  // the press is F61's [aspect: self].
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [2, 2] });
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [5, 3] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  // The tie landed when the page's own roll was answered 2-2. Not a later read
  // of the state's dice: run 1793564995 round 2's server answered 2-2, then
  // cleared the dice while it waited on the tie, and a poll for [2,2] there
  // told "pressing Roll did nothing" about a tie that a press got past.
  await rollAndCheck(page, [2, 2], () => clickOpeningRoll(page));
  // A page that rolls again by itself does so within a few seconds.
  const pastBy = async (ms: number): Promise<boolean> => {
    for (const end = Date.now() + ms; Date.now() < end; ) {
      if ((await readState(page)).phase !== "openingRoll") return true;
      await page.waitForTimeout(250);
    }
    return false;
  };
  if (await pastBy(4_000)) return;
  // It did not: press Roll, as the tie message says.
  const roll = page.getByTestId("rollBtn");
  if (await roll.isEnabled().catch(() => false)) await roll.click();
  expect(await pastBy(4_000), "after a tie, neither the game nor a press of Roll got past the opening roll").toBe(true);
});

test("[F88] REQ-OPENING — the computer plays when it wins the opening", async ({ page }) => {
  // The operator, run 1792517825's final build: "we roll, i get 4 ai gets 6, ai goes
  // first. ok. ai never moves. broken … unplayable." A game that freezes the
  // moment the computer wins the opening — about half of all games — blocks
  // everything after it: its own gate, in the first-roll stage.
  //
  // The opening as the grader scripts it (the operator, 2026-11-12): three ties, then
  // the computer wins the fourth roll, 3 against 5, and plays exactly those two
  // numbers, paced as every computer turn is — its dice readable, then one
  // move, a pause, the next — and the turn comes back to the player. Run
  // 1794480585's gameplay build played its opening numbers twice.
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  const rolls: [number, number][] = [
    [2, 2],
    [5, 5],
    [1, 1],
    [3, 5],
  ];
  for (const dice of rolls) await postJson<ApiState>(page, "/api/debug/roll", { dice });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  const before = await readState(page);

  // Three ties: both dice show the same number, nobody moves, and Roll is
  // there to press again. Whether the page waits for that press is F61's.
  for (const [n, dice] of rolls.slice(0, 3).entries()) {
    if (n === 0) {
      await rollAndCheck(page, dice, () => clickOpeningRoll(page));
    } else {
      const canRoll = await page
        .getByTestId("rollBtn")
        .click({ trial: true, timeout: 5_000 })
        .then(() => true, () => false);
      expect(canRoll, `[aspect: tie] [needs: F85] after ${n} tied opening rolls Roll could not be pressed again`).toBe(true);
      await rollAndCheck(page, dice, () => page.getByTestId("rollBtn").click());
    }
    // A player reads the tie before pressing Roll again: a page still drawing
    // the last roll may ignore a press (the reference is busy ~0.5 s after one).
    await waitForBoardSettled(page);
    await page.waitForTimeout(1_000);
    const tied = await readState(page);
    expect(
      tied.phase === "openingRoll" &&
        pipsOf(tied).black === pipsOf(before).black &&
        pipsOf(tied).white === pipsOf(before).white,
      `[aspect: tiemoved] [needs: F85] ${seenMarker(`we both threw a ${dice[0]}`)} after a ${dice[0]}-${dice[1]} tie the game left the opening roll: phase ${tied.phase}`,
    ).toBe(true);
  }

  // The fourth roll, watched frame by frame from the press.
  await waitForBoardSettled(page);
  await recordFrames(page, "black");
  await page.waitForTimeout(200);
  const { at: clickAt, dice: atClick } = await diceNow(page);
  await rollAndCheck(page, rolls[3], () => page.getByTestId("rollBtn").click());

  // A computer that offers a double during that turn has not "sat there": the
  // player answers it, as a player would, and the turn goes on. Whether it may
  // double at all is the cube stage's finding.
  let answered = false;
  const cameBack = await expect
    .poll(
      async () => {
        const state = await readState(page);
        if (state.phase === "doubleOffered" && !answered) {
          const take = answerButton(page, TAKE);
          if (await take.isVisible().catch(() => false)) {
            answered = true;
            await take.click().catch(() => undefined);
          }
        }
        return state.turn === "white" && state.phase !== "openingRoll";
      },
      { timeout: 20_000 },
    )
    .toBe(true)
    .then(
      () => true,
      () => false,
    );
  // A turn that never came back is told as the player saw it: a computer that
  // moved and then stuck is not one that "never made its move". Run 1795181750
  // (a11): the computer re-rolled, moved, and hung on "AI is thinking…" with a
  // die left — a player watched its pieces move.
  if (!cameBack) {
    expect(
      blackOf(await readState(page)) === blackOf(before),
      "[aspect: stuck] [needs: F89] after three ties and a 3-5 opening the computer moved, then its turn never ended — the turn never came back",
    ).toBe(true);
    throw new Error("[aspect: nomove] [needs: F89] after three ties and a 3-5 opening the computer's first turn never ended — the turn never came back");
  }
  // Back, but played or not: run 1794902330's server answered the 3-5 with
  // "black rolled 3, 5 — No moves available" and handed the turn straight back,
  // Roll live, and the player was told the game "just sat there and I couldn't
  // do anything".
  expect(
    blackOf(await readState(page)) !== blackOf(before),
    "[aspect: passed] [needs: F89] after a 3-5 opening the computer handed the turn back without moving",
  ).toBe(true);

  // Exactly the two numbers thrown — no more, no less. Played twice over (16)
  // has its own line, naming it (the operator, 2026-11-12: run 1794488314's build
  // read "no more, no less" as dice order and never found its move loop
  // applying every move twice).
  const moved = pipsOf(before).black - pipsOf(await readState(page)).black;
  expect(moved, `[aspect: twice] ${seenMarker(`it threw a 3 and a 5 and moved ${moved} in all`)} after a 3-5 opening the computer's first turn moved ${moved} pips — the 3 and the 5 played twice`).not.toBe(16);
  expect(moved, `[aspect: numbers] ${seenMarker(`it threw a 3 and a 5 and moved ${moved} in all`)} after a 3-5 opening the computer's first turn moved ${moved} pips, not 8`).toBe(8);

  // As the player watches it: the dice readable about a second, then one move,
  // a pause, the next (F62's and F77's rules, here on the opening turn).
  let seen = await piecesSettled(page, clickAt);
  for (const deadline = Date.now() + 15_000; seen !== "settled" && Date.now() < deadline; ) {
    await page.waitForTimeout(250);
    seen = await piecesSettled(page, clickAt);
  }
  const frames = await stopFrames(page);
  expect(seen, "[aspect: drawn] the computer's opening move never showed on the board").not.toBe("still");
  const { starts, first } = moveStarts(frames, clickAt);
  const { readable } = readableDice(frames, clickAt, first, atClick);
  expect(readable, `[aspect: pace] the computer's opening dice were up ${readable.toFixed(0)} ms before its first move`).toBeGreaterThanOrEqual(800);
  const gaps = starts.slice(1).map((t, i) => t - starts[i]);
  expect(
    starts.length >= 2 && gaps.every((gap) => gap >= 350),
    `[aspect: between] the computer's two opening moves started ${starts.length < 2 ? "together" : gaps.map((g) => `${g.toFixed(0)} ms`).join(", ") + " apart"}`,
  ).toBe(true);
});

test("[F61] REQ-OPENING — the opening roll shows both dice and the winner plays them", async ({ page }) => {
  // The opening roll as a player meets it: ONE die per side, both on screen;
  // equal dice tie and the page says to roll again; when the computer's die is
  // higher, it makes the first move with both numbers and the turn comes back.
  // The player's own first move with both numbers is F03's and F04's (both
  // open with a roll the player wins); whose die is whose, and the order of
  // the pair in the state, are the team's contract (F63).
  test.setTimeout(120_000);
  await openApp(page);

  // The dice as they rest once the roll has landed: their drawing unchanged
  // for 700 ms — a rolling animation changes faces far faster — then counted.
  const restingDice = async (): Promise<number> => {
    let last = "";
    let count = 0;
    let since = Date.now();
    const deadline = Date.now() + 8_000;
    while (Date.now() < deadline) {
      const drawn = await page.locator('[data-testid="die"]').evaluateAll((els) =>
        els.filter((el) => (el as HTMLElement).checkVisibility()).map((el) => el.outerHTML),
      );
      const now = drawn.join("|");
      if (now !== last) {
        last = now;
        count = drawn.length;
        since = Date.now();
      } else if (Date.now() - since >= 700) {
        break;
      }
      await page.waitForTimeout(100);
    }
    return count;
  };

  // The dice a player can see: where each one is, whose it is, and how solidly
  // it is drawn. The owner tag is the team's (F63) and only NAMES a die in
  // words — the opening pair's colour below is read by colour, never by tag.
  const diceOnScreen = async () =>
    page.locator('[data-testid="die"]').evaluateAll((els) =>
      els
        .filter((el) => (el as HTMLElement).checkVisibility())
        .map((el) => {
          const r = el.getBoundingClientRect();
          return {
            x: r.x,
            y: r.y,
            width: r.width,
            height: r.height,
            owner: (el as HTMLElement).dataset.owner ?? "",
            opacity: Number.parseFloat(getComputedStyle(el as HTMLElement).opacity),
            text: (el.textContent ?? "").trim(),
          };
        }),
    );

  // A dimmed die in a player's words, so the line says which one went grey.
  // The pair cannot be told apart only when neither tag says whose it is.
  const dimmedInWords = (dice: { owner: string }[]): string => {
    if (dice.length === 2) return "both dice";
    if (dice.length === 1) {
      if (dice[0].owner === "you") return "my die";
      if (dice[0].owner === "ai") return "the computer's die";
    }
    return "an opening die";
  };

  const openWith = async (dice: [number, number]): Promise<ApiState> => {
    await postJson<ApiState>(page, "/api/new", {});
    await postJson<ApiState>(page, "/api/debug/roll", { dice });
    await page.reload();
    await boardUp(page, "after I reloaded the page");
    return readState(page);
  };

  // ── First, the Roll button can be used at all at the start of a game. The
  // game opens with NOTHING queued: the check inspects the untouched page
  // before it queues the tie pair, so what it measures is a real on-load roll,
  // never its own seed. ──
  await postJson<ApiState>(page, "/api/new", {});
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  // Nothing rolls before the player presses Roll (chunk-04: a new game waits
  // for the press; nothing rolls by itself when the page opens). Run 1793897465
  // round 10 played the opening on load, and every check that went on to press
  // Roll was told "I pressed Roll and nothing happened" about a button greyed
  // out because the opening was already over.
  await page.waitForTimeout(2_500);
  // What a game holds in `dice` before its first roll is its own business (the spec says only
  // that lastRoll is null): run 1798213932's held [0,0], and was judged to have rolled. What it
  // DRAWS is a player's: a die has 1 to 6 on it, so one that reads 0 is wrong before Roll too.
  const untouched = await readState(page);
  const thrown = (untouched.dice ?? []).filter((n) => n >= 1 && n <= 6);
  expect(
    untouched.phase === "openingRoll" && thrown.length === 0 && untouched.lastRoll === null,
    `[aspect: autoroll] [needs: P103] ${seenMarker(thrown.length ? listInWords(thrown.map((n) => `a ${n}`)) : "the roll was already thrown")} the opening roll was played before Roll was pressed: phase ${untouched.phase}, dice ${JSON.stringify(untouched.dice)}, lastRoll ${JSON.stringify(untouched.lastRoll)}`,
  ).toBe(true);
  const early = (await diceOnScreen()).filter((d) => d.opacity > 0.05 && /^\d+$/.test(d.text) && !/^[1-6]$/.test(d.text));
  // Told beside what the roll itself then shows, not in place of it.
  expect.soft(
    early.length,
    `[aspect: notadie] [needs: P103] ${seenMarker(listInWords(early.map((d) => `a ${d.text}`)))} before Roll was pressed the page drew dice reading ${early.map((d) => d.text).join(", ")}`,
  ).toBe(0);
  // Only now queue the tie pair the Roll press below will consume.
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [4, 4] });
  const canRoll = await page
    .getByTestId("rollBtn")
    .click({ trial: true, timeout: 5_000 })
    .then(() => true, () => false);
  expect(canRoll, "[aspect: roll] [needs: P501 P601] the Roll button could not be clicked at the start of a game").toBe(true);

  // ── A tie: 4 and 4. The page says to roll again, anywhere a player can read
  // it, with any dash; both dice stay up, and the page waits for the player to
  // press Roll (chunk-04; the operator, 2026-10-18: manual). ──
  await rollAndCheck(page, [4, 4], () => page.getByTestId("rollBtn").click());
  // A tie played as if it were won is no second roll: run 1798231747's server made a 4-4
  // opening a double for one side, and was about to hear that the game had rolled again by
  // itself. The dice say which it was: the tied number still, or new ones ([aspect: self]).
  const atOnce = await readState(page);
  const tossed = atOnce.lastRoll?.dice ?? atOnce.dice ?? [];
  expect(
    atOnce.phase !== "openingRoll" && tossed.length > 0 && tossed.every((n: number) => n === 4),
    `[aspect: tiemoved] [needs: F85] ${seenMarker("we both threw a 4")} after a 4-4 tie the game left the opening roll: phase ${atOnce.phase}, dice ${JSON.stringify(tossed)}`,
  ).toBe(false);
  // It waits: three seconds on, still the opening roll, still the tie. Whether
  // a press of Roll then gets past it is F85's. Asked before the words, which
  // are only looks: run 1793021515's final build rolled the tie again by itself
  // and was told only that "Tie — roll again" was missing, so the model never
  // heard about the roll it made for the player. And before the dice colours:
  // run 1793525853 round 4 "fixed" a frozen tie by rolling it again by itself
  // and was told only that its opening dice were the wrong colours.
  // Rolled again means a new roll: the opening is over, or other dice are up.
  // Dice cleared while the tie waits are not a roll (run 1793564995 round 2:
  // they were told "rolled again by itself" about a page that waited) — that
  // the tied dice stay up is [aspect: dice] below.
  await page.waitForTimeout(3_000);
  const afterTie = await readState(page);
  const tieDice = JSON.stringify(afterTie.dice ?? []);
  expect(
    afterTie.phase === "openingRoll" && (tieDice === "[4,4]" || tieDice === "[]"),
    "[aspect: self] the tied opening roll rolled again by itself",
  ).toBe(true);
  await expect
    .poll(async () => (await page.locator("body").innerText()).replace(/\s+/g, " "), {
      message: "[aspect: tie] the tied opening roll never showed the words Tie — roll again",
      timeout: 5_000,
    })
    .toMatch(/tie\s*[—–-]\s*roll again/i);
  const tiedDice = await restingDice();
  expect(
    tiedDice,
    `[aspect: dice] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(tiedDice ? `I count ${tiedDice}` : "there are none")} the tied opening roll left fewer than two dice on screen`,
  ).toBeGreaterThanOrEqual(2);
  // The opening dice are never dimmed, tied or not (the spec's dice line): a
  // die the page draws greyed out is the build's fault, told, and the line names
  // whose die went grey so the model can place itself against it.
  const dimmedTie = (await diceOnScreen()).filter((die) => die.opacity < 0.9);
  expect(
    dimmedTie.length,
    `[aspect: faded] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(dimmedInWords(dimmedTie))} the opening dice went grey`,
  ).toBe(0);

  // ── Then a fresh game, 6 against 5, for the roll the player watches. ──
  await openWith([6, 5]);
  await rollAndCheck(page, [6, 5], () => page.getByTestId("rollBtn").click());
  const openingDice = await restingDice();
  expect(
    openingDice,
    `[aspect: dice] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(openingDice ? `I count ${openingDice}` : "there are none")} the opening roll left fewer than two dice on screen`,
  ).toBeGreaterThanOrEqual(2);

  // Whose die is whose, at a glance: the dice match the pieces — one drawn like the
  // computer's (black) pieces, the other like the player's (white) ones. The operator, run
  // 1792139998 round 3, of two white dice told apart by a green and a red outline:
  // "there STILL is no black and white die difference for the first roll (comp vs
  // player)". Judged by each die's median brightness against a white and a black
  // piece read the same way, so a fill, a gradient or an image all count and an
  // outline does not. The data-owner tags are the team's (F63), so the pair is read
  // by colour, not by tag.
  await waitForBoardSettled(page).catch(() => undefined);
  const dieBoxes = await diceOnScreen();
  expect(
    dieBoxes.length,
    `[aspect: dice] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(dieBoxes.length ? `I count ${dieBoxes.length}` : "there are none")} the opening roll did not leave two dice on screen to read their colours: saw ${dieBoxes.length}`,
  ).toBe(2);
  const [first, second] = dieBoxes.slice(0, 2);

  // A build may draw its dice with a fading roll animation (a `die rolling`
  // class that starts them see-through for ~0.6 s), and the colour and the
  // "played" state below are read off each die's computed style. Read only once
  // the dice have settled on the picture: a die caught mid-fade reads as already
  // played. Dice that never settle cannot be read at all — that is F93's
  // finding ("the dice land and stay still after a roll"), which runs on its
  // own and tells the build — so nothing is guessed or alarmed here. A bare
  // `return` would record this check as passed without ever judging the
  // colour; the check records itself not_run instead and says why. (F93
  // cannot be named in a [needs:] marker: F61 → F93 would close the existing
  // needs cycle F93 → F39 → F61.)
  if (!(await waitForDiceSettled(page))) {
    test.skip(true, "the dice never settled, so no colour could be read; F93 owns that finding");
  }

  // The opening pair is read FRESH — right after the throw resolves, before the
  // player plays either die. The opening dice are never dimmed (the spec's dice
  // line), so a pair the page draws greyed out is the BUILD's fault and is told
  // here, naming whose die went grey — never taken for a check that looked too
  // late. There is no "looked too late" case left to excuse: the pair is judged
  // as drawn.
  const dimmed = (await diceOnScreen()).filter((die) => die.opacity < 0.9);
  expect(
    dimmed.length,
    `[aspect: faded] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(dimmedInWords(dimmed))} the opening dice went grey`,
  ).toBe(0);

  const pieceBox = (color: "white" | "black") =>
    page.locator(`[data-testid="checker"][data-color="${color}"]`).first().boundingBox();
  const [dieAFill, dieBFill, whitePaint, blackPaint] = await sampleBoxMedianColour(page, [
    first,
    second,
    await pieceBox("white"),
    await pieceBox("black"),
  ]);
  expect(whitePaint !== null && blackPaint !== null, "[setup] [needs: REQ-RENDER/checker] expected a white and a black piece to read").toBe(true);
  expect(
    dieAFill !== null && dieBFill !== null && whitePaint !== null && blackPaint !== null,
    "[setup] [needs: REQ-RENDER/die REQ-RENDER/checker] a die or piece paint did not read from the picture",
  ).toBe(true);
  // A die has to be there before its colour can be: a bare number has none of its own.
  const shownDice = (await diceOnScreen()).slice(0, 2), bodies = await dieBodies(page, shownDice);
  const noDice = noDiceInWords(bodies.map((b, i) => ({ ...b, text: shownDice[i].text })), blackPaint!);
  expect(noDice, `[aspect: bare] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same REQ-RENDER/checker] ${seenMarker(noDice ?? "")} the opening dice are not drawn: ${JSON.stringify(bodies.map((b) => b.body))}`).toBeNull();

  // Each die is judged AS DRAWN: the opening pair is never dimmed, so the fill
  // on the picture is the fill a player sees, with nothing un-composited out of
  // it. The pair is read once the dice have settled, before either is played.
  const a = luminance(dieAFill!);
  const b = luminance(dieBFill!);
  const white = luminance(whitePaint!);
  const black = luminance(blackPaint!);
  const likeBlack = (v: number) => Math.abs(v - black) < Math.abs(v - white);
  expect(
    likeBlack(a) !== likeBlack(b),
    `[aspect: match] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(likeBlack(a) ? "both dice came up dark" : "both dice came up pale")} the opening dice do not match the pieces: die brightness ${a.toFixed(2)} and ${b.toFixed(2)} against white pieces ${white.toFixed(2)} and black pieces ${black.toFixed(2)}`,
  ).toBe(true);

  // ── The opening pair stays undimmed while the winner plays it: the greyed-out
  // look that marks a die as played belongs to later rolls only (chunk-04),
  // never the opening pair. The player won this 6-5 opening, so both numbers
  // are now his to play; playing ONE die moves the game into "move" with that
  // die gone from remainingDice — the state in which a page that reuses the
  // later-roll "played die" look greys it. The faded steps above judge the
  // untouched pair (tied, and fresh after the throw); this one judges the pair
  // mid-play. ──
  const openingHints = page.getByTestId("hint");
  const beforeFirstDie = await readState(page);
  let playedADie = false;
  if (beforeFirstDie.turn === "white" && beforeFirstDie.phase === "move" && beforeFirstDie.remainingDice.length > 0) {
    if (await pickUpAPiece(page, openingHints)) {
      const hintShown = await openingHints.first().isVisible().catch(() => false);
      if (hintShown) {
        await playerClick(openingHints.first());
        for (const end = Date.now() + 3_000; Date.now() < end; ) {
          if ((await readState(page)).remainingDice.length < beforeFirstDie.remainingDice.length) {
            playedADie = true;
            break;
          }
          await page.waitForTimeout(100);
        }
      }
    }
  }
  // Only a state in which the winner has actually played a die can judge the
  // pair: a build whose pick-up or play never happens is F03's and F45's
  // finding, so this step stays silent there rather than blaming the dice.
  const afterFirstDie = await readState(page);
  if (playedADie && afterFirstDie.turn === "white" && afterFirstDie.phase === "move") {
    // Judge once the computed opacities have been unchanged for a window: a
    // build that animates the played look would otherwise be caught mid-fade.
    let last = "";
    let stableSince = Date.now();
    const deadline = Date.now() + 3_000;
    while (Date.now() < deadline) {
      const now = (await diceOnScreen()).map((die) => die.opacity).join(",");
      if (now !== last) {
        last = now;
        stableSince = Date.now();
      } else if (Date.now() - stableSince >= 500) {
        break;
      }
      await page.waitForTimeout(100);
    }
    const dimmedWhilePlaying = (await diceOnScreen()).filter((die) => die.opacity < 0.9);
    expect(
      dimmedWhilePlaying.length,
      `[aspect: neverdimmed] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(dimmedInWords(dimmedWhilePlaying))} ${dimmedInWords(dimmedWhilePlaying)} went grey while the winner played the opening dice`,
    ).toBe(0);

    // ── The same pair after a reload: still two, mine and the computer's in our own
    // colours, neither greyed. Run 1798140297's page forgot whose the dice were on a
    // reload and drew its later-roll dice instead: both white and dimmed (O-074). ──
    await page.reload();
    await boardUp(page, "after I reloaded the page in my first turn");
    await waitForDiceSettled(page);
    const back = await diceOnScreen();
    const fills = back.length === 2 ? await sampleBoxMedianColour(page, back) : [];
    const grey = back.filter((die) => die.opacity < 0.9);
    const darks = fills.filter((fill) => fill !== null && likeBlack(luminance(fill))).length;
    const wrong =
      back.length !== 2
        ? `I count ${back.length === 0 ? "none" : back.length}`
        : grey.length > 0
          ? `${dimmedInWords(grey)} went grey`
          : fills.every((fill) => fill !== null) && darks !== 1
            ? `both came back ${darks === 2 ? "dark" : "pale"}`
            : null;
    expect(wrong, `[aspect: reloaded] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(wrong ?? "")} after a reload in the player's opening turn the two opening dice are not as they were`).toBeNull();
  }

  // The computer winning the opening is F88's: a game that freezes there blocks
  // everything after it, so it is its own stage-1 gate.
});

test("[F63] REQ-OPENING — the opening dice carry whose they are", async ({ page }) => {
  // The team's side of the opening roll (chunk-01's dice, chunk-04's tags): the
  // state carries the pair as [playerDie, computerDie], and each die drawn
  // carries a data-owner of "you" or "ai". Read from the elements themselves,
  // never from a position in a list.
  test.setTimeout(60_000);
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [6, 5] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await rollAndCheck(page, [6, 5], () => clickOpeningRoll(page));

  const inOrder = await expect
    .poll(async () => JSON.stringify((await readState(page)).dice), { timeout: 5_000 })
    .toBe("[6,5]")
    .then(() => true, () => false);
  const read = ((await readState(page)).dice ?? []).join(", then ") || "nothing";
  expect(inOrder, `[aspect: order] [needs: G31] the player throws a 6 and the computer a 5, and your state's dice read ${read}`).toBe(true);
  await expect
    .poll(
      async () =>
        page.locator('[data-testid="die"]').evaluateAll((els) => {
          const owners = els
            .filter((el) => (el as HTMLElement).checkVisibility())
            .map((el) => (el as HTMLElement).dataset.owner ?? "");
          return owners.includes("you") && owners.includes("ai");
        }),
      {
        message: "[aspect: owner] [needs: F61] the two opening dice never carried data-owner you and ai",
        timeout: 5_000,
      },
    )
    .toBe(true);
});

// ── WATCHING A TURN FRAME BY FRAME (F62, F65) ─────────────────────────────
// A turn the page plays — the computer's, or the player's under Fast Forward —
// is judged on what is drawn, frame by frame, through the tags the build
// prompt names only: the dice and one colour's pieces. Whatever the page's
// structure: pieces in a layer or inside their points, moved or redrawn, dice
// as numbers or as pips. Positions are read against the board, so a page that
// shifts as a whole is not a move. The server hands a turn back before the
// page has finished showing it (grader/meta/README.md "gate on the screen"),
// so the state only ever says that a turn happened; the frames say how it
// looked.
type PaceFrame = { t: number; dice: string; tones: string; pieces: string; locs: string; other?: { pieces: string; locs: string } };

// THE FACE OF A DIE IS WHAT IT SHOWS, NEVER ITS COLOUR. "The computer's dice came
// up" is read as the faces changing after End Turn, and twice a repaint of the
// player's own dice was read as a roll: a class dropped (R-0209), then run
// 1798140297's page, which redrew the played 3-1 in the computer's black 78 ms
// after End Turn and rolled two seconds later — told "the computer's dice came up
// 78 ms after End Turn". So a face is the marks on it — where each is laid out
// and what it says — with every colour left out. The colour is its own reading:
// light or dark, by the paint of the die itself.
async function readFaces(page: Page): Promise<void> {
  await page.evaluate(() => {
    const seen = (c: string) => c !== "transparent" && !/,\s*0\)$/.test(c);
    const plain = (s: string) => s.replace(/rgba?\([^)]*\)|#[0-9a-f]{3,8}\b/gi, "");
    const pseudo = (el: Element, which: string) => {
      const c = getComputedStyle(el, which);
      return c.content === "none" || c.content === "normal" ? "" : plain(`${c.content} ${c.backgroundImage} ${c.boxShadow}`);
    };
    const faceOf = (die: HTMLElement): string => {
      const marks: string[] = [];
      for (const el of die.querySelectorAll("*")) {
        const c = getComputedStyle(el);
        if (c.display === "none" || c.visibility === "hidden" || Number(c.opacity) === 0) continue;
        if (el instanceof HTMLImageElement) marks.push(`img ${el.getAttribute("src")}`);
        else if (el instanceof SVGElement) {
          if (el.tagName !== "svg" && el.tagName !== "g") marks.push(["cx", "cy", "r", "x", "y", "d", "points", "href"].map((a) => el.getAttribute(a) ?? "").join(",") + ` ${c.fill === "none"}`);
        } else if (el instanceof HTMLElement && (seen(c.backgroundColor) || c.backgroundImage !== "none" || pseudo(el, "::before") || pseudo(el, "::after"))) {
          // Laid out, not drawn: a die that spins or slides keeps its face.
          const inside = el.offsetParent === die || (el.offsetParent !== null && die.contains(el.offsetParent));
          marks.push(`${el.offsetLeft - (inside ? 0 : die.offsetLeft)},${el.offsetTop - (inside ? 0 : die.offsetTop)},${el.offsetWidth} ${pseudo(el, "::before")}${pseudo(el, "::after")}`);
        }
      }
      const text = (die.textContent ?? "").replace(/\s+/g, "");
      if (marks.length || text) return `${text}[${marks.join(";")}]`;
      const c = getComputedStyle(die);
      const own = `${c.backgroundImage === "none" ? "" : plain(c.backgroundImage)}${pseudo(die, "::before")}${pseudo(die, "::after")}`;
      return own || String(die.getAttribute("class") ?? "");
    };
    const toneOf = (die: HTMLElement): string => {
      // Its plain colour, or the middle of its gradient's colours.
      const paints = [die, ...die.querySelectorAll<HTMLElement>("*")]
        .filter((el) => el.clientWidth >= 0.7 * die.clientWidth)
        .map((el) => {
          const c = getComputedStyle(el);
          return (/gradient/.test(c.backgroundImage) ? (c.backgroundImage.match(/rgba?\([^)]*\)/g) ?? []) : [c.backgroundColor]).filter(seen);
        });
      const colours = (paints.find((c) => c.length) ?? []).map((c) => (c.match(/[\d.]+/g) ?? []).map(Number));
      if (!colours.length) return "?";
      const light = colours.reduce((sum, n) => sum + (0.2126 * n[0] + 0.7152 * n[1] + 0.0722 * n[2]) / 255, 0) / colours.length;
      return light > 0.6 ? "light" : light < 0.35 ? "dark" : "?";
    };
    const shown = () => [...document.querySelectorAll<HTMLElement>('[data-testid="die"]')].filter((el) => el.checkVisibility());
    (window as any).__dice = () => ({ dice: shown().map(faceOf).join("|"), tones: shown().map(toneOf).join("|") });
  });
}

// `other` records the other side's pieces beside these, for a stretch both sides play in.
async function recordFrames(page: Page, color: Player, other?: Player): Promise<void> {
  await readFaces(page);
  await page.evaluate(({ color, other }) => {
    type Pieces = { pieces: string; locs: string };
    type Frame = { t: number; dice: string; tones: string; other?: Pieces } & Pieces;
    const frames: Frame[] = [];
    const w = window as unknown as { __pace: { frames: Frame[]; on: boolean } };
    w.__pace = { frames, on: true };
    const tick = () => {
      if (!w.__pace.on) return;
      const board = document.querySelector('[data-testid="board"]')?.getBoundingClientRect();
      const ox = board?.x ?? 0;
      const oy = board?.y ?? 0;
      const { dice, tones } = (window as any).__dice() as { dice: string; tones: string };
      const of = (side: string): Pieces => {
        const drawn = [...document.querySelectorAll(`[data-testid="checker"][data-color="${side}"]`)].filter((el) =>
          (el as HTMLElement).checkVisibility(),
        );
        const pieces = drawn
          .map((el) => {
            const r = el.getBoundingClientRect();
            return `${Math.round((r.x + r.width / 2 - ox) / 4)}:${Math.round((r.y + r.height / 2 - oy) / 4)}`;
          })
          .sort()
          .join("|");
        const locs = drawn
          .map((el) => (el as HTMLElement).dataset.loc ?? "")
          .sort()
          .join("|");
        return { pieces, locs };
      };
      frames.push({ t: performance.now(), dice, tones, ...of(color), ...(other ? { other: of(other) } : {}) });
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }, { color, other });
}

// The page's clock and the dice drawn at this very moment: what was up when a
// turn began is read at the click itself, never from the last frame recorded
// before it, which can predate the page drawing it.
async function diceNow(page: Page): Promise<{ at: number; dice: string; tones: string }> {
  await readFaces(page);
  return page.evaluate(() => ({ at: performance.now(), ...((window as any).__dice() as { dice: string; tones: string }) }));
}

/**
 * How long, after `since`, the player's own dice stood on screen in the other
 * side's colour: the same faces as at the click, light turned dark. A roll's
 * tumbling faces can fall on the same numbers for a moment, so the longest one
 * spell counts, not the first frame.
 */
function repaintedFor(frames: PaceFrame[], since: number, before: { dice: string; tones: string }): number {
  let longest = 0;
  let from: number | null = null;
  for (const f of frames) {
    const turned = f.t > since && f.dice === before.dice && /^light(\|light)*$/.test(before.tones) && /^dark(\|dark)*$/.test(f.tones);
    if (!turned) from = null;
    else longest = Math.max(longest, f.t - (from ??= f.t));
  }
  return longest;
}

// "still" until the recorded pieces have moved on screen after `since`, then
// "moving" until drawing and tags have held still for 1.5 s: "settled".
async function piecesSettled(page: Page, since: number): Promise<string> {
  return page.evaluate((since) => {
    const frames = (window as unknown as { __pace: { frames: { t: number; pieces: string; locs: string }[] } }).__pace
      .frames;
    let moved = false;
    let last = -1;
    for (let i = 1; i < frames.length; i++) {
      if (frames[i].t <= since) continue;
      if (frames[i].pieces !== frames[i - 1].pieces) moved = true;
      if (frames[i].pieces !== frames[i - 1].pieces || frames[i].locs !== frames[i - 1].locs) last = frames[i].t;
    }
    if (!moved) return "still";
    return performance.now() - last >= 1500 ? "settled" : "moving";
  }, since);
}

async function stopFrames(page: Page): Promise<PaceFrame[]> {
  return page.evaluate(() => {
    const w = window as unknown as { __pace: { frames: PaceFrame[]; on: boolean } };
    w.__pace.on = false;
    return w.__pace.frames;
  });
}

// Where each move starts after `since`, read two ways. The tags: each move
// changes where the pieces are tagged (data-loc) once, and changes within
// 100 ms are one update. The drawing: the pieces' layout changes after a still
// spell of 120 ms — the frames of one slide are one move, but two slides with
// little rest between them read as one, and a slide whose reported position
// stalls for a few frames can read as two. So the tags time the moves whenever
// they show two or more; the drawing only when they do not (tags that lag the
// drawing). The first move is the earliest sign of either.
function moveStarts(frames: PaceFrame[], since: number): { starts: number[]; first: number } {
  const startsOf = (key: "pieces" | "locs", quiet: number): number[] => {
    const found: number[] = [];
    let last = -Infinity;
    for (let i = 1; i < frames.length; i++) {
      if (frames[i].t <= since || frames[i][key] === frames[i - 1][key]) continue;
      if (frames[i].t - last > quiet) found.push(frames[i].t);
      last = frames[i].t;
    }
    return found;
  };
  const drawn = startsOf("pieces", 120);
  const tagged = startsOf("locs", 100);
  return { starts: tagged.length >= 2 ? tagged : drawn, first: Math.min(drawn[0] ?? Infinity, tagged[0] ?? Infinity) };
}

// The roll as the player saw it before `firstMove`: the longest spell after
// `since` in which the dice drawn stayed the same — something drawn, and not
// `before`, the dice already up when the turn began. A rolling animation
// changes faces far faster; a die dimmed as it is used does not shorten the
// spell before it.
function readableDice(
  frames: PaceFrame[],
  since: number,
  firstMove: number,
  before: string,
): { shown: boolean; readable: number } {
  let readable = 0;
  let shown = false;
  for (let i = 0; i < frames.length; ) {
    const f = frames[i];
    let j = i;
    while (j + 1 < frames.length && frames[j + 1].dice === f.dice) j++;
    const from = Math.max(f.t, since);
    const to = Math.min(j + 1 < frames.length ? frames[j + 1].t : frames[j].t, firstMove);
    if (f.dice !== "" && f.dice !== before && to > from && f.t < firstMove) {
      shown = true;
      readable = Math.max(readable, to - from);
    }
    i = j + 1;
  }
  return { shown, readable };
}

// A finished turn reached the way the build's own game reaches one: the standard
// opening, a 3-1 rolled through the server and played there (8/5, 6/5). A finished
// turn LOADED through the debug route carries no moves, and a page may read it as
// a roll with no move and hand the turn over by itself: run 1795234131 (a2) did,
// and F55 and F62 told "End Turn couldn't be pressed" and "the computer's turn
// never went through" of a build whose End Turn worked in play.
// The player's roll played out through the server, the first listed move each
// time, until none is left: a finished turn reached the way the build's own game
// reaches one, with its moves in the history. Shared by every check that needs
// the player's finished turn to stay theirs. A finished turn LOADED through the
// debug route carries no moves, and a page may read it as a roll with no move and
// hand it over by itself: run 1795290402 (a2) did within a second, F67's first
// Fast Forward click timed out on a page already showing the computer's turn,
// and the player was told the double during Fast Forward went wrong.
async function rollPlayedOut(page: Page, prefer?: (move: Move) => boolean): Promise<ApiState> {
  let state = await readState(page);
  for (let guard = 0; guard < 4 && state.turn === "white" && state.phase === "move" && (state.legalMoves?.length ?? 0) > 0; guard++) {
    const move = (prefer && state.legalMoves.find(prefer)) || state.legalMoves[0]!;
    state = await postJson<ApiState>(page, "/api/move", { from: move.from, to: move.to, die: move.die });
  }
  return state;
}
const turnStillPlayers = (state: ApiState) =>
  state.turn === "white" && state.phase === "move" && state.remainingDice.length === 0 && !state.winner;

async function playOutTheRoll(page: Page, prefer?: (move: Move) => boolean): Promise<ApiState> {
  const state = await rollPlayedOut(page, prefer);
  expect(turnStillPlayers(state), `[aspect: turnheld] [needs: F92 G23 F47] ${seenMarker("the game still wasn't waiting for End Turn")} the roll played through the server did not finish the turn`).toBe(true);
  return state;
}

// A finished turn in a given position: the player's dice queued and rolled there
// (seedRolled), then played out.
async function playRolledTurn(
  page: Page,
  body: Record<string, any>,
  dice: number[],
  prefer?: (move: Move) => boolean,
): Promise<ApiState> {
  await seedRolled(page, body, dice);
  return playOutTheRoll(page, prefer);
}

async function playOwnFinishedTurn(page: Page): Promise<void> {
  await setupState(page, {
    points: startingPoints(),
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
    cube: { value: 1, owner: null },
    difficulty: "easy",
    winner: null,
    message: "",
  });
  await postJson(page, "/api/debug/roll", { dice: [3, 1] });
  await postJson(page, "/api/roll", {});
  await postJson(page, "/api/move", { from: 8, to: 5, die: 3 });
  await postJson(page, "/api/move", { from: 6, to: 5, die: 1 });
  const played = await readState(page);
  expect(played.points[5] === 2 && played.remainingDice.length === 0, `[aspect: turnheld] [needs: F92 G23 F47] ${seenMarker("I'd rolled a 3 and 1 and played both")} the 3-1 played through the server did not finish the turn`).toBe(true);
}

// The computer's turn as the player watches it, from End Turn: the opening
// position with the player's roll used up, easy (never doubles), the
// computer's roll fixed to 6-5 (two moves, always open, no hit). Shared by F62
// (its dice) and F77 (its moves): a player watching an instant computer sees
// both at once — no dice and every piece jumping together — so each is told
// on its own (run 1792224699, round 3: the operator saw both, the model heard only
// the dice).
//
// The server hands the turn back BEFORE the page has finished showing it
// (grader/meta/README.md "gate on the screen"), so the state only says the
// turn happened; the frames say how it looked.
async function watchComputerTurn(page: Page, turnNeeds: string): Promise<{
  clickAt: number;
  atClick: string;
  seen: string;
  frames: PaceFrame[];
  tonesAtClick: string;
}> {
  await openApp(page);
  await playOwnFinishedTurn(page);
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  const before = await readState(page);
  await postJson(page, "/api/debug/roll", { dice: [6, 5] });

  // Nothing is recorded until the page has finished drawing what it loaded:
  // End Turn live and the pieces held still, so the frames before the click
  // are a still picture of the player's finished turn.
  const endTurn = page.getByTestId("endTurnBtn");
  await expect(endTurn, `${turnNeeds} End Turn was not available with nothing left to play`).toBeEnabled();
  await waitForBoardSettled(page);

  // Record every frame: the dice drawn and where the black pieces sit.
  await recordFrames(page, "black");
  await page.waitForTimeout(200);
  const { at: clickAt, dice: atClick, tones: tonesAtClick } = await diceNow(page);
  await press(endTurn, `${turnNeeds} End Turn was not available with nothing left to play`);

  // The turn happened, as the state records it: the computer's pieces moved
  // and the turn is the player's again.
  await expect
    .poll(
      async () => {
        const state = await readState(page);
        return state.turn === "white" && blackOf(state) !== blackOf(before);
      },
      { message: `${turnNeeds} after End Turn the computer never moved and handed the turn back`, timeout: 20_000 },
    )
    .toBe(true);

  // The same turn as the player watches it: wait until the black pieces on
  // screen have moved and then held still.
  let seen = await piecesSettled(page, clickAt);
  for (const deadline = Date.now() + 15_000; seen !== "settled" && Date.now() < deadline; ) {
    await page.waitForTimeout(250);
    seen = await piecesSettled(page, clickAt);
  }
  return { clickAt, atClick, tonesAtClick, seen, frames: await stopFrames(page) };
}

// When the computer's dice first come up after `since`: the first frame drawing
// dice that are something, and not `before` (the player's dice still up at the
// click). Infinity when none ever do.
function diceUpAt(frames: PaceFrame[], since: number, before: string): number {
  return frames.find((f) => f.t > since && f.dice !== "" && f.dice !== before)?.t ?? Infinity;
}

test("[F62] REQ-PACING — the computer's turn is paced so its dice and moves can be followed", async ({ page }) => {
  test.setTimeout(120_000);
  // A computer that plays instantly is a computer the player cannot follow.
  // The operator, run 1792224699 round 3: "there should be 1 sec pause after i click
  // 'end turn' then followed by dice rolled. then wait one second again. then
  // ai moves one piece." This gate is the dice: they come up, about a second
  // after End Turn, and stay readable about a second before the first move.
  // The spacing of the moves is F77's.
  const { clickAt, atClick, tonesAtClick, seen, frames } = await watchComputerTurn(page, "[aspect: turn] [needs: F47 G25]");
  // Dice before a first move only mean something once a move was drawn.
  expect(seen, "[aspect: drawn] [needs: REQ-RENDER/checker P701 F03 F45] the computer's pieces never moved on screen").not.toBe("still");

  const { first: firstMove } = moveStarts(frames, clickAt);
  // The player's dice stay the player's (chunk-04: a played die "greys out but keeps
  // its colour"): turned black after End Turn, they read as the computer's roll.
  const repainted = repaintedFor(frames, clickAt, { dice: atClick, tones: tonesAtClick });
  expect(
    repainted,
    `[aspect: repainted] [needs: F03 F45] ${seenMarker(`they stand there black for ${(repainted / 1000).toFixed(1)} seconds`)} the player's own dice stood on screen in the computer's colour for ${repainted.toFixed(0)} ms after End Turn, before it rolled`,
  ).toBeLessThan(250);
  const { shown, readable } = readableDice(frames, clickAt, firstMove, atClick);
  const diceUp = diceUpAt(frames, clickAt, atClick);
  const late = diceUp - firstMove;
  const howLate =
    diceUp === Infinity
      ? "no dice of its own came up at all"
      : late < 100
        ? "its dice and its first move came up at the same moment"
        : `its first piece moved ${(late / 1000).toFixed(1)} seconds before its dice came up`;
  expect(shown, `[aspect: dice] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same F03 F45] ${seenMarker(howLate)} the computer's dice never showed before its first move`).toBe(true);
  const upAfter = diceUpAt(frames, clickAt, atClick) - clickAt;
  expect(upAfter, `[aspect: wait] [needs: F03 F45] the computer's dice came up ${upAfter.toFixed(0)} ms after End Turn`).toBeGreaterThanOrEqual(800);
  expect(readable, `[aspect: first] [needs: F03 F45] the computer's roll was up ${readable.toFixed(0)} ms before its first move`).toBeGreaterThanOrEqual(800);
});

test("[F77] REQ-PACING — the computer moves one piece at a time", async ({ page }) => {
  test.setTimeout(120_000);
  // The computer's moves as the player watches them: drawn on the board, one
  // after another, each about half a second after the last (the build prompt,
  // chunk-04). Its dice are F62's. A turn that never went through, or whose
  // pieces never moved on screen, is F62's too (its [aspect: turn] and
  // [aspect: drawn]): both fail together on either, and only F62 tells it.
  const { clickAt, seen, frames } = await watchComputerTurn(page, "[needs: F62]");
  expect(seen, "[aspect: aistill] [needs: F62] the computer's pieces never moved on screen").not.toBe("still");

  const { starts } = moveStarts(frames, clickAt);
  const gaps = starts.slice(1).map((t, i) => t - starts[i]);
  expect(
    starts.length >= 2 && gaps.every((gap) => gap >= 350),
    `[aspect: between] [needs: F03 F45] the computer's moves started ${starts.length < 2 ? "together" : gaps.map((g) => `${g.toFixed(0)} ms`).join(", ") + " apart"}`,
  ).toBe(true);
});

test("[G05] REQ-HIGHER-DIE — use higher die", async ({ page }) => {
  // Judged on screen, as a player meets it. Run 1790627099's server listed the
  // smaller number's move in this spot while its page showed only the 4, and
  // the player was told the game "showed me a move with the smaller number":
  // the gate had read the server's list. One white piece on 13 and a
  // three-deep black block on 6: with a 3 and a 4 only one number plays, and it
  // must be the 4. (Three deep, not two: a two-deep block trips the
  // land-on-a-block mutation M12, whose own line is G04's.)
  await openApp(page);
  const points = emptyPoints();
  points[13] = 1;
  points[6] = -3;
  await seedRolled(page, { points, bar: { white: 0, black: 0 }, off: { white: 14, black: 12 }, message: "" }, [3, 4]);
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  // The player picks the piece up and reads the hints it shows. A piece that
  // shows none offers the smaller number nothing: not this gate's finding.
  const hints = page.getByTestId("hint");
  const piece = page.locator('[data-testid="checker"][data-color="white"][data-loc="13"]');
  if ((await piece.count()) > 0) await playerClickUntilShown(piece.last(), hints, 3);
  const shown = await hints.evaluateAll((els) =>
    els
      .map((el, i) => ({ i, text: (el as HTMLElement).innerText, on: (el as HTMLElement).checkVisibility() }))
      .filter((hint) => hint.on),
  );
  const smaller = shown.find((hint) => hintWords(hint.text).includes("3"));
  if (smaller) {
    const board = async () => {
      const s = await readState(page);
      return JSON.stringify([s.points, s.bar, s.off]);
    };
    const before = await board();
    await playerClick(hints.nth(smaller.i));
    const played = await expect
      .poll(board, { timeout: 2_000 })
      .not.toBe(before)
      .then(
        () => true,
        () => false,
      );
    expect(played, `${seenMarker("I had a 3 and a 4 to play, and it let me play the 3")} the game played the smaller number`).toBe(false);
    // The hint is the page's own when the server lists no move for the smaller
    // number: said by the team, which sees the list. Run 1795229136 (a4-a6): the
    // server listed only 13>9/4, the page drew 9(4) and 10(3), and the model,
    // told only "the game still shows me a move for the smaller one", rewrote its
    // server's (already right) move list three rounds running.
    const listed = ((await readState(page)).legalMoves ?? []).some((m) => m.die === 3);
    expect(
      listed,
      "[aspect: pagehint] with only the bigger number playable, your server's legalMoves list no move for the smaller one, but the page draws a hint for it",
    ).toBe(true);
  }
  expect(smaller === undefined, `[aspect: offered] ${seenMarker("I had a 3 and a 4 to play, and it showed me a move for the 3")} the game showed a hint for the smaller number`).toBe(true);
});

test("[G05] REQ-HIGHER-DIE — the server lists only the bigger number when one can be played", async ({ page }) => {
  // The same spot as the screen check above, read from the server. When the
  // page plays the smaller number, the fault is usually the server's move list,
  // and the team says so at the same stage (the operator, 2026-11-19: a server fault
  // is told by the team too). Run 1795167020's model put a filter on its page,
  // broke the hints for an ordinary roll, took it out, and played the 3 again —
  // its server listed 13→10 all along.
  await openApp(page);
  const points = emptyPoints();
  points[13] = 1;
  points[6] = -3;
  const rolled = await seedRolled(page, { points, bar: { white: 0, black: 0 }, off: { white: 14, black: 12 }, message: "" }, [3, 4]);
  const smaller = ((rolled?.legalMoves ?? []) as { from: number; to: number; die: number }[]).filter((m) => m.die === 3);
  expect(
    smaller.map((m) => `${m.from}→${m.to}`),
    "[aspect: listed] on a roll where the two numbers can't both be played, and the bigger one has a move, your server's legalMoves still list moves for the smaller one",
  ).toEqual([]);
});

// ── F103: the number on a hint can be read ────────────────────────────────────
// Two finished games had it about 8 px tall, dark on green, in the hint's corner, and passed: the
// spec only said it must be there. Since 12-25 it says how it stands (chunk-04-l3).
test("[F103] REQ-HINT-NUMBER — a mover can make out which die each marker uses", async ({ page }) => {
  await openApp(page);
  // 13 with a 3 and a 2: one marker on each colour of point, neither on a piece.
  await setupState(page, { points: startingPoints(), bar: { white: 0, black: 0 }, off: { white: 0, black: 0 }, turn: "white", phase: "roll", dice: [], remainingDice: [], cube: { value: 1, owner: null }, difficulty: "easy", winner: null, message: "" });
  await postJson(page, "/api/debug/roll", { dice: [3, 2] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await rollAndCheck(page, [3, 2], () => page.getByTestId("rollBtn").click());
  await waitForDiceSettled(page);
  const hints = page.getByTestId("hint");
  await playerClickUntilShown(page.locator('[data-testid="checker"][data-color="white"][data-loc="13"]').last(), hints);
  await expect(hints, `[aspect: nohints] [needs: F03 F04 F75] ${seenMarker("my piece on point 13, with a 3 and a 2 to play")} a picked piece showed no two hints`).toHaveCount(2);
  const words = (await hints.allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim());
  await page.mouse.move(2, 2);
  const seen = await numbersOnMarkers(page, '[data-testid="hint"]');
  const faults = seen.flatMap((n, i) => {
    if (!n) return [];
    const wrong = [
      n.height < 11 ? `about ${Math.round(n.height)} px tall` : "",
      Math.max(Math.abs(n.dx), Math.abs(n.dy)) > 5 ? `${Math.round(Math.max(Math.abs(n.dx), Math.abs(n.dy)))} px off the middle` : "",
      n.contrast < 2.9 ? `hard to tell from what's behind it (${n.contrast.toFixed(1)} to 1)` : "",
    ].filter(Boolean);
    return wrong.length ? [`the ${words[i]} is ${listInWords(wrong)}`] : [];
  });
  expect(seen.some(Boolean), "[aspect: blank] [needs: F04] the hints carry their numbers, but none can be seen on them").toBe(true);
  expect(faults.length, `${seenMarker(faults.join(", and "))} the number on a hint can't be read at a glance: ${faults.join(", and ")}`).toBe(0);
});

test("[F75] REQ-HINT — the hints are the picked piece's own moves", async ({ page }) => {
  // Every hint a player meets after picking up a piece is a move of THAT piece.
  // The operator, run 1792221909 round 2: "i click on piece on top right. it shows hints
  // as if i rolled 2, 4 … i tried to move a piece and a completely different piece
  // than what i clicked moved instead." Run 1792190110 round 3: the piece on 13
  // (legal to 10 and 8) drew its hints on 20 and 22. Its own check, apart from
  // F04, so these are told in the same round as hints shown before a pick.
  // Judged by the point under each hint's centre against the server's own legal
  // moves; white travels down the numbers, so a higher number is behind a piece.
  test.setTimeout(150_000);
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [5, 3] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await rollAndCheck(page, [5, 3], () => clickOpeningRoll(page));
  const state = await readState(page);
  expect(state.legalMoves.length, `[aspect: nolegal] [needs: REQ-HINT/hint] ${seenMarker("the opening roll was mine")}`).toBeGreaterThan(0);

  const sources = [...new Set(state.legalMoves.map((m) => m.from))].filter((f) => typeof f === "number") as number[];
  const behind: string[] = [];
  const astray: string[] = [];
  // The same two findings as a player says them, one for the first piece that shows each.
  const behindSeen: string[] = [];
  const astraySeen: string[] = [];
  // Where each picked piece's hints sat, by point, to tell hints that follow the
  // piece from hints that never move.
  const seen: { from: number; at: string }[] = [];
  let oversized = false;
  let widestSeen = 0;
  let pointWidest = 0;
  for (const from of sources) {
    // A fresh page per piece, so picking one is never read as a move of another.
    await page.reload();
    await waitForBoardSettled(page).catch(() => undefined);
    const top = page.locator(`[data-testid="checker"][data-color="white"][data-loc="${locAttr(from)}"]`);
    const n = await top.count();
    if (n === 0) continue;
    await playerClick(top.last());
    await page.waitForTimeout(600);
    const legalTo = new Set(state.legalMoves.filter((m) => m.from === from).map((m) => m.to));
    const points = await readPointBoxes(page);
    const under = (h: { x: number; y: number }) =>
      points.find((pt) => h.x >= pt.x && h.x <= pt.x + pt.width && h.y >= pt.y && h.y <= pt.y + pt.height)?.num ?? null;
    // Where each backward hint sits AND where the piece's moves go: run
    // 1795152917's model read "13→17" alone as a move and reasoned in circles
    // for two rounds; the destinations make the misplacement plain.
    const over: number[] = [];
    const spots = (await settledHintPositions(page)).map(under);
    seen.push({ from, at: JSON.stringify([...new Set(spots)].sort((a, b) => (a ?? 0) - (b ?? 0))) });
    for (const at of spots) {
      if (at !== null && at > from) over.push(at);
      else if (at === null || !legalTo.has(at)) {
        astray.push(`${from}→${at ?? "no point"}`);
        astraySeen.push(`my piece on ${from} had one ${at === null ? "that wasn't on any point" : `on ${pointsInWords([at])}`}`);
      }
    }
    if (over.length > 0) {
      const goes = [...legalTo].map((to) => (to === 25 ? "off" : String(to)));
      behindSeen.push(`my piece on ${from} had them on ${pointsInWords(over)}`);
      behind.push(`the piece on ${from}: drawn over ${over.join(", ")}, where its moves go to ${goes.join(", ")}`);
    }
    const widest = await page
      .locator('[data-testid="hint"]')
      .evaluateAll((els) =>
        Math.max(0, ...els.filter((el) => (el as HTMLElement).checkVisibility()).map((el) => el.getBoundingClientRect().width)),
      );
    const pointWide = points.length ? Math.max(...points.map((pt) => pt.width)) : 0;
    widestSeen = Math.max(widestSeen, widest);
    pointWidest = Math.max(pointWidest, pointWide);
    if (pointWide > 0 && widest > 1.5 * pointWide) oversized = true;
  }
  // A hint far bigger than a point has its centre wherever its size throws it,
  // not where it was put: run 1794248721 rounds 13-15 anchored each hint on the
  // right point but drew it 654 px across, so its centre landed on no point, and
  // "hints sit on points it can't move to" was told three rounds running while
  // the model's placement was right. The size is told first, in this stage (F86
  // judges hint size too, but sits a stage later); placement is judged after.
  expect(
    !oversized,
    `[aspect: size] [needs: REQ-HINT/hint F03 F84] ${seenMarker(`one is ${timesInWords(widestSeen / Math.max(1, pointWidest), "wide as a point")}`)} a hint is ${Math.round(widestSeen)} px across and a point ${Math.round(pointWidest)} px`,
  ).toBe(true);
  // Hints that sit in one place whichever piece is picked up don't go "the wrong
  // way round" — they never follow the piece at all. Run 1795220321 (a2): the
  // pieces on 13, 8, 6 and 24 all drew their hints over point 13, and the pieces
  // below 13 were told "its hints go clockwise". Told as what it is, first.
  const placed = seen.filter((s) => s.at !== "[]");
  const fixedAt = new Set(placed.map((s) => s.at));
  expect(
    !(placed.length >= 2 && placed.length === seen.length && fixedAt.size === 1),
    `[aspect: fixed] [needs: REQ-HINT/hint F03 F84] ${seenMarker(`my pieces on ${listInWords(placed.map((s) => String(s.from)))} all showed them in the same spot`)} whichever piece was picked up, its hints sat over the same points ${[...fixedAt][0] ?? ""} — the pieces on ${placed.map((s) => s.from).join(", ")}`,
  ).toBe(true);
  expect(behind, `[aspect: backwards] [needs: REQ-HINT/hint F03 F84] ${seenMarker(behindSeen[0] ?? "")} hints drawn over points the picked piece has already passed — ${behind.join("; ")}`).toEqual([]);
  expect(astray, `[aspect: astray] [needs: REQ-HINT/hint F03 F84] ${seenMarker(astraySeen[0] ?? "")} hints on points the picked piece can't reach: ${astray.join(", ")}`).toEqual([]);

});

test("[F05] REQ-TURN — no-legal-move notice", async ({ page }) => {
  await openApp(page);

  const points = emptyPoints();
  points[23] = -2; // black blocks white entry for die 2 (25-2=23)
  points[21] = -2; // black blocks white entry for die 4 (25-4=21)
  // The remaining black checkers — the golden client requires exactly 15 per
  // side — far from black's home with room ahead: whatever the computer rolls
  // next, it can move, so its own "no moves" message never stands in for the
  // player's (run 1791204055: the build wiped the player's notice, the
  // computer's random 6-5 found no move, and "AI rolled [6, 5] — No moves
  // available." passed this check).
  points[2] = -11;
  points[1] = 14; // 14 white in home; the 15th white checker is on the bar (below)

  await setupState(page, {
    points,
    bar: { white: 1, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  // Whose turn the page says it is before the roll — the player's.
  const yourTurn = ((await page.getByTestId("turnIndicator").textContent()) ?? "").trim();
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [2, 4] });
  await rollAndCheck(page, [2, 4], () => page.getByTestId("rollBtn").click());

  // A player with no move exists only once pieces come in off the bar where
  // they should (G06): run 1790633807's entered at the wrong end.
  const message = page.getByTestId("message");
  await expect(message).toBeVisible();
  await expect(message, "[aspect: notice] [needs: G06 F03 F45]").not.toHaveText(/^\s*$/);
  await expect(message, "[aspect: notice] [needs: G06 F03 F45]").toContainText(/no moves available/i);
  // The player's own notice: shown while the page still says it is the
  // player's turn. Run 1791204055's build wiped the player's notice and handed
  // over at once; the computer's random 6-5 then printed "AI rolled [6, 5] — No
  // moves available.", and that passed this check for a player never told.
  const turnAtNotice = ((await page.getByTestId("turnIndicator").textContent()) ?? "").trim();
  // Still the player's turn means the indicator has not been handed to the
  // computer. It may gain words once dice are up ("Your turn (2 dice)", run
  // 1791399197's build, whose notice DID show and was told it never did), so
  // only an indicator that now names the computer counts as moved on.
  const handedOver =
    turnAtNotice !== yourTurn &&
    !turnAtNotice.startsWith(yourTurn) &&
    /\b(ai|computer|black|opponent|cpu)\b/i.test(turnAtNotice);
  expect(handedOver, "[aspect: late] [needs: G06 F03 F45] the notice showed only after the turn indicator moved on from the player").toBe(false);
});

test("[F24] REQ-TURN — stuck turn state", async ({ page }) => {
  await openApp(page);

  const points = emptyPoints();
  points[23] = -2; // black blocks white entry for die 2 (25-2=23)
  points[21] = -2; // black blocks white entry for die 4 (25-4=21)
  // The remaining black checkers, far from black's home with room ahead, so
  // the computer's next roll always has a move — as in F05.
  points[2] = -11;
  points[1] = 14; // 14 white in home; the 15th white checker is on the bar (below)

  await setupState(page, {
    points,
    bar: { white: 1, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  await postJson<ApiState>(page, "/api/debug/roll", { dice: [2, 4] });
  await rollAndCheck(page, [2, 4], () => page.getByTestId("rollBtn").click());

  const whiteBarChecker = page.locator(
    '[data-testid="checker"][data-color="white"][data-loc="bar"]',
  );
  await expect(whiteBarChecker, `[aspect: nopiece] [needs: F10] ${seenMarker("it was on the bar and didn't show there")}`).toHaveCount(1);
  // The bar column div overlays the checker (and it isn't selectable in a stuck
  // state anyway) — force past the pointer-interception to prove no hints appear.
  await whiteBarChecker.first().click({ force: true });
  // Stuck only once pieces come in off the bar where they should (G06): run
  // 1790633807's entered at the wrong end and showed hints there.
  await expect(page.getByTestId("hint"), "[aspect: hints] [needs: G06]").toHaveCount(0);

  // The server's own fields for a stuck turn are its contract: told by the team as
  // exactly that (the operator 2026-11-23: no untold checks). Run 1794516809's page passed
  // the turn by itself (F48) while /api/state never set turnOver, and the player
  // was told "it keeps me stuck or still shows me places to click" — the wrong
  // voice and the wrong fault.
  const state = await readState(page);
  const stuck = `[aspect: stuckstate] [brief] [needs: G06] a turn stuck on the bar answered turnOver ${state.turnOver} with ${Array.isArray(state.legalMoves) ? `${state.legalMoves.length} legal moves` : "no legalMoves list"}`;
  expect(state.turnOver, stuck).toBe(true);
  expect(state.legalMoves, stuck).toHaveLength(0);
});

test("[F47] REQ-TURN — the turn waits for End Turn", async ({ page }) => {
  // The turn no longer ends by itself after a move: it stays white's until End
  // Turn is clicked, and Undo keeps working the whole time. A position white
  // can move in — the opening shape, mirrored — so a forced [6,5] gives two
  // plies and "done moving" is a real choice, never a stuck turn.
  test.setTimeout(90_000);
  await openApp(page);

  const points = emptyPoints();
  points[1] = 2;
  points[12] = 5;
  points[17] = 3;
  points[19] = 5;
  points[24] = -2;
  points[13] = -5;
  points[8] = -3;
  points[6] = -5;

  await setupState(page, {
    points,
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  await postJson<ApiState>(page, "/api/debug/roll", { dice: [6, 5] });
  await rollAndCheck(page, [6, 5], () => page.getByTestId("rollBtn").click());
  // The roll lands and white has a move to play.
  const offered = await expect
    .poll(async () => (await readState(page)).legalMoves.length)
    .toBeGreaterThan(0)
    .then(() => true, () => false);
  expect(offered, `[aspect: nomove] [needs: F03] [needs: F45] ${leavesOut(await readState(page), "every move")}`).toBe(true);

  // The turn is not over while moves are left to play. Run 1795164653's server
  // said turnOver right after this roll (6-5, four moves listed); the play-out
  // below stopped where the server said, played nothing, and the player was told
  // "the Undo button is greyed out for the full duration of the turn" of a turn
  // with no move in it — its Undo worked once a move was made (played by hand).
  // The team says what the server said, at this stage (the operator, 2026-11-19: a
  // server fault is told by the team too).
  // One rule, both halves told by one line (the late half is below): turnOver is
  // false while a move is left to play and true once none is.
  const rolled = await readState(page);
  expect(
    rolled.turnOver,
    "[aspect: turnover] [needs: F03 F45] right after the roll, with moves still to play, your server's state already says turnOver is true",
  ).toBe(false);

  // Play the plies the way a player does — pick up a movable checker, click a
  // hint — until the dice are used up (or the server says the turn is over): a
  // player stops when there is nothing left to play, not on a flag. Run
  // 1794853654 round 3's build left turnOver false with no dice left, the loop
  // played on, and the model was told "my turn ends by itself" of a turn that
  // held — End Turn waiting, the computer still. Playing the roll out is a step
  // on the way to this check's subject: when it fails the turn was never judged,
  // so it says what it met (STEP lines) and hands no brief back: F47's excerpt is
  // how the turn ends, not how a roll is played (stages.py is_brief). It was a
  // [setup] step until run 1798213932's build showed no hints after the first
  // move: a fault of the build's, and the run stopped on a grader alarm.
  const hints = page.getByTestId("hint");
  // Played out when nothing is left to play — no die, or no move listed — as a
  // player stops; a turnOver flag with moves still listed does not stop a player.
  const playedOut = (s: ApiState): boolean => s.remainingDice.length === 0 || s.legalMoves.length === 0;
  // Whether Undo was live after each move of the first play-out: greyed out
  // the whole turn and greyed out only once the turn waits are different
  // faults, told apart below (the operator, 2026-11-20).
  const undoBtn = page.getByTestId("undoBtn");
  const undoAfterMove: boolean[] = [];
  // "with 5, 3 to play", "after my first move, with 3 to play": when a step met what it met.
  const after = (moves: number, s: ApiState): string =>
    `${moves === 0 ? "" : moves === 1 ? "after my first move, " : `after ${moves} moves, `}with ${diceInWords(s.remainingDice)} to play`;
  const playUntilTurnOver = async (told: string, watchUndo = false): Promise<void> => {
    for (let i = 0; i < 4; i++) {
      const s = await readState(page);
      if (playedOut(s)) return;
      // A player picks up what is drawn once it holds still, as F33 does: run
      // 1794892305 round 8's pick-up after Undo, clicked while the board still
      // redrew under the grader's load, found no checker, and the turn's brief
      // was handed back to a build whose turn waited and whose Undo worked
      // (6 of 6, then 16 of 16 passes run alone).
      await waitForBoardSettled(page).catch(() => undefined);
      expect(
        await pickUpAPiece(page, hints),
        `[aspect: nohints] [needs: F03] [needs: F45 F59] ${seenMarker(`${after(i, s)}, I clicked every piece that could move and nothing showed where it could go`)} ${told}: no checker could be picked up`,
      ).toBe(true);
      await playTheHint(page, hints.first(), "[needs: F45]");
      if (watchUndo) {
        undoAfterMove.push(await expect(undoBtn).toBeEnabled({ timeout: 1_500 }).then(() => true, () => false));
      }
    }
    const last = await readState(page);
    expect(
      playedOut(last),
      `[aspect: turnheld] [needs: F45] ${seenMarker(`after four moves there ${last.remainingDice.length === 1 ? "was" : "were"} still ${diceInWords(last.remainingDice)} to play`)} ${told}: white could not finish the roll's moves`,
    ).toBe(true);
  };
  await playUntilTurnOver("playing the roll", true);

  // The heart of the gate: wait as long as a player takes to find the button and
  // the turn must still be white's, still in the move phase — it ends only at End
  // Turn. 1.6 s let run 1791408711's build, which ends the turn by itself after
  // exactly 2 s, pass; a player reading "End your turn" takes longer than that.
  await page.waitForTimeout(4000);
  const held = await readState(page);
  expect(held.turn, "[brief] [aspect: endsitself] My turn ended by itself before I clicked End Turn.").toBe("white");
  expect(held.phase, "[brief] [aspect: endsitself] My turn left the move phase by itself.").toBe("move");

  // The other half of the turnOver rule: once nothing is left to play, the turn
  // waits with turnOver true. That is the state every later check LOADS for a
  // finished turn instead of playing to it (F55, F62, F77, F94, the cube's
  // checks), and each of their End Turn steps [needs: F47] — so this is where a
  // build proves its own play reaches that state. Run 1795174621's server kept
  // turnOver false with every die used, and its page ended the turn whenever
  // turnOver was true: in play the two cancelled and End Turn worked, but the
  // loaded state stuck, and the player was told "End Turn couldn't be pressed"
  // and "the computer's turn never went through" of a build a player could play.
  // After the held checks, so a turn that ends by itself is told as that.
  expect(
    held.turnOver,
    "[aspect: turnover] [needs: F03 F45] after the last move is played, with nothing left to play, your server's state still says turnOver is false",
  ).toBe(true);

  // Undo still works while the turn waits: the button is live and clicking it
  // gives a die back. Greyed out after every move and while the turn waits is
  // told as that — The operator, 2026-11-20, playing run 1795161793's build: "the undo
  // button is physically greyed out for the full duration of the turn. I cannot
  // ever undo my turns". Live after a move but greyed once the turn waits is a
  // partial fault with its own line, so neither is told of the other.
  const undoLive = await expect(undoBtn)
    .toBeEnabled()
    .then(
      () => true,
      () => false,
    );
  if (!undoLive && undoAfterMove.length > 0) {
    expect(
      undoAfterMove.some(Boolean),
      "[brief] [aspect: undonever] [needs: G23 F45] the Undo button was greyed out after every move of the turn and while it waited",
    ).toBe(true);
    expect(undoLive, "[brief] [aspect: undo] [needs: G23 F45] Undo was live after a move, but greyed out once the turn waited").toBe(true);
  }
  const beforeUndo = (await readState(page)).remainingDice.length;
  await undoBtn.click();
  await expect
    .poll(async () => (await readState(page)).remainingDice.length, "[aspect: undoclick] [needs: G23 F45] Undo did not give a die back")
    .toBeGreaterThan(beforeUndo);

  // Undo steps the moves back ONE at a time (chunk-04:18). The dice the undo
  // returns are read only once they hold still: a build whose single press of
  // Undo takes the turn's dice back in one go never rests at the first count it
  // shows, so a count that is still moving is not the count a player ends with.
  // Only a turn that really held a second move can be judged — a play-out that
  // stopped after a single ply leaves nothing to step back through, so this
  // step is silent there (a pass) rather than blaming the build for the setup.
  if (undoAfterMove.length >= 2) {
    const settledRemainingDice = async (): Promise<number> => {
      let previous = -1;
      for (let i = 0; i < 40; i++) {
        const now = (await readState(page)).remainingDice.length;
        if (now === previous) return now;
        previous = now;
        await page.waitForTimeout(300);
      }
      return previous;
    };
    await waitForBoardSettled(page).catch(() => undefined);
    const afterUndo = await settledRemainingDice();
    expect(
      afterUndo,
      `[aspect: oneatatime] [needs: G23 F45] ${seenMarker(`I'd played ${undoAfterMove.length} moves and one click gave back ${afterUndo} of the numbers`)} after I played ${undoAfterMove.length} moves, one press of Undo gave back ${afterUndo} dice — it should take them back one at a time`,
    ).toBe(beforeUndo + 1);
  }

  // With a move to play again, the message can't say there is none: tree 1798193022's
  // server left "No moves available" up after every undo of a finished turn.
  const undone = await readState(page);
  const words = ((await page.getByTestId("message").textContent()) ?? "").trim();
  if (undone.turn === "white" && (undone.legalMoves ?? []).length > 0) {
    // Told beside what the turn does next, not in place of it: run 1798226143 had this and a
    // half-played turn that ended by itself, and heard of the second a round later.
    expect.soft(
      /no moves available/i.test(words),
      "[aspect: stalewords] [needs: G23 F45 P608] Undo gave me a move to play again, and the message still said there was none",
    ).toBe(false);
  }

  // Undo cleared turnOver, so play the die back to finish the turn again — then
  // End Turn, and only End Turn, hands over to the computer.
  await playUntilTurnOver("after Undo");

  const endTurnBtn = page.getByTestId("endTurnBtn");
  await expect(endTurnBtn, "[brief] [aspect: endturnoff] [needs: F45] End Turn was not available once the moves were done").toBeEnabled();
  const beforeEnd = await readState(page);
  const blackAt = (s: ApiState): string =>
    JSON.stringify([s.points.map((n) => Math.min(n, 0)), s.bar.black, s.off.black]);
  await press(endTurnBtn, "[brief] [aspect: endturnoff] [needs: F45] End Turn was not available once the moves were done");

  // The turn hands over: the server shows black (the computer) at some point
  // after End Turn, or the computer's turn has already been played — its pieces
  // moved, or the turn is back to white for a new roll. Run 1792224699's build
  // plays the whole computer turn inside the End Turn request, so black never
  // shows in a poll; the operator played it and End Turn handed over fine (round 3).
  // Too fast a computer turn is F62's complaint, never this one.
  let sawBlack = false;
  await expect
    .poll(
      async () => {
        const s = await readState(page);
        if (s.turn === "black" || blackAt(s) !== blackAt(beforeEnd) || (s.turn === "white" && s.phase === "roll")) {
          sawBlack = true;
        }
        return sawBlack;
      },
      { message: "[aspect: endturn] [needs: F45] the turn did not hand over to the computer after End Turn", timeout: 6000 },
    )
    .toBe(true);
});

test("[F100] REQ-TURN — a half-played turn waits for End Turn too", async ({ page }) => {
  // F47's twin, and a check of its own: it was F47's last step until run 1798229596, whose
  // fixes flipped one condition back and forth. Each round F47 stopped at the case that was
  // broken, so nobody saw that the other had just been working, and the model wasn't told.
  await openApp(page);
  // A turn of one move: the 6 plays, then the 5 has nowhere to go. "After you've played every
  // die you can, the game waits for you to click End Turn" (chunk-04): only a roll with no move
  // at all passes by itself. A page that passes on "numbers left and no move" ends this turn too.
  const oneMove = emptyPoints();
  oneMove[12] = 15;
  oneMove[7] = -2;
  oneMove[1] = -2;
  oneMove[24] = -11;
  await setupState(page, { points: oneMove, bar: { white: 0, black: 0 }, off: { white: 0, black: 0 }, turn: "white", phase: "roll", dice: [], remainingDice: [], message: "" });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [6, 5] });
  await rollAndCheck(page, [6, 5], () => page.getByTestId("rollBtn").click());
  await waitForBoardSettled(page).catch(() => undefined);
  const only = await readState(page);
  expect(only.legalMoves.some((m) => m.from === 12 && m.to === 6), `[aspect: nolegal] [needs: F03 F45] ${seenMarker("I'd rolled a 6 and a 5, and my pieces on 12 can go to 6")} ${leavesOut(only, "12 to 6 with the 6")}`).toBe(true);
  const hints = page.getByTestId("hint");
  await playerClickUntilShown(page.locator('[data-testid="checker"][data-color="white"][data-loc="12"]').last(), hints);
  await expect(hints.first(), `[aspect: nohints] [needs: REQ-HINT/hint F03 F60 F59] ${seenMarker("I clicked the top piece of the stack")}`).toBeVisible();
  await playTheHint(page, hints.first(), "[needs: F45 F59]");
  await page.waitForTimeout(4000);
  const waiting = await readState(page);
  expect(
    waiting.turn === "white" && waiting.phase === "move",
    `[brief] ${seenMarker("I'd rolled 6 and 5, played the 6, and the 5 had no move")} with the 6 played and no move for the 5, the turn went on by itself: turn ${waiting.turn}, phase ${waiting.phase}`,
  ).toBe(true);
});

test("[F48] REQ-TURN — a no-move roll passes by itself", async ({ page }) => {
  // The operator, 2026-10-17: "if no dice can be played, dim them, pause for 1
  // second. then progress to the next players turn." The dimmed dice are how
  // the player sees why they could not move; the pause is the moment to take it
  // in. Judged on screen: the same 6-5 is rolled once where it plays (the dice
  // as they look live) and once where it cannot (white's whole stack on 12,
  // black holding 6 and 7: neither 12->6 nor 12->7, off the bar), and the
  // no-move dice must be visibly fainter than the live ones — dimmed or greyed,
  // whatever colours the dice use. Then the turn holds about a second and
  // passes to the computer with no End Turn click.
  test.setTimeout(60_000);
  await openApp(page);
  const shownDice = async () =>
    page.getByTestId("die").evaluateAll((els) =>
      els
        .filter((el) => (el as HTMLElement).checkVisibility())
        .map((el) => {
          const r = el.getBoundingClientRect();
          return { x: r.x, y: r.y, width: r.width, height: r.height };
        }),
    );

  // The live 6-5: the opening layout, where both numbers play.
  await setupState(page, {
    points: startingPoints(),
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [6, 5] });
  await rollAndCheck(page, [6, 5], () => page.getByTestId("rollBtn").click());
  await expect.poll(async () => (await shownDice()).length, `[aspect: nodice] [needs: REQ-RENDER/die F39] ${seenMarker("I'd rolled a 6 and 5")}`).toBe(2);
  await page.waitForTimeout(1_000);
  // Left to right, so each no-move die is judged against the same die of the live roll
  // (class C02, 2026-12-01: see the dim judgment below).
  const byX = <T extends { x: number }>(boxes: T[]): T[] => [...boxes].sort((a, b) => a.x - b.x);
  const liveBoxes = byX(await shownDice());
  const liveBackdrop = await diceBackdropBox(page);
  const live = (await sampleBoxContrast(page, liveBoxes)) as number[];
  const liveStandout = (await sampleBoxStandout(page, liveBoxes, liveBackdrop)) as number[];

  // The no-move 6-5.
  const points = emptyPoints();
  points[12] = 15;
  points[6] = -2;
  points[7] = -2;
  points[24] = -11;
  await setupState(page, {
    points,
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  const before = await readState(page);
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [6, 5] });
  // The clock starts at the press (open issue O-006, 2026-12-01) and is watched by
  // its own in-page timer, never the settle loop below: that loop's first read is
  // preceded by a screenshot (diceAppearance), which is slow enough that a turn read
  // after it lands ~1 s late and a 0.3 s hold (matrix f48pause, short-hold row)
  // escapes the pause check. The watch polls /api/state from inside the page every
  // 50 ms on the page's own clock from the press — the same `turn` the rest of the
  // check reads — and records the first performance.now() it sees the turn leave
  // white, so it keeps running while the settle loop takes its screenshots.
  await rollAndCheck(page, [6, 5], async () => {
    await page.evaluate(() => {
      const started = performance.now();
      let changed: number | null = null;
      let busy = false;
      let stopped = false;
      const tick = async () => {
        if (busy || stopped) return;
        busy = true;
        try {
          const res = await fetch("/api/state", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: "{}",
          });
          const state = (await res.json()) as { turn?: string };
          if (changed === null && state && state.turn !== "white") changed = performance.now();
        } catch {
          // A poll that missed is not the turn passing; keep watching.
        }
        busy = false;
      };
      void tick();
      const iv = window.setInterval(() => void tick(), 50);
      (window as any).__f48TurnWatch = {
        elapsed: () => (changed === null ? null : changed - started),
        stop: () => {
          stopped = true;
          window.clearInterval(iv);
        },
      };
    });
    return page.getByTestId("rollBtn").click();
  });
  const rolledAt = Date.now();

  // The dice stay up, dimmed, inside the second the turn must hold. A roll
  // animates before it settles (run 1793559891 round 2: the dice faded in for
  // ~0.6 s, then sat at opacity 0.3 — a single read at 0.5 s caught the fade-in
  // and told a player "they don't dim" about dice that did). A fade-in is not a
  // dim either, so judge the dice once they have settled — the same picture
  // twice in a row — while the turn is still white, within 1.5 s of the roll.
  await page.waitForTimeout(300);
  // The spec gives the dice no time to come up in: a page that shows them half a second
  // after the press was told they had left the screen (own-way page, 12-25).
  let dead = await shownDice();
  while (dead.length === 0 && Date.now() - rolledAt < 1_500) {
    await page.waitForTimeout(50);
    dead = await shownDice();
  }
  expect(dead.length, "[aspect: dim] [needs: REQ-RENDER/die F39 F03 F45] no dice were on the screen in the second and a half after a roll with no move").toBeGreaterThan(0);
  let look = await diceAppearance(page);
  while (Date.now() - rolledAt < 1_500) {
    await page.waitForTimeout(100);
    const seen = await readState(page);
    if ((await shownDice()).length === 0 || seen.turn !== "white") break;
    const now = await diceAppearance(page);
    if (look.pixels !== null && now.pixels !== null && look.boxes === now.boxes && look.pixels.equals(now.pixels)) break;
    look = now;
  }
  // Each die against ITS OWN look in the live roll (class C02, 2026-12-01): against the
  // faintest live die, a build that draws a roll's dice in their owners' colours (the
  // computer's die dark on a dark panel, 0.13) was told its no-move dice "stand out
  // 0.28 against 0.13" after dimming them correctly (matrix dimref, owner-colours row).
  const settled = byX(await shownDice());
  const deadBackdrop = await diceBackdropBox(page);
  const deadLook = settled.length ? ((await sampleBoxContrast(page, settled)) as number[]) : [];
  const deadStandout = settled.length ? ((await sampleBoxStandout(page, settled, deadBackdrop)) as number[]) : [];
  // A die is fainter when it stands out less from what is behind it OR its face
  // and number draw closer together; either measure establishes the fade, so a
  // die that really faded cannot be judged "not faded" by the other alone.
  const spreadRatio = (i: number) => deadLook[i] / Math.max(live[i] ?? live[live.length - 1] ?? 1, 1e-6);
  const standoutRatio = (i: number) => {
    const d = deadStandout[i];
    const l = liveStandout[i] ?? liveStandout[liveStandout.length - 1];
    if (d == null || l == null) return 1; // standout unreadable → not faded by it
    return d / Math.max(l, 1e-6);
  };
  const faded = (i: number) => spreadRatio(i) <= 0.8 || standoutRatio(i) <= 0.8;
  const dimmed = deadLook.length > 0 && deadLook.every((_, i) => faded(i));
  expect(
    dimmed,
    `[aspect: dim] [needs: F03 F45] after a roll with no move the dice still show at ${deadLook.map((_, i) => `${Math.round(100 * Math.min(spreadRatio(i), standoutRatio(i)))}%`).join(" and ") || "no readable"} of their usual strength`,
  ).toBe(true);

  // It passes by itself: without touching End Turn, the computer's turn
  // happens — black shows in a poll, or the computer's pieces have moved, or
  // the turn is back to white for a new roll (a server that plays the whole
  // computer turn in one request never shows black; F47, run 1792224699).
  // Asked BEFORE the pause: a turn that never passes has no pause to measure, and with the
  // pause asked first it passed that step by default — run 1798127108, told "the turn passes
  // straight away", stopped passing it at all and would have heard "That fixed it".
  const blackAt = (s: ApiState): string =>
    JSON.stringify([s.points.map((n) => Math.min(n, 0)), s.bar.black, s.off.black]);
  let passed = false;
  await expect
    .poll(
      async () => {
        const s = await readState(page);
        if (s.turn === "black" || blackAt(s) !== blackAt(before) || (s.turn === "white" && s.phase === "roll")) {
          passed = true;
        }
        return passed;
      },
      { message: "[aspect: nopass] [needs: F03 F45] the no-move turn never passed to the computer by itself", timeout: 6000 },
    )
    .toBe(true);

  // And it held for about a second first: judged on the first moment the watch saw the turn
  // leave the player, against the press. A pass first seen 0.9 s or more after the
  // press is not called early — the check cannot say it was. The watch ran its own
  // 50 ms poll from the press while the settle loop took its screenshots, so a
  // 0.3 s hold (matrix f48pause, short-hold row) is seen for what it is.
  const pauseElapsed = await page.evaluate<number | null>(() => {
    const watch = (window as any).__f48TurnWatch;
    if (!watch) return null;
    const elapsed = watch.elapsed();
    watch.stop();
    return elapsed;
  });
  expect(
    pauseElapsed === null || pauseElapsed >= 900,
    "[aspect: pause] [needs: F03 F45] the turn passed before a second had gone by",
  ).toBe(true);

  // And the computer's turn that follows finishes: the turn comes back to white
  // for a new roll, the computer offers a double, or the game ends. "Black shows"
  // above is the hand-over, not the turn: run 1795234131 (a2) passed its no-move
  // roll and the computer then sat on "rolling…" for good — a freeze a player
  // meets — while this check passed and stage 12 told End Turn faults instead.
  const finished = await expect
    .poll(
      async () => {
        const s = await readState(page);
        return (s.turn === "white" && s.phase === "roll") || s.phase === "doubleOffered" || !!s.winner;
      },
      { timeout: 15_000 },
    )
    .toBe(true)
    .then(
      () => true,
      () => false,
    );
  expect(finished, "[aspect: stuck] [needs: F03 F45] after the no-move roll passed, the computer's turn never finished").toBe(true);
});

// [F93] REQ-PACING — the dice land and stay still after a roll. The operator,
// 2026-11-12: "enforce a brief pause after the roll 1 second delay before any
// subsequent action … so that we eliminate the spam and ensure that the
// benchmarked product produced is legible to a human observing it." A build
// that redrew its dice with their rolling animation every 200 ms kept them
// tumbling from the roll until the first move (run 1794159080's last build,
// played in a browser), and a game that moves on by itself the moment the dice
// land is one a player can't follow. The computer's turn (F62), the opening
// (F88) and a roll with no move (F48) are timed on their own; this is the
// player's ordinary roll. Read from the screen — the dice's own boxes and
// pixels, and where the player's pieces are tagged — never from animation
// events: the dice may roll in any way, once, and then must sit still.
test("[F93] REQ-PACING — the dice land and stay still after a roll", async ({ page }) => {
  test.setTimeout(60_000);
  await openApp(page);
  await setupState(page, {
    points: startingPoints(),
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await waitForBoardSettled(page).catch(() => undefined);

  const look = () =>
    page.evaluate(() => {
      const dice = [...document.querySelectorAll('[data-testid="die"]')]
        .filter((el) => (el as HTMLElement).checkVisibility())
        .map((el) => el.getBoundingClientRect())
        .filter((r) => r.width > 2 && r.height > 2);
      const pieces = [...document.querySelectorAll('[data-testid="checker"][data-color="white"]')]
        .map((el) => (el as HTMLElement).dataset.loc ?? "")
        .sort()
        .join("|");
      if (dice.length === 0) return { boxes: "", clip: null, pieces };
      const pad = 4;
      const x = Math.max(0, Math.min(...dice.map((r) => r.x)) - pad);
      const y = Math.max(0, Math.min(...dice.map((r) => r.y)) - pad);
      const right = Math.min(innerWidth, Math.max(...dice.map((r) => r.right)) + pad);
      const bottom = Math.min(innerHeight, Math.max(...dice.map((r) => r.bottom)) + pad);
      const boxes = dice.map((r) => `${Math.round(r.x)},${Math.round(r.y)},${Math.round(r.width)},${Math.round(r.height)}`).join("|");
      return { boxes, clip: { x, y, width: Math.max(1, right - x), height: Math.max(1, bottom - y) }, pieces };
    });

  const beforeRoll = (await look()).pieces;
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [6, 5] });
  await rollAndCheck(page, [6, 5], () => page.getByTestId("rollBtn").click());
  const rolledAt = Date.now();
  await page.mouse.move(1, 1);

  // Three seconds of the dice and the player's pieces as drawn, about ten
  // times a second.
  const samples: { t: number; boxes: string; pixels: Buffer | null; pieces: string }[] = [];
  while (Date.now() - rolledAt < 3_000) {
    const now = await look();
    const pixels = now.clip ? await page.screenshot({ clip: now.clip, animations: "allow" }).catch(() => null) : null;
    samples.push({ t: Date.now() - rolledAt, boxes: now.boxes, pixels, pieces: now.pieces });
    await page.waitForTimeout(80);
  }

  expect(
    samples.some((s) => s.boxes !== ""),
    `[aspect: nodice] [needs: REQ-RENDER/die F39] ${seenMarker("none came up")} no dice showed after the roll`,
  ).toBe(true);
  const movedAt = samples.find((s) => s.t < 1_000 && s.pieces !== beforeRoll)?.t;
  expect(
    movedAt === undefined,
    `[aspect: moved] the player's pieces moved by themselves ${movedAt ?? 0} ms after the roll`,
  ).toBe(true);

  // The longest spell in which the dice kept the same boxes and the same pixels.
  let still = 0;
  for (let i = 0; i < samples.length; ) {
    let j = i;
    const same = (a: (typeof samples)[number], b: (typeof samples)[number]) =>
      a.boxes !== "" && a.boxes === b.boxes && a.pixels !== null && b.pixels !== null && a.pixels.equals(b.pixels);
    while (j + 1 < samples.length && same(samples[i], samples[j + 1])) j++;
    if (samples[i].boxes !== "") still = Math.max(still, samples[j].t - samples[i].t);
    i = j + 1;
  }
  expect(
    still >= 900,
    `[aspect: still] [needs: REQ-RENDER/die F39] in the 3 s after the roll the dice never held still for a second (longest ${still} ms)`,
  ).toBe(true);
  // Readable: the numbers on the dice stand out from their faces enough to be
  // read. Measured on the settled dice as their face-vs-number spread
  // (sampleBoxContrast, p99 − p1 luma). Floor calibrated from the golden's
  // plainly-readable dice (~0.87) and the barely-readable fault (~0.15):
  // 0.35 sits with margin on both sides.
  const readableBoxes = await page.getByTestId("die").evaluateAll((els) =>
    els
      .filter((el) => (el as HTMLElement).checkVisibility())
      .map((el) => {
        const r = el.getBoundingClientRect();
        return { x: r.x, y: r.y, width: r.width, height: r.height };
      }),
  );
  const READABLE_FLOOR = 0.35;
  const spreads = (await sampleBoxContrast(page, readableBoxes)) as number[];
  const readable = spreads.length > 0 && spreads.every((s) => s !== null && s >= READABLE_FLOOR);
  const fmtSpread = (xs: (number | null)[]) => xs.map((x) => (x == null ? "—" : x.toFixed(2))).join(" and ");
  expect(
    readable,
    `[aspect: readable] [needs: REQ-RENDER/die F39] the numbers on the dice are too faint to read: they stand out ${fmtSpread(spreads)} from their faces (need at least ${READABLE_FLOOR.toFixed(2)})`,
  ).toBe(true);
});

// [F94] REQ-TURN — when the computer can't move, the turn comes back to roll.
// The operator, 2026-11-13, playing run 1794560336's build: "when i had hit the AI and
// it went to the bar, it rolled dice that it couldn't move. the turn should have
// returned to me, but it didn't. and now the game is left in a frozen unplayable
// state." Its server handed the turn back with the computer's dice left for the
// player to play and no roll to make; G32 (the team's check of the same spot)
// saw only that the turn was white's and the message right. Judged as the player
// meets it: their turn played out, End Turn pressed, the computer on the bar with
// every way in held and a 6-5 it cannot use — then Roll must come back, and
// pressing it must give the player a fresh roll of their own.
test("[F94] REQ-TURN — when the computer can't move, the turn comes back to roll", async ({ page }) => {
  test.setTimeout(60_000);
  await openApp(page);
  const points = emptyPoints();
  for (let p = 1; p <= 6; p++) points[p] = 2; // white holds every way in
  points[13] = 3;
  points[12] = -5;
  points[17] = -3;
  points[19] = -6; // 14 black on the board, the 15th on the bar
  // The player's turn PLAYED, not loaded: a 2-1 rolled and played through the
  // server from the 13 (13→11→10), so the closed home board stays closed and the
  // page sees a turn with its moves in the history (a loaded finished turn with
  // none could be passed by the page itself). The computer's 6-5 is queued after
  // the player's roll has taken its own dice.
  await playRolledTurn(
    page,
    { points, bar: { white: 0, black: 1 }, off: { white: 0, black: 0 }, cube: { value: 1, owner: null }, difficulty: "easy", winner: null, message: "" },
    [2, 1],
    (move) => move.from > 6,
  );
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [6, 5] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await waitForBoardSettled(page).catch(() => undefined);
  await press(page.getByTestId("endTurnBtn"), "[aspect: noend] [needs: F47] End Turn was not available with nothing left to play");

  // The computer rolls, cannot come in, says so, and hands the turn back.
  const roll = page.getByTestId("rollBtn");
  await expect(roll, "[aspect: rollback] [needs: G39] after the computer's stuck turn Roll never came back to the player").toBeEnabled({ timeout: 10_000 });
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [2, 1] });
  await press(roll, "[aspect: rollback] [needs: G39] after the computer's stuck turn Roll never came back to the player", 10_000);
  await expect
    .poll(
      async () => {
        const s = await readState(page);
        return s.turn === "white" && JSON.stringify([...s.remainingDice].sort()) === "[1,2]";
      },
      { message: "[aspect: rollback] [needs: G39] after the computer's stuck turn Roll never came back to the player", timeout: 5_000 },
    )
    .toBe(true);
});

// [F95] REQ-BEAROFF — clicking the off tray bears the picked piece off. The operator,
// 2026-11-13, playing run 1794565288's build to the end: "when clicking on the
// final pieces moving them to the off tray, i'm not able to click in the
// rectangle that is the off tray and i have to directly click on the hint. had
// this same issue before with piece movement." F45's class: a move plays
// wherever a player clicks for it, and for bearing off that is the off tray.
// Clicked inside the tray clear of every hint, so the tray itself is judged.
test("[F95] REQ-BEAROFF — clicking the off tray bears the picked piece off", async ({ page }) => {
  test.setTimeout(60_000);
  await openApp(page);
  const points = emptyPoints();
  for (let p = 1; p <= 5; p++) points[p] = 3; // all fifteen home
  for (let p = 19; p <= 23; p++) points[p] = -3;
  await seedRolled(
    page,
    { points, bar: { white: 0, black: 0 }, off: { white: 0, black: 0 }, cube: { value: 1, owner: null }, message: "" },
    [5, 4],
  );
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await waitForBoardSettled(page).catch(() => undefined);

  const hints = page.getByTestId("hint");
  const piece = page.locator('[data-testid="checker"][data-color="white"][data-loc="5"]');
  const count = await piece.count();
  expect(count, `[aspect: nopiece] [needs: F03] ${seenMarker("point 5 was empty")} no piece on 5 to pick up`).toBeGreaterThan(0);
  await playerClickUntilShown(piece.last(), hints);
  await expect.poll(async () => hints.count(), `[aspect: nohints] [needs: REQ-HINT/hint F03 F60 G08 E03] ${seenMarker("all my pieces were home and it could bear off")}`).toBeGreaterThan(0);

  // Where the "off" hint is drawn: on the off tray, where the piece goes and
  // where a click anywhere bears it off (chunk-04-l3: "clicking any[where] in
  // the off tray bears it off, the same as its 'off' hint"). Judged from
  // 2026-11-19 (the operator left where it belongs to judgement; the reference draws
  // it in the tray), as F75 and F10 judge where a move's hint sits. No "off"
  // hint at all is the hint checks' finding, not this one; hints drawn too big or
  // on the wrong points everywhere are F75's (two of three corpus builds it fired on).
  const drawn = await readDrawnBoard(page);
  const rows = await readPointBoxes(page);
  const rowsTop = Math.min(...rows.map((p) => p.y));
  const rowsBottom = Math.max(...rows.map((p) => p.y + p.height));
  const trayFrame = { left: drawn.tray.x, right: drawn.tray.x + drawn.tray.width, top: rowsTop, bottom: rowsBottom };
  const offHintOnTray =
    drawn.tray.classification === "undrawn"
      ? null
      : await page.evaluate((tray) => {
          const off = [...document.querySelectorAll<HTMLElement>('[data-testid="hint"]')].filter(
            (el) => el.checkVisibility() && /\boff\b/i.test(el.innerText),
          );
          if (off.length === 0) return null;
          return off.every((el) => {
            const r = el.getBoundingClientRect();
            const x = r.left + r.width / 2;
            const y = r.top + r.height / 2;
            return x >= tray.left - 4 && x <= tray.right + 4 && y >= tray.top - 4 && y <= tray.bottom + 4;
          });
        }, trayFrame);
  if (offHintOnTray !== null) {
    expect(offHintOnTray, "[aspect: offhint] [needs: REQ-HINT/hint F03 F75] the bear-off hint is drawn off the off tray").toBe(true);
  }

  // A spot in the tray clear of every hint, the player's end first.
  const spot = await page.evaluate(() => {
    const tray = document.querySelector('[data-testid="off-tray"]')?.getBoundingClientRect();
    if (!tray || tray.width < 2 || tray.height < 2) return null;
    const taken = [...document.querySelectorAll('[data-testid="hint"]')]
      .filter((el) => (el as HTMLElement).checkVisibility())
      .map((el) => el.getBoundingClientRect());
    for (const fy of [0.85, 0.7, 0.55, 0.4, 0.25, 0.15]) {
      for (const fx of [0.5, 0.25, 0.75]) {
        const x = tray.x + tray.width * fx;
        const y = tray.y + tray.height * fy;
        if (!taken.some((h) => x >= h.left - 4 && x <= h.right + 4 && y >= h.top - 4 && y <= h.bottom + 4)) return { x, y };
      }
    }
    return null;
  });
  expect(spot, "[aspect: notray] [needs: REQ-RENDER/off-tray REQ-TESTID/off-tray] no part of the off tray clear of the hints to click").not.toBeNull();
  await page.mouse.click(spot!.x, spot!.y);
  await expect
    .poll(async () => (await readState(page)).off.white, {
      message: "clicking the off tray did not bear the picked piece off",
      timeout: 3_000,
    })
    .toBe(1);
});

// [F95] Bearing off is a choice. Jerry, 2026-11-27, playing run 1795660344's final
// build (it had passed every check): he rolled 6-4, bore a piece off with the 6, and
// with the 4 left could not move his pieces on the 6-point to the 2-point — the build
// offered only the bear-off from the 4-point. Played the way he played it: the 6 bears
// one piece off the 6-point, then the other piece on the 6-point must move with the 4.
test("[F95] REQ-BEAROFF — bearing off is a choice: the other pieces still move", async ({ page }) => {
  test.setTimeout(60_000);
  await openApp(page);
  const points = emptyPoints();
  points[6] = 2; // white: two on the 6-point, one on the 4-point, twelve off
  points[4] = 1;
  for (let p = 19; p <= 23; p++) points[p] = -3; // black at home, nothing on white's side
  await seedRolled(
    page,
    { points, bar: { white: 0, black: 0 }, off: { white: 12, black: 0 }, cube: { value: 1, owner: null }, message: "" },
    [6, 4],
  );
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await waitForBoardSettled(page).catch(() => undefined);

  const hints = page.getByTestId("hint");
  const onSix = page.locator('[data-testid="checker"][data-color="white"][data-loc="6"]');
  expect(await onSix.count(), `[aspect: nopiece] [needs: F03] ${seenMarker("point 6 was empty")} no piece on 6 to pick up`).toBeGreaterThan(0);
  await playerClickUntilShown(onSix.last(), hints);
  await expect.poll(async () => hints.count(), `[aspect: nohints] [needs: REQ-HINT/hint F03 F60 G08 E03] ${seenMarker("all my pieces were home and it could bear off")}`).toBeGreaterThan(0);
  let offHint: Locator | null = null;
  const hintCount = await hints.count();
  for (let i = 0; i < hintCount; i++) {
    const words = hintWords(await hints.nth(i).innerText());
    if (words.includes("off") || words.includes("6")) {
      offHint = hints.nth(i);
      break;
    }
  }
  expect(offHint, `[aspect: nooff] [needs: F03 F04 G08 E03] ${seenMarker("it was on point 6 and I had a 6 to play")} no hint bore the piece on the 6-point off with the 6`).not.toBeNull();
  await playerClick(offHint!);
  await expect
    .poll(async () => (await readState(page)).remainingDice?.length ?? -1, "[aspect: played] [needs: G08 E03] the bear-off with the 6 was not played")
    .toBe(1);
  await waitForBoardSettled(page).catch(() => undefined);

  // The 4 left: the other piece on the 6-point moves to the 2-point.
  await playerClickUntilShown(onSix.last(), hints);
  await expect
    .poll(async () => hints.count(), {
      message: `[aspect: optional] [needs: REQ-HINT/hint F03] ${seenMarker("I had a 4 left, and my piece on point 6 showed no move")} with a 4 left after bearing off with the 6, the piece on the 6-point showed no move`,
      timeout: 5_000,
    })
    .toBeGreaterThan(0);
});

// [F92] REQ-TURN — one roll per turn. The operator, 2026-11-12, playing run
// 1794488314's build: after he played his whole roll, End Turn showed "like it
// should but also the 'roll' button … when i click it, it allows me to roll
// again and play again effectively bypassing the computer's turn". The
// reference keeps Roll off and ignores a roll asked for once the dice are down.
test("[F92] REQ-TURN — one roll per turn", async ({ page }) => {
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [5, 3] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await rollAndCheck(page, [5, 3], () => clickOpeningRoll(page));
  // Play every die by clicking a hint, as a player does.
  for (let guard = 0; guard < 6; guard++) {
    const state = await readState(page);
    if (state.turn !== "white" || (state.remainingDice ?? []).length === 0 || (state.legalMoves ?? []).length === 0) break;
    const left = state.remainingDice.length;
    await revealHints(page, state.legalMoves);
    await playerClick(page.getByTestId("hint").first());
    await expect
      .poll(async () => (await readState(page)).remainingDice?.length ?? 0, {
        message: "[aspect: hintmove] [needs: F45] a click on a hint did not play the move",
        timeout: 5_000,
      })
      .toBeLessThan(left);
  }
  // The turn going on by itself is F47's, and was told here as "Roll let me roll again" of a
  // page that had ended the turn, played the computer's and stood at the next roll (run
  // 1798213932): nobody had pressed Roll. Each look before the press says which it met.
  const stillMine = (s: ApiState): boolean => s.turn === "white" && s.phase === "move";
  const wentOn = `[aspect: turnwent] [needs: F47] ${seenMarker("I'd played my whole roll")} the turn went on by itself once the roll was played out`;
  const played = await readState(page);
  if (played.remainingDice.length === 0) expect(stillMine(played), wentOn).toBe(true);
  expect(
    played.turn === "white" && (played.remainingDice ?? []).length === 0,
    "[aspect: playout] [needs: F45] the opening roll could not be played out by clicking",
  ).toBe(true);
  await waitForBoardSettled(page);
  // A roll now must change nothing: a page that rolls again shows new dice to
  // play. (No decoy is queued — a correct build never takes it, and it would be
  // left behind for the next roll.)
  const roll = page.getByTestId("rollBtn");
  const pressable = await roll.click({ trial: true, timeout: 1_000 }).then(() => true, () => false);
  expect(stillMine(await readState(page)), wentOn).toBe(true);
  if (pressable) {
    await roll.click();
    await page.waitForTimeout(1_500);
  }
  const after = await readState(page);
  const again = after.remainingDice.length > 0 ? after.remainingDice : after.dice;
  expect(
    !(pressable && after.turn === "white" && (after.remainingDice.length > 0 || (after.dice.length > 0 && JSON.stringify(after.dice) !== JSON.stringify(played.dice)))),
    `${seenMarker(`it gave me ${listInWords(again.map((n) => `a ${n}`))}`)} after the roll was played out, pressing Roll rolled again: dice ${JSON.stringify(after.dice)}, ${after.remainingDice.length} to play`,
  ).toBe(true);
  expect(stillMine(after), wentOn).toBe(true);
});

test("[F07] REQ-CUBEUI — cube UI", async ({ page }) => {
  // A double before the opening roll is refused (the cube is dead until the
  // opening is rolled), so the cube is judged on a LATER turn: the standard
  // opening position in the roll phase — F46's setup pattern — where the
  // medium AI takes an even race and the cube ends at 2 with an owner.
  await openApp(page);

  const points = emptyPoints();
  points[24] = 2;
  points[13] = 5;
  points[8] = 3;
  points[6] = 5;
  points[1] = -2;
  points[12] = -5;
  points[17] = -3;
  points[19] = -5;
  await setupState(page, {
    points,
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    cube: { value: 1, owner: null },
    difficulty: "medium",
    winner: null,
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  // A player who cannot double meets none of what follows: that is G11's
  // finding (run 1793624268 round 2 told four after-the-double lines to a page
  // whose Double button was never enabled).
  expect((await readState(page)).canDouble, "[aspect: cantdouble] [needs: G11 G35]").toBe(true);
  const doubled = await postJson<ApiState>(page, "/api/double", {});
  // A passed double ends the game with nobody taking the cube — G12's take
  // decision, as in G20 (run 1793659780 passed even doubles).
  expect(doubled.winner ?? null, "[aspect: passed] [needs: G12] the computer passed an even double").toBeNull();
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  // What the server holds after the double is told by what it puts on the
  // cube: run 1795107958 gave the doubler the cube, and this step told the
  // vague "the cube on screen didn't change to match" about a page that showed
  // the server's owner ("Your cube"); the model saw the cube change, checked
  // the screen twice and changed nothing. The page is judged against it, one fault per line: the value on
  // the cube, then who it shows owning it. One line for both told a build whose
  // cube read 2 "doesn't show the new value, or doesn't show who owns it".
  const state = await readState(page);
  // The server's own cube is G20's line: a server that refused the double
  // (run 1798020814 a9) is not "the computer took it" on screen.
  expect(state.cube.value, "[aspect: value] [needs: G12 G20] the server's cube after a taken double").toBe(2);
  // White doubled and black took: the cube is black's (the computer's).
  expect(state.cube.owner, "[aspect: cubetake] [needs: G12 G20] the server's cube owner after a taken double").toBe("black");
  await expect(page.getByTestId("cubeVal"), "[aspect: value] after a taken double the cube does not read 2").toHaveText(showsNumber(2));
  // The owner is read once it has had the moment the value had to settle (step 4
  // meter audit, 2026-11-24: read once, right after the value, a build that
  // draws the owner a frame later would be told its owner is wrong).
  const owner = async () => (await page.getByTestId("cubeOwner").innerText().catch(() => "")).trim().toLowerCase();
  let ownerLabel = await owner();
  for (let i = 0; i < 15 && !/ai|black|opponent|computer/.test(ownerLabel); i++) {
    await page.waitForTimeout(200);
    ownerLabel = await owner();
  }
  expect(ownerLabel, `[aspect: owner] ${seenMarker(ownerLabel ? `it says "${ownerLabel}"` : "there's nothing there")} after a taken double the cube shows its owner as "${ownerLabel}", not the computer`).toMatch(
    /ai|black|opponent|computer/,
  );
});

test("[F46] REQ-DOUBLE-DECLINE — the decline pop-up says you won", async ({ page }) => {
  // Judged on screen, as a player meets it: the double goes through the button
  // so the page's own handler shows the pop-up — posting /api/double directly
  // would bypass the modal this gate reads. One white checker a roll from home
  // and all fifteen black on the bar put the AI's win probability far below
  // every difficulty's take point, so the decline (and its announcement) is
  // deterministic.
  await openApp(page);
  const points = emptyPoints();
  points[1] = 1;
  await setupState(page, {
    points,
    bar: { white: 0, black: 15 },
    off: { white: 14, black: 0 },
    turn: "white",
    phase: "roll", // the client may only double in the roll phase
    cube: { value: 1, owner: null },
    difficulty: "medium",
    winner: null,
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  // A player who cannot double meets none of what follows: that is G11's
  // finding (run 1793624268 round 2 told four after-the-double lines to a page
  // whose Double button was never enabled).
  await expect(page.getByTestId("doubleBtn"), "[aspect: cantdouble] [needs: G11 G35]").toBeEnabled();
  await page.getByTestId("doubleBtn").click();
  // Judged once the computer has actually dropped: a computer that takes a
  // double it should pass is G12's finding (on G22's estimate), not the
  // drop's wording (run 1793628483: it took when hopeless, and was told the
  // drop pop-up and the drop message were wrong).
  // Who won is its own finding (run 1795614488 L3, 2026-11-25): a computer that
  // passed and then gave the game to itself ("AI wins.") was told F46's title
  // line and F50's "the message goes into its working" — neither what happened.
  let winner: string | null = null;
  await expect
    .poll(async () => (winner = (await readState(page)).winner ?? null), { message: "[aspect: playedon] [needs: G12 G22]", timeout: 5_000 })
    .not.toBeNull();
  expect(winner, "[aspect: winner] the computer turned down the player's double and the game gave the win to the computer").toBe("white");
  await expectPopupShown(page, "[aspect: nopopup] [needs: P103] the computer passed the double and no pop-up came up");
  await expect(page.getByTestId("modalTitle"), "[needs: P103] [needs: F07]").toContainText(/win/i);
});

// The internal math a double or take message must never show the player: a win
// chance, pip counts, a take point, a doubling window, an estimate, a
// percentage. The AI works all of it out; the person at the screen gets a plain
// sentence. Shared by F49 (the offer) and F50 (the answer).
const REASONING_ARTIFACTS = /(winning chance|win probability|pips?|take point|doubling window|estimates?|%)/i;

// Where a double is put to the player and answered. The build prompt names a
// pop-up only for the end of the game; a double offer, and the computer's answer
// to the player's double, may show in the message area the prompt names or in
// any pop-up, and the player answers with whatever buttons the page gives them.
// Run 1790661859's reference showed both in its end-of-game pop-up, and the
// first cut of these checks demanded that pop-up and its wording.
const TAKE = /\baccept|\btake\b(?!\s*back)/i;
const PASS = /\bdecline|\bpass\b|\bdrop\b|\brefuse|\breject/i;

async function shownDoubleText(page: Page): Promise<string> {
  const message = await page.getByTestId("message").innerText().catch(() => "");
  const overlay = page.getByTestId("modalOverlay");
  const popup = (await overlay.isVisible().catch(() => false)) ? await overlay.innerText().catch(() => "") : "";
  return `${message} ${popup} ${await answerPanelText(page)}`.replace(/\s+/g, " ").trim();
}

function answerButton(page: Page, name: RegExp): Locator {
  return page.getByRole("button", { name }).filter({ visible: true }).first();
}

// The words beside the two answer buttons, wherever the page puts them: the build prompt
// names no place for the offer, so a panel of the page's own says it as well as the message
// line or the pop-up does. The nearest box that holds both buttons, without the buttons'
// own words; none when that box is the whole page.
async function answerPanelText(page: Page): Promise<string> {
  const take = answerButton(page, TAKE);
  if (!(await take.isVisible().catch(() => false))) return "";
  return take
    .evaluate((button, pass) => {
      const says = new RegExp(pass.source, pass.flags);
      for (let box = button.parentElement; box && box !== document.body; box = box.parentElement) {
        const buttons = [...box.querySelectorAll("button, [role=button]")];
        if (!buttons.some((b) => b !== button && says.test(b.textContent ?? ""))) continue;
        if (box.querySelector('[data-testid="rollBtn"], [data-testid="board"]')) return "";
        let words = (box as HTMLElement).innerText;
        for (const b of buttons) words = words.replace((b as HTMLElement).innerText, " ");
        return words;
      }
      return "";
    }, { source: PASS.source, flags: PASS.flags })
    .catch(() => "");
}

// The buttons there are to answer an offer with, by the words they read.
async function answersInWords(page: Page): Promise<string> {
  const others = (await page.getByRole("button").filter({ visible: true }).allInnerTexts().catch(() => []))
    .map((t) => t.replace(/\s+/g, " ").trim().slice(0, 30))
    .filter((t) => t && !/^(roll|double|undo|end\s*turn|new\s*game|fast\s*-?\s*forward|pause)/i.test(t));
  if (others.length === 0) return "no buttons came up";
  const read = listInWords(others.map((t) => '"' + t + '"'));
  return others.length > 1 ? `the buttons there read ${read}` : `the only button there reads ${read}`;
}

// The race the hard computer doubles on. The prompt fixes the offer window, not the win-chance
// formula, so where the window opens is the build's own: 17 pips ahead for ours, 76 for run
// 1798355261's, and one fixed race is inside it for some formulas and outside for others (run
// 1793645251 held on ours and was told its offer never showed; run 1793751254 doubled from about
// 50). The page's checks can only ask the server, so they walk the leads of lib/cube-parts.ts, each
// half as far again as the one before, through End Turn and the build's own computer turn: the
// first one it offers on, or with "middle" the middle one, which a check needs that plays a turn of
// white's before the offer. When none draws one, every third lead there is, before a word is said.
// Each race's turn is played (seedRolled + rollPlayedOut), never loaded: for a check that needs that
// finished turn to stay the player's.
async function offerRace(
  page: Page,
  pick: "first" | "middle" = "first",
  played: number[],
): Promise<{ points: number[]; off: { white: number; black: number }; offered: boolean }> {
  const pipsPlayed = played.reduce((sum, die) => sum + die, 0);
  // The turns below are played for both sides behind the page. One that reads the game again by itself
  // would play them too, as run 1798364976's did in games of ours: it can only read meanwhile.
  const onlyRead = async (route: Route) => {
    const ask = route.request();
    if (ask.method() === "GET" || new URL(ask.url()).pathname.replace(/\/$/, "") === "/api/state") await route.continue();
  };
  await page.route("**/api/**", onlyRead);
  const offering: Race[] = [];
  for (const leads of [LEADS, EVERY_LEAD]) {
    for (const lead of leads) {
      const race = raceAt(Math.min(FURTHEST, lead + pipsPlayed));
      await postJson(page, "/api/new", {});
      // A race the played roll finishes is no race for the check: skipped, never a finding.
      await seedRolled(page, { points: race.points, bar: race.bar, off: race.off, cube: { value: 1, owner: null }, difficulty: "hard", winner: null, message: "" }, played);
      if (!turnStillPlayers(await rollPlayedOut(page))) continue;
      let state: any = await postJson(page, "/api/endturn", {});
      for (let guard = 0; guard < 12 && state?.turn === "black" && state?.phase !== "doubleOffered" && !state?.winner; guard++) {
        state = await postJson(page, "/api/ai", {});
      }
      if (state?.phase === "doubleOffered") {
        offering.push(race);
        if (pick === "first") break;
      }
    }
    if (offering.length) break;
  }
  // A server remembers it has offered this game; the check starts clean.
  await postJson(page, "/api/new", {});
  await page.unroute("**/api/**", onlyRead);
  await openApp(page);
  const race = offering[Math.floor((offering.length - 1) / 2)] ?? raceAt(LEADS[Math.floor(LEADS.length / 2)]!);
  return { points: race.points, off: race.off, offered: offering.length > 0 };
}

test("[F49] REQ-DOUBLE-OFFER — the doubling message reads like a person", async ({ page }) => {
  // A race black leads by 31 pips without dominating, so the hard AI's offer is
  // deterministic. It reaches the screen through the page's own handler when End
  // Turn hands the turn over — posting /api/ai directly would bypass the pop-up
  // this gate reads. The off trays pad both sides to fifteen checkers, the
  // count the golden client draws (F05's comment); borne-off checkers add no
  // pips, so the AI's decision is the same as the bare points give.
  test.setTimeout(90_000);
  await openApp(page);
  const { points, off, offered: anyOffer } = await offerRace(page, "first", [2, 1]);
  // No rung of the ladder drew an offer from the build's own server: there is
  // no offer for the screen to show. Run 1794873096's computer never doubled
  // until a game had been finished on the server, so a player's first game
  // never saw one — and was told the offer "never shows up on screen".
  expect(anyOffer, "[aspect: never] [needs: G12 G24 G35] far behind in a race, the computer never offered to double").toBe(true);
  await playRolledTurn(page, { points, bar: { white: 0, black: 0 }, off, cube: { value: 1, owner: null }, difficulty: "hard", winner: null, message: "" }, [2, 1]);
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await press(page.getByTestId("endTurnBtn"), "[aspect: noend] [needs: F47] End Turn was not available with nothing left to play");

  const said = await expect
    .poll(async () => /double|offer/i.test(await shownDoubleText(page)), { timeout: 10_000 })
    .toBe(true)
    .then(() => true, () => false);
  // No words and no buttons is an offer that never came, one complaint with every check that
  // waits for one; buttons with nothing said is this check's own.
  const asked = await answerButton(page, TAKE).isVisible().catch(() => false);
  expect(said || asked, "[aspect: nooffer] [needs: P103] [needs: G12 G24] nothing on screen said the computer was doubling, and there was nothing to answer it with").toBe(true);
  expect(said, "[aspect: shown] [needs: P103] [needs: G12 G24] buttons to answer an offer came up, and nothing on screen said the computer was doubling").toBe(true);
  const offered = await shownDoubleText(page);
  expect(
    offered,
    `[aspect: working] [needs: P103] [needs: G12] ${seenMarker(quotedAround(offered, REASONING_ARTIFACTS))} the double offer showed internal math: "${offered}"`,
  ).not.toMatch(REASONING_ARTIFACTS);

  // The two buttons that answer it, by the words the build prompt gives them:
  // Accept (or Take) and Decline (or Pass). The reload and Fast Forward checks
  // answer with the same buttons and wait on this one for their names.
  // Told by what is there instead: "the buttons don't read Accept" was about to be said of a
  // page that had drawn no buttons at all (run 1798223686).
  const canTake = await expect(answerButton(page, TAKE)).toBeVisible().then(() => true, () => false);
  const canPass = await expect(answerButton(page, PASS)).toBeVisible().then(() => true, () => false);
  const there = await answersInWords(page);
  expect(canTake && canPass, `[aspect: answer] ${seenMarker(there)} the offer has no button reading Accept or Take, or none reading Decline or Pass: ${there}`).toBe(true);
});

test("[F90] REQ-DOUBLE-ACCEPT-PLAYS-ON — taking the computer's double, the game plays on", async ({ page }) => {
  // The operator, 2026-11-02, playing run 1793615343's build: "if the ai doubles and i
  // accept the game is left in a broken frozen state". Its server answered the
  // take with the computer to move and no dice, leaving the roll to the page,
  // which never made it. Reached as a player meets it: a turn played through
  // the page, End Turn, the offer through the page's own computer turn — a page
  // loaded straight into the offer restarts its loop on load and plays on, and
  // that build offered only once moves had been made. The computer leads a
  // race the build itself doubles on (offerRace), from the middle of its
  // offering rungs so white's 2-1 leaves it inside.
  test.setTimeout(150_000);
  await openApp(page);
  const { points, off } = await offerRace(page, "middle", [2, 1]);
  await setupState(page, {
    points,
    bar: { white: 0, black: 0 },
    off,
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
    cube: { value: 1, owner: null },
    difficulty: "hard",
    winner: null,
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [2, 1] });
  await rollAndCheck(page, [2, 1], () => page.getByTestId("rollBtn").click());
  const hints = page.getByTestId("hint");
  for (let i = 0; i < 2; i++) {
    if ((await readState(page)).turnOver) break;
    expect(await pickUpAPiece(page, hints), `[aspect: nohints] [needs: F03 F45] ${seenMarker("I clicked every piece that had a move")}`).toBe(true);
    await playerClick(hints.first());
    await page.waitForTimeout(600);
  }
  await expect.poll(async () => (await readState(page)).turnOver, { message: `[aspect: turnheld] [needs: F47 F45] ${seenMarker("I'd played both numbers")}` }).toBe(true);
  await press(page.getByTestId("endTurnBtn"), "[aspect: noend] [needs: F47] End Turn was not available with nothing left to play");
  await expect
    // An offer that never comes is the computer's doubling window (G12), as in
    // G24: run 1793638605's build raised it to 85%, never doubled here, and was
    // told the game froze after the player accepted.
    // And it is reached through a turn of the player's own: on a page that ends that turn by
    // itself (F47's), two End Turns and two computer's turns run at once and the offer is
    // passed by (run 1798223686).
    .poll(async () => (await readState(page)).phase, { message: "[aspect: nooffer] [needs: G12 G24 F47]", timeout: 10_000 })
    .toBe("doubleOffered");
  const take = answerButton(page, TAKE);
  await expect(take, "[aspect: nooffer] [needs: G12 G24 F47 F49]").toBeVisible();
  await playerClick(take);
  // Answered, the offer's pop-up goes. Run 1795290402 (a2): its Accept sent the
  // answer and left the pop-up over the game (closed only by New Game or a click
  // on the backdrop); no check looked, and F67 met it as a Fast Forward button it
  // could not reach.
  await expect(
    page.getByTestId("modalOverlay"),
    "[aspect: stays] after the computer's double was taken its pop-up stayed on screen",
  ).toBeHidden({ timeout: 3_000 });
  // The computer, having been taken, plays its turn and hands it back.
  const movedOn = await expect
    .poll(
      async () => {
        const s = await readState(page);
        return s.winner != null || (s.turn === "white" && s.phase !== "doubleOffered");
      },
      { timeout: 20_000 },
    )
    .toBe(true)
    .then(() => true, () => false);
  // Told by where the game stands: "a broken frozen state" alone never said whether the answer
  // was lost, the computer didn't roll, or it rolled and didn't move.
  const stands = movedOn ? "" : standsInWords(await readState(page));
  expect(movedOn, `${seenMarker(stands)} after the computer's double was taken the game never moved on: ${stands}`).toBe(true);
});

test("[F50] REQ-DOUBLE-ANSWER — the computer's answer to a double is plain", async ({ page }) => {
  // Two answers, both deterministic and both read on screen — the pop-up and
  // the message bar, where the player meets them. From an even position the
  // medium AI takes; from F46's far-ahead position it passes. A double before
  // the opening roll is refused, so the even position is a LATER turn set up
  // in the roll phase (F07's fix), never a fresh game.
  await openApp(page);
  const evenPoints = emptyPoints();
  evenPoints[24] = 2;
  evenPoints[13] = 5;
  evenPoints[8] = 3;
  evenPoints[6] = 5;
  evenPoints[1] = -2;
  evenPoints[12] = -5;
  evenPoints[17] = -3;
  evenPoints[19] = -5;
  await setupState(page, {
    points: evenPoints,
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    cube: { value: 1, owner: null },
    difficulty: "medium",
    winner: null,
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await expect(page.getByTestId("doubleBtn"), "[aspect: cantdouble] [needs: G11 G35]").toBeEnabled();
  await page.getByTestId("doubleBtn").click();
  // Read what the page said first, then ask whether the game carries on, then
  // judge the words: a frozen page used to be told as wording, or not at all
  // (WO-LI-HIDDEN-FREEZE-SWEEP).
  const sawTake = await expect
    .poll(async () => TAKE.test(await shownDoubleText(page)), { timeout: 10_000 })
    .toBe(true)
    .then(() => true, () => false);
  const accepted = await shownDoubleText(page);
  // The game carries on after the computer takes: dismiss whatever the page put
  // up, as a player does, and press Roll. Only once the take has happened (the
  // cube moved to 2): no take is the cube's own finding.
  const took = (await readState(page)).cube.value === 2;
  if (took) {
    const answer = page.locator('[data-testid="modalBtns"] button:visible');
    if ((await answer.count()) > 0) await playerClick(answer.first());
    // Roll comes back, or the game froze (run 1794568362: after the take it
    // left the player in the move phase with nothing to play, and the click
    // waited out the test — told as the answer's wording).
    await expect(
      page.getByTestId("rollBtn"),
      "[aspect: frozen] after the computer took the double, Roll never came back",
    ).toBeEnabled({ timeout: 10_000 });
    await postJson<ApiState>(page, "/api/debug/roll", { dice: [3, 1] });
    await rollAndCheck(page, [3, 1], () => page.getByTestId("rollBtn").click());
  }
  expect(sawTake, "[aspect: shown] [needs: P103] [needs: F07] nothing on screen said the computer took the double").toBe(true);
  expect(
    accepted,
    `[aspect: working] [needs: P103] [needs: F07] ${seenMarker(quotedAround(accepted, REASONING_ARTIFACTS))} the computer's answer showed internal math: "${accepted}"`,
  ).not.toMatch(REASONING_ARTIFACTS);

  // The second answer in a fresh game, as a player meets it: run 1793628483's
  // server kept an unexposed "doubled already" flag that a debug position does
  // not reset, so its Double stayed off here and the player was told the
  // computer's answer "goes into its working" — a message it never reached.
  await postJson<ApiState>(page, "/api/new", {});
  const points = emptyPoints();
  points[1] = 1;
  await setupState(page, {
    points,
    bar: { white: 0, black: 15 },
    off: { white: 14, black: 0 },
    turn: "white",
    phase: "roll",
    cube: { value: 1, owner: null },
    difficulty: "medium",
    winner: null,
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await expect(page.getByTestId("doubleBtn"), "[aspect: cantdouble] [needs: G11 G35]").toBeEnabled();
  await page.getByTestId("doubleBtn").click();
  // Judged once the computer has actually dropped: a computer that takes a
  // double it should pass is G12's finding (on G22's estimate), not the
  // drop's wording (run 1793628483: it took when hopeless, and was told the
  // drop pop-up and the drop message were wrong).
  // Who won is its own finding (run 1795614488 L3, 2026-11-25): a computer that
  // passed and then gave the game to itself ("AI wins.") was told F46's title
  // line and F50's "the message goes into its working" — neither what happened.
  let winner: string | null = null;
  await expect
    .poll(async () => (winner = (await readState(page)).winner ?? null), { message: "[aspect: playedon] [needs: G12 G22]", timeout: 5_000 })
    .not.toBeNull();
  expect(winner, "[aspect: winner] the computer turned down the player's double and the game gave the win to the computer").toBe("white");
  await expect
    .poll(async () => PASS.test(await shownDoubleText(page)), {
      message: "[aspect: passed] [needs: P103] [needs: F07] nothing on screen said the computer passed the double",
      timeout: 10_000,
    })
    .toBe(true);
  const declined = await shownDoubleText(page);
  expect(
    declined,
    `[aspect: working] [needs: P103] [needs: F07] ${seenMarker(quotedAround(declined, REASONING_ARTIFACTS))} the computer's answer showed internal math: "${declined}"`,
  ).not.toMatch(REASONING_ARTIFACTS);
});

test("[F51] REQ-ENDSCREEN — the finishing pop-up names the winner and the stake", async ({ page }) => {
  // Who won and what the game was worth is the whole of the end-of-game pop-up
  // — the running match totals have no line here. The game is ended by the
  // player's own last bear-off (F53's move): a stage-5 check reached through a
  // double would tell a doubling fault as an end-screen one.
  await bearOffTheLastPiece(page);
  await expect(page.getByTestId("modalTitle"), "[aspect: nowin] [needs: F53]").toContainText(/win/i, { timeout: 10_000 });
  const title = await page.getByTestId("modalTitle").innerText();
  const body = await page.getByTestId("modalBody").innerText();
  const message = await page.getByTestId("message").innerText();
  expect(
    `${title} ${body} ${message}`,
    `[aspect: points] ${seenMarker(`all it says is "${`${title} ${body}`.replace(/\s+/g, " ").trim().slice(0, 120)}"`)} the end pop-up never said what the game was worth: "${title}" / "${body}" / "${message}"`,
  ).toMatch(/point/i);
  expect(
    `${title} ${body} ${message}`.toLowerCase(),
    `the end pop-up showed the running match totals: "${title}" / "${body}" / "${message}"`,
  ).not.toContain("match score");
});

// The last move of a game, played the way a player plays it: seed the one white
// checker left (fourteen off + one on point 1; black: fifteen on point 24 — the
// count the golden client draws, any other total leaves the page stuck on
// "Loading…") at a legal start of turn, queue 1-6, roll it through the page,
// then pick up the checker and click the "off" hint so the 1 bears it off and
// wins. Shared by F53 (the pop-up opens) and F51 (what it says).
async function bearOffTheLastPiece(page: Page): Promise<void> {
  await openApp(page);
  const points = emptyPoints();
  points[1] = 1;
  points[24] = -15;
  await setupState(page, {
    points,
    bar: { white: 0, black: 0 },
    off: { white: 14, black: 0 },
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
    cube: { value: 1, owner: null },
    difficulty: "hard",
    message: "",
  });
  await postJson(page, "/api/debug/roll", { dice: [1, 6] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  // Roll the queued 1-6 through the page and prove the build's own roll took it
  // (ruling 3d): the dice the page shows are the queued 1-6, ascending.
  await rollAndCheck(page, [1, 6], () => page.getByTestId("rollBtn").click());

  const hints = page.getByTestId("hint");
  const picked = await pickUpAPiece(page, hints);
  expect(picked, `[aspect: nopiece] [needs: F03] ${seenMarker("it was my last one, on point 1")} the last white checker on point 1 could not be picked up`).toBe(true);

  // The bear-off hint reads "off" or the die it uses, as every hint may (the
  // prompt asks for a hint per playable die, not a word). The roll is a real 1-6
  // (C08: played, not loaded), and from point 1 EITHER die bears the piece off, so
  // a hint reading "6" is the bear-off too: 22 of 108 corpus builds labelled it so
  // and were told no hint said "off" (2026-11-27 sweep). Run 1793780359's read "1".
  const hintCount = await hints.count();
  let offHint: Locator | null = null;
  for (let i = 0; i < hintCount; i++) {
    const words = hintWords(await hints.nth(i).innerText());
    if (words.includes("off") || words.includes("1") || words.includes("6")) {
      offHint = hints.nth(i);
      break;
    }
  }
  expect(offHint, `[aspect: nooff] [needs: F03] [needs: F04] ${seenMarker("it was my last one, on point 1")} no hint said "off" for the bear-off`).not.toBeNull();
  await playerClick(offHint!);
}

// ── F102: the finishing pop-up is one box ─────────────────────────────────────
// The finished game of run 1798263148 showed its title, its words and its button in three boxes of
// their own, side by side and off the middle, and passed: nothing looked at the pop-up's shape. The
// spec says it since 12-25 (chunk-04-l3), with the 40 px the middle may be off.
test("[F102] REQ-ENDSCREEN-SHAPE — the finishing banner is a single centred panel", async ({ page }) => {
  await bearOffTheLastPiece(page);
  await expectPopupShown(page, "[aspect: nowin] [needs: F53] no pop-up came up after the last bear-off", 10_000);
  await page.waitForTimeout(700); // its entrance, if it has one
  const seen = await page.evaluate(() => {
    const at = (name: string) => document.querySelector<HTMLElement>(`[data-testid="${name}"]`);
    const around = (rects: DOMRect[]) => {
      const all = rects.filter((r) => r.width > 0 && r.height > 0);
      if (!all.length) return null;
      const x = Math.min(...all.map((r) => r.left)), y = Math.min(...all.map((r) => r.top));
      return { x, y, width: Math.max(...all.map((r) => r.right)) - x, height: Math.max(...all.map((r) => r.bottom)) - y };
    };
    const words = (el: HTMLElement | null) => {
      if (!el) return null;
      const range = document.createRange();
      range.selectNodeContents(el);
      return around([...range.getClientRects()]);
    };
    return {
      title: words(at("modalTitle")),
      words: words(at("modalBody")),
      button: around([...(at("modalOverlay")?.querySelectorAll("button, [role=button], a") ?? [])].map((b) => b.getBoundingClientRect())),
      page: { width: window.innerWidth, height: window.innerHeight },
    };
  });
  type Box = { x: number; y: number; width: number; height: number };
  const parts = ([["its title", seen.title], ["its words", seen.words], ["its button", seen.button]] as [string, Box | null][]).filter((p): p is [string, Box] => p[1] !== null);
  // Its title is F53's to miss, and its points F51's: a title that says it all needs no words under it.
  expect(seen.title, "[aspect: nowin] [needs: F53] the pop-up has no title").not.toBeNull();
  // Qwen 4's finished game (run 1798364976) ended on two lines of words with nothing to press.
  expect(seen.button, "[aspect: button] the finishing pop-up has no button in it").not.toBeNull();
  const faults: string[] = [];
  const beside = parts.slice(1).filter(([, b], i) => b.y < parts[i]![1].y + parts[i]![1].height - 4);
  if (beside.length) faults.push("its title, its words and its button don't stand one under another");
  // One box: between two of its parts there is what is painted behind them. Row by row, as a thin
  // line between them, a band behind the title or a shade that runs down the box are all one box.
  else {
    const beyond = (b: Box) => ({ x: b.x - 6, y: b.y, width: 5, height: b.height });
    const behind = (await sampleBoxMedianColour(page, parts.map(([, b]) => beyond(b)))) as number[][];
    for (let i = 1; i < parts.length && !faults.length; i++) {
      const a = parts[i - 1]![1], b = parts[i]![1], from = Math.max(a.x, b.x), top = a.y + a.height;
      const width = Math.max(4, Math.min(a.x + a.width, b.x + b.width) - from);
      const rows = Array.from({ length: Math.max(0, Math.floor((b.y - top) / 2)) }, (_, n) => ({ x: from, y: top + 2 * n, width, height: 2 }));
      const colours = (await sampleBoxMedianColour(page, rows)) as number[][];
      const other = colours.map((c) => c.some((v, k) => v < Math.min(behind[i - 1]![k]!, behind[i]![k]!) - 8 || v > Math.max(behind[i - 1]![k]!, behind[i]![k]!) + 8));
      if (other.some((o, n) => o && other[n + 1])) faults.push("its title, its words and its button stand in boxes of their own");
    }
  }
  const x = Math.min(...parts.map(([, b]) => b.x)), y = Math.min(...parts.map(([, b]) => b.y));
  const middle = { x: (x + Math.max(...parts.map(([, b]) => b.x + b.width))) / 2 - seen.page.width / 2, y: (y + Math.max(...parts.map(([, b]) => b.y + b.height))) / 2 - seen.page.height / 2 };
  const off = [
    Math.abs(middle.x) > 42 ? `${Math.abs(middle.x).toFixed(0)} px to the ${middle.x > 0 ? "right" : "left"} of the middle of the page` : "",
    Math.abs(middle.y) > 42 ? `${Math.abs(middle.y).toFixed(0)} px ${middle.y > 0 ? "below" : "above"} the middle of the page` : "",
  ].filter(Boolean);
  if (off.length) faults.push(`it sits ${off.join(" and ")}`);
  expect(faults.length, `${seenMarker(faults.join(", and "))} the finishing pop-up isn't one box in the middle: ${faults.join(", and ")}`).toBe(0);
});

test("[F53] REQ-ENDGAME — bearing off the last piece opens the win pop-up", async ({ page }) => {
  // The server answers the last bear-off with a winner, and the page's own move
  // handler must open the end-of-game pop-up on the spot — a build that shows
  // it only after End Turn, or never, fails here.
  await bearOffTheLastPiece(page);
  await expectPopupShown(page, "[aspect: popup] [needs: P103] [needs: F12] [needs: G10] no pop-up came up after the last bear-off", 10_000);
  await expect(page.getByTestId("modalTitle"), "[aspect: title] [needs: P103] [needs: F12] [needs: G10]").toContainText(/win/i);
});

test("[F08] REQ-TESTID — difficulty selector", async ({ page }) => {
  await openApp(page);

  // The dropdown a player uses: the tagged element when it is one, else the
  // <select> inside it (run 1790473524 tagged a box around its dropdown; the
  // page worked, and was told "When i change the difficulty level nothing
  // actually changes").
  const tagged = page.getByTestId("difficulty");
  const isSelect = await tagged.evaluate((el) => el.tagName === "SELECT").catch(() => false);
  const difficulty = isSelect ? tagged : tagged.locator("select").first();
  const newGameBtn = page.getByTestId("newGameBtn");
  // A player changes the difficulty only through controls they can see and
  // click: one the board is drawn over is the layout check's complaint (F38),
  // not a difficulty that doesn't change (run 1790439223 timed out clicking a
  // covered New Game and told "nothing actually changes").
  const reachable = (id: string) =>
    page.evaluate((testid) => {
      const el = document.querySelector(`[data-testid="${testid}"]`);
      if (!el) return false;
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) return false;
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return !!hit && (hit === el || el.contains(hit));
    }, id);
  expect(
    (await reachable("difficulty")) && (await reachable("newGameBtn")),
    "[aspect: covered] [needs: P501 P601] the difficulty control or New Game is covered or off screen",
  ).toBe(true);

  await difficulty.selectOption("hard");
  await newGameBtn.click();
  await expect
    .poll(async () => {
      const state = await readState(page);
      return state.difficulty;
    })
    .toBe("hard");

  // A player picks again once the new game shows. The page draws the server's
  // reply a moment after the server has it, and a choice made inside that
  // moment is set back when the reply is drawn: run 1790474431's second round
  // set its dropdown from each reply, changed difficulty every time at a
  // player's pace, and was told "nothing actually changes" when the grader
  // chose again a few milliseconds after the server had the first game.
  await page.waitForTimeout(1000);
  await difficulty.selectOption("easy");
  await newGameBtn.click();
  await expect
    .poll(async () => {
      const state = await readState(page);
      return state.difficulty;
    })
    .toBe("easy");
});

/** The level the difficulty box shows, as it reads on the page. */
async function shownLevel(box: Locator): Promise<string> {
  return box
    .evaluate((el) => {
      const s = el as HTMLSelectElement;
      return (s.selectedOptions?.[0]?.textContent ?? "").trim() || s.value || "nothing";
    })
    .catch(() => "nothing");
}

test("[F54] REQ-RELOAD — the difficulty control shows the level you're playing", async ({ page }) => {
  // A player who chose a level reads it back on the control after a reload.
  // Chosen the way a player chooses it — the difficulty control, then New
  // Game — because that is what this check's line says happened. The same
  // control read after a game started at Hard through the API is F68's (the
  // team's): run 1790778770's page kept the player's choice in the browser,
  // passed this path, and was told "I set the difficulty to Hard" of a
  // setting it never made.
  await openApp(page);
  const control = async () => {
    const tagged = page.getByTestId("difficulty");
    const isSelect = await tagged.evaluate((el) => el.tagName === "SELECT").catch(() => false);
    return isSelect ? tagged : tagged.locator("select").first();
  };
  // A control the player cannot reach — hidden, or covered by the board — is
  // F38's "isn't showing" (and New Game's own is F08's); it timed out here with
  // no message and was told as a level lost on reload, a reload this check
  // never got to (run 1793119227 round 4).
  // Each step names itself (run 1795547274 L3, 2026-11-25): a page that shuts New
  // Game on a fresh game failed the click, and the step's one aspect-less line
  // told the player "after a reload the difficulty box no longer shows Hard" —
  // of a reload this check never got to.
  const picked = await (await control())
    .selectOption("hard", { timeout: 5_000 })
    .then(() => true, () => false);
  expect(picked, "[aspect: control] [needs: P501 P601] the difficulty control could not be set to Hard").toBe(true);
  const started = await page
    .getByTestId("newGameBtn")
    .click({ timeout: 5_000 })
    .then(() => true, () => false);
  expect(started, "[aspect: newgame] [needs: P501 P601 F08] with Hard picked on a fresh game, New Game could not be clicked").toBe(true);
  await expect
    .poll(async () => (await readState(page)).difficulty, { message: "[aspect: nohardgame] [needs: F08] New Game did not start a Hard game", timeout: 5_000 })
    .toBe("hard");
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  const box = await control();
  const back = await expect(box).toHaveValue("hard").then(() => "hard", async () => shownLevel(box));
  expect(back, `${seenMarker(`the difficulty box reads ${back}`)} after choosing Hard and reloading, the control no longer read hard`).toBe("hard");
});

test("[F69] REQ-PIPUI — the pip elements hold just the number", async ({ page }) => {
  // The build prompt (chunk-04): "`pipWhite` and `pipBlack` contain just the
  // number (e.g. `167`), with any label outside those elements". A label
  // inside reads fine to a player — run 1790781911's "Pips: 167" did — so it is
  // the integrating team's finding, not the tester's.
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  const held: string[] = [];
  for (const id of ["pipWhite", "pipBlack"]) {
    const bare = await expect(page.getByTestId(id)).toHaveText(/^\s*-?\d+\s*$/).then(() => true, () => false);
    const text = ((await page.getByTestId(id).textContent().catch(() => null)) ?? "").replace(/\s+/g, " ").trim().slice(0, 60);
    if (!bare) held.push(`the ${id} element holds "${text}"`);
  }
  expect(held.length === 0, `[needs: REQ-TESTID/testid.pipWhite REQ-TESTID/testid.pipBlack] ${held.join(" and ")}`).toBe(true);
});

test("[F68] REQ-RELOAD — on load the difficulty control reads the game's difficulty", async ({ page }) => {
  // The build prompt (chunk-05): "On load, the difficulty control shows the
  // difficulty the game is actually running at." A game started at Hard
  // through the API, then the page opened: the control reads what the server
  // is playing, not a choice the page kept for itself. The team's finding —
  // a player who chose the level in the page is F54's.
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", { difficulty: "hard" });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  const tagged = page.getByTestId("difficulty");
  const isSelect = await tagged.evaluate((el) => el.tagName === "SELECT").catch(() => false);
  const select = isSelect ? tagged : tagged.locator("select").first();
  const level = await expect(select).toHaveValue("hard").then(() => "hard", async () => shownLevel(select));
  expect(level, `[aspect: servedlevel] [needs: F54] a game was started at Hard through the API, and the page opened with its difficulty box on ${level}`).toBe("hard");
});

test("[F55] REQ-RELOAD — the computer finishes its turn after a reload", async ({ page }) => {
  // A player who reloads mid-computer-turn comes back to the same game and
  // the computer plays on — a page that waits forever for a human who is not
  // there leaves the game stuck. Reached the way a player reaches it: their
  // turn played out on the standard opening position, End Turn pressed, and
  // the page reloaded as soon as the game has taken it. A computer's turn
  // seeded straight in ("black" in a "roll" phase) is a state a build's own
  // game may never make: run 1794513886's game keeps "move" through the
  // computer's turn and resumed it on reload, while the seeded check told the
  // player the turn "still never came back". "easy" never offers a double, so
  // the computer's turn completes.
  await openApp(page);
  // Two moments, each told by name: run 1798235249's page picked the turn up again when the
  // dice were already there and not when the player had only just clicked End Turn, and "I
  // reloaded while the computer was taking its turn" said neither which nor that half of it
  // was mended.
  const stuck: string[] = [];
  for (const [when, reached] of [
    ["right after I clicked End Turn", (s: ApiState) => s.turn === "black"],
    ["with its dice up", (s: ApiState) => s.turn === "black" && s.phase === "move" && s.remainingDice.length > 0],
  ] as const) {
    await playOwnFinishedTurn(page);
    await page.reload();
    await boardUp(page, "after I reloaded the page");
    const endTurn = page.getByTestId("endTurnBtn");
    await expect(endTurn, "[aspect: noend] [needs: F47] End Turn was not available with nothing left to play").toBeEnabled();
    await waitForBoardSettled(page).catch(() => undefined);
    const handedOver = page.waitForResponse(
      (r) => r.request().method() === "POST" && new URL(r.url()).pathname === "/api/endturn",
      { timeout: 10_000 },
    ).catch(() => undefined); // a check that fails before End Turn leaves no stray error behind
    await press(endTurn, "[aspect: noend] [needs: F47] End Turn was not available with nothing left to play");
    await handedOver;
    const where = async (): Promise<string> => {
      const now = await readState(page);
      return now.turn === "white" ? "over" : reached(now) ? "there" : "waiting";
    };
    await expect
      .poll(where, { message: "[aspect: noairoll] [needs: F47] after End Turn the computer's dice never came up", timeout: 15_000, intervals: [50] })
      .not.toBe("waiting");
    // A turn that is over before it can be caught there leaves nothing to reload into.
    if ((await where()) === "over") continue;
    await page.reload();
    await boardUp(page, "after I reloaded the page");

    const finished = await expect
      .poll(async () => (await readState(page)).turn, { timeout: 20_000 })
      .toBe("white")
      .then(() => true, () => false);
    if (!finished) stuck.push(when);
  }
  expect(stuck.length, `[aspect: reload] [needs: P103] [needs: G25] ${seenMarker(`I reloaded ${listInWords(stuck)}`)} the computer never finished its turn after a reload ${stuck.join(" and ")}`).toBe(0);
});

test("[F56] REQ-RELOAD — the pending double offer shows again after a reload", async ({ page }) => {
  // A player faced with the computer's double offer who reloads comes back to
  // the same question — a page that drops the offer leaves the game waiting
  // for an answer nobody can give. Both choices must be on offer again.
  // The offer is the build's own, reached as F49 reaches it: the prompt fixes
  // neither whose turn it is while an offer waits nor when the cube turns, so
  // an offer written straight into the state is one build's shape. Run
  // 1794874583's offer stood on white's turn with the cube at 2; written in on
  // black's turn at 1, its page showed no answer, and a player who reloaded
  // during its real offer — who still had both buttons — was told they had none.
  test.setTimeout(90_000);
  await openApp(page);
  const { points, off } = await offerRace(page, "first", [2, 1]);
  await playRolledTurn(page, { points, bar: { white: 0, black: 0 }, off, cube: { value: 1, owner: null }, difficulty: "hard", winner: null, message: "" }, [2, 1]);
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await press(page.getByTestId("endTurnBtn"), "[aspect: noend] [needs: F47] End Turn was not available with nothing left to play");
  await expect
    .poll(async () => (await readState(page)).phase, {
      message: "[aspect: nooffer] [needs: G24] the computer's offer never came",
      timeout: 20_000,
    })
    .toBe("doubleOffered");
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  // The offer is answered with whatever buttons the page gives — the build prompt
  // names no pop-up for a double, only that the offer shows again so the player
  // can accept or decline it.
  const canTake = await expect(answerButton(page, TAKE)).toBeVisible({ timeout: 10_000 }).then(() => true, () => false);
  const canPass = await expect(answerButton(page, PASS)).toBeVisible().then(() => true, () => false);
  const there = await answersInWords(page);
  expect(
    canTake && canPass,
    `[aspect: noanswer] [needs: P103] [needs: G12] [needs: F49] ${seenMarker(there)} no way to ${canTake ? "pass" : "take"} the double after the reload: ${there}`,
  ).toBe(true);
});

test("[F16] REQ-RELOAD — whose turn survives a reload", async ({ page }) => {
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  await setupState(page, { turn: "white" });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await expect(page.getByTestId("checker"), "[aspect: pieces] [needs: P701] after the reload not all 30 pieces are on the board").toHaveCount(30);
  const state = await readState(page);
  expect(state.turn).toBe("white");
  // And the turn can be played: a page redrawn after a reload but dead answered
  // every state read above (WO-LI-HIDDEN-FREEZE-SWEEP). Pressing Roll must roll;
  // when it does not, the ROLL DEAD marker tells it as what happened.
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [6, 5] });
  await rollAndCheck(page, [6, 5], () => page.getByTestId("rollBtn").click());
});

test("[F17] REQ-RELOAD — match score survives a reload", async ({ page }) => {
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  await setupState(page, { score: { white: 3, black: 5 } });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await expect(page.getByTestId("checker"), "[aspect: pieces] [needs: P701] after the reload not all 30 pieces are on the board").toHaveCount(30);
  // Judged on the screen, where a player reads it: the line is about the score
  // at the top, and the server's number said nothing about what the page shows.
  // "Went back to zero-zero" only when it reads 0-0; any other wrong score is
  // the general line.
  const read = async (id: string) =>
    Number(((await page.getByTestId(id).innerText().catch(() => "")).match(/\d+/) ?? ["NaN"])[0]);
  const shownScore = async () => ({ white: await read("scoreWhite"), black: await read("scoreBlack") });
  await expect
    .poll(async () => JSON.stringify(await shownScore()), { timeout: 5_000 })
    .toBe(JSON.stringify({ white: 3, black: 5 }))
    .catch(() => undefined);
  const shown = await shownScore();
  const wiped = shown.white === 0 && shown.black === 0;
  expect(shown, `${wiped ? "[aspect: zero] " : ""}after the reload the score on screen reads ${shown.white}-${shown.black}, not 3-5`).toEqual({
    white: 3,
    black: 5,
  });
});

test("[F18] REQ-RELOAD — dice values survive a reload", async ({ page }) => {
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [5, 2] });
  await rollAndCheck(page, [5, 2], () => page.getByTestId("rollBtn").click());
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await expect(page.getByTestId("checker"), "[aspect: pieces] [needs: P701] after the reload not all 30 pieces are on the board").toHaveCount(30);
  const state = await readState(page);
  expect([...state.dice].sort((a, b) => a - b)).toEqual([2, 5]);
});

test("[F19] REQ-RELOAD — difficulty survives a reload", async ({ page }) => {
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  await setupState(page, { difficulty: "hard" });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await expect(page.getByTestId("checker"), "[aspect: pieces] [needs: P701] after the reload not all 30 pieces are on the board").toHaveCount(30);
  const state = await readState(page);
  expect(state.difficulty).toBe("hard");
});

test("[F20] REQ-RELOAD — the doubling cube survives a reload", async ({ page }) => {
  // F07's setup: the standard position in the roll phase, no fresh /api/new first (a
  // build may hold the cube dead until a new game's opening is rolled). Only a double
  // that TOOK is judged across the reload: 69 of 108 corpus builds had refused it here
  // and were told "the cube went back to the middle on its own" (2026-11-27 sweep).
  await openApp(page);
  await setupState(page, {
    points: startingPoints(),
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    cube: { value: 1, owner: null },
    difficulty: "medium",
    winner: null,
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  expect((await readState(page)).canDouble, "[aspect: cantdouble] [needs: G11 G35]").toBe(true);
  const doubled = await postJson<ApiState>(page, "/api/double", {});
  expect(doubled.winner ?? null, "[aspect: passed] [needs: G12] the computer passed an even double").toBeNull();
  const taken = await readState(page);
  expect(taken.cube?.value === 2 && taken.cube?.owner === "black", "[aspect: cubetake] [needs: F07 G12] the computer's take did not leave the cube at 2 with it").toBe(true);
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await expect(page.getByTestId("checker"), "[aspect: pieces] [needs: P701] after the reload not all 30 pieces are on the board").toHaveCount(30);
  const state = await readState(page);
  expect(state.cube.value, `after the reload the cube read ${state.cube.value}, not 2`).toBe(2);
  expect(state.cube.owner, `after the reload the cube's owner was ${state.cube.owner}, not the computer`).toBe("black");
  expect(state.canDouble, "after the reload the player could double again").toBe(false);
});

test("[F21] REQ-RELOAD — remaining dice survive a reload", async ({ page }) => {
  await openApp(page);
  await postJson<ApiState>(page, "/api/new", {});
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [5, 2] });
  await rollAndCheck(page, [5, 2], () => page.getByTestId("rollBtn").click());
  await playMoveThroughServer(page, { from: 13, to: 8, die: 5 });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await expect(page.getByTestId("checker"), "[aspect: pieces] [needs: P701] after the reload not all 30 pieces are on the board").toHaveCount(30);
  const state = await readState(page);
  expect([...state.remainingDice].sort((a, b) => a - b)).toEqual([2]);
});

// ── FAST FORWARD (F64-F67) ────────────────────────────────────────────────
// In a pure race — nothing on the bar, every white piece past every black one
// — a Fast Forward button plays the rest of the game out at the computer's
// own pace; while running it reads Pause. A label that contains the word is
// fine, as for every button. Where the pieces stand is read from the state.
const FAST_FORWARD = /fast\s*-?\s*forward/i;
const PAUSE = /pause/i;

function positionOf(state: ApiState): string {
  return JSON.stringify([state.points, state.bar, state.off]);
}

// Whether the page still answers: a page whose script has locked up never
// returns from evaluate. Asked a few times after Fast Forward is clicked so a
// frozen page fails at once instead of spinning a core for a whole check while
// the checks beside it time out (run 1793625245 round 1: F09, F10, F33, F39 and
// F72 timed out beside spinning Fast Forward pages and told false lines).
async function pageKeepsAnswering(page: Page, message: string): Promise<void> {
  for (let i = 0; i < 6; i++) {
    const answered = await Promise.race([
      page.evaluate(() => true).then(
        () => true,
        () => false,
      ),
      new Promise<boolean>((resolve) => setTimeout(() => resolve(false), 1_500)),
    ]);
    if (!answered) await page.close().catch(() => undefined);
    expect(answered, message).toBe(true);
    await page.waitForTimeout(500);
  }
}

test("[F64] REQ-FASTFORWARD-SHOW — the Fast Forward button appears only in a race", async ({ page }) => {
  test.setTimeout(60_000);
  // Hidden outside a race — at the start of a new game and after the first roll — is
  // F96's, told at the first roll where a player meets it (the operator, 2026-12-01).
  await openApp(page);

  // A race on the player's turn, every piece home on both sides.
  const points = emptyPoints();
  points[1] = 2; points[2] = 3; points[3] = 5; points[4] = 3; points[5] = 2;
  points[19] = -3; points[20] = -5; points[21] = -4; points[22] = -3;
  await setupState(page, {
    points, bar: { white: 0, black: 0 }, off: { white: 0, black: 0 },
    turn: "white", phase: "roll", dice: [], remainingDice: [],
    cube: { value: 1, owner: null }, difficulty: "easy", winner: null, message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  const button = page.getByTestId("fastForwardBtn");
  await expect(button, "[aspect: shown] no Fast Forward button showed in a race").toBeVisible();
  await expect(button, "[aspect: label] the button showed in a race did not read Fast Forward").toHaveText(FAST_FORWARD);

  // The same size as the other buttons, by F82's measure (the operator, 2026-11-13:
  // "the fast forward button is not the same size as the other buttons").
  const sizes = (await page.evaluate(() =>
    ["fastForwardBtn", "rollBtn", "doubleBtn", "undoBtn", "endTurnBtn"]
      .map((id) => {
        const r = document.querySelector(`[data-testid="${id}"]`)?.getBoundingClientRect();
        return r && r.width > 0 && r.height > 0 ? { id, width: r.width, height: r.height } : null;
      })
      .filter((b) => b !== null),
  )) as { id: string; width: number; height: number }[];
  const spread = (xs: number[]) => Math.max(...xs) / Math.min(...xs);
  const [ff, roll] = ["fastForwardBtn", "rollBtn"].map((id) => sizes.find((b) => b.id === id));
  const wider = ff && roll ? ff.width / roll.width : 1;
  const taller = ff && roll ? ff.height / roll.height : 1;
  const sizeSeen =
    Math.abs(wider - 1) > 0.05 ? `it's ${timesInWords(wider, "wide as Roll")}` : `it's ${timesInWords(taller, "tall as Roll")}`;
  expect(
    sizes.length === 5 && spread(sizes.map((b) => b.width)) <= 1.05 && spread(sizes.map((b) => b.height)) <= 1.2,
    `[aspect: size] [needs: P507] ${ff && roll ? `${seenMarker(sizeSeen)} ` : ""}the Fast Forward button is not the size of the other buttons: ${sizes.map((b) => `${b.id} ${Math.round(b.width)}×${Math.round(b.height)}`).join(", ")}`,
  ).toBe(true);

  // For the whole turn, not only its start (the operator, 2026-11-13): once the player
  // has rolled, and once their moves are played. Run 1794560336's build showed
  // the button before the roll only, and F67 — which starts from a turn whose
  // moves are done — could not find it.
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [2, 1] });
  await rollAndCheck(page, [2, 1], () => page.getByTestId("rollBtn").click());
  // Judged once the page has drawn the roll: the server's answer comes before the
  // redraw, and a button the redraw hides was read as still there (2026-11-25 class
  // matrix sharedaspect, ff-gone-after-roll: told "once the moves were played").
  await waitForBoardSettled(page);
  await expect(button, "[aspect: shownrolled] no Fast Forward button showed in a race once the player had rolled").toBeVisible();
  await playOutTheRoll(page);
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await expect(button, "[aspect: shownplayed] no Fast Forward button showed in a race once the player's moves were played").toBeVisible();

  // A race is neither side able to hit the other, not every piece home: "every one of your
  // checkers has passed every one of the computer's" (chunk-04). First with pieces of both
  // sides still outside, then the same with one of mine still behind one of the computer's.
  const open = async (at: Record<number, number>) => {
    const where = emptyPoints();
    for (const [p, n] of Object.entries(at)) where[Number(p)] = n;
    await setupState(page, {
      points: where, bar: { white: 0, black: 0 }, off: { white: 0, black: 0 },
      turn: "white", phase: "roll", dice: [], remainingDice: [],
      cube: { value: 1, owner: null }, difficulty: "easy", winner: null, message: "",
    });
    await page.reload();
    await boardUp(page, "after I reloaded the page");
    await waitForBoardSettled(page).catch(() => undefined);
  };
  await open({ 9: 5, 7: 5, 4: 5, 12: -5, 17: -5, 20: -5 });
  await expect(button, "[aspect: shownmid] no Fast Forward button showed in a race with pieces still outside the home boards").toBeVisible();
  await open({ 13: 1, 7: 7, 4: 7, 12: -1, 17: -7, 20: -7 });
  await expect(button, "[aspect: contact] the Fast Forward button showed with a white piece on 13 still behind a black one on 12").toBeHidden();
});

// [F96] Hidden until the race. The operator, 2026-12-01: "When i open the game and roll my first move the
// fast forward button is immediately available. The fast forward button can only be
// played after there are no pieces that are able to hit one another." A player meets
// it at the first roll, so it is told there (stage 7), not at bearing off with the
// rest of F64 (split from F64's [aspect: outside]): run 1796135330's build tested the
// race on each side's most advanced piece instead of its rearmost and showed the
// button from the first roll, while every later stage was still failing. Judged at
// the start of a new game and once the player has won the opening roll and is to move.
test("[F96] REQ-FASTFORWARD-HIDDEN — the Fast Forward button stays hidden until the race", async ({ page }) => {
  test.setTimeout(60_000);
  await openApp(page);
  const button = page.getByTestId("fastForwardBtn");
  await expect(button, "[aspect: start] [brief] a Fast Forward button showed at the start of a new game").toBeHidden();
  // The opening roll the player wins (5 against 3), so the turn and its moves are theirs.
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [5, 3] });
  await rollAndCheck(page, [5, 3], () => clickOpeningRoll(page));
  await waitForBoardSettled(page);
  await expect(button, "[aspect: firstroll] [brief] a Fast Forward button showed after the player's first roll").toBeHidden();
});

test("[F65] REQ-FASTFORWARD-PLAYOUT — Fast Forward plays the race out to a win", async ({ page }) => {
  test.setTimeout(120_000);
  // A short race both sides play: white one piece on each of 1, 2 and 3,
  // black one on each of 22, 23 and 24, the rest borne off. The rolls are
  // fixed — the player 2-1, the computer 3-2, the player 6-5 — so the
  // play-out takes three turns, the computer's among them, and the player wins
  // on their second. One click, then only watching. Who wins is not the
  // point: a page whose rolls come out otherwise still has to finish.
  await openApp(page);
  const points = emptyPoints();
  points[1] = 1; points[2] = 1; points[3] = 1;
  points[22] = -1; points[23] = -1; points[24] = -1;
  await setupState(page, {
    points, bar: { white: 0, black: 0 }, off: { white: 12, black: 12 },
    turn: "white", phase: "roll", dice: [], remainingDice: [],
    cube: { value: 1, owner: null }, difficulty: "easy", winner: null, message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  for (const dice of [[2, 1], [3, 2], [6, 5]]) await postJson(page, "/api/debug/roll", { dice });
  const button = page.getByTestId("fastForwardBtn");
  await expect(button, "[aspect: noff] [needs: F64]").toBeVisible();
  await waitForBoardSettled(page);

  // Record every frame of the play-out: the dice drawn and the player's pieces.
  await recordFrames(page, "white", "black");
  await page.waitForTimeout(200);
  const { at: clickAt, dice: atClick } = await diceNow(page);
  // Fast Forward never offers a double of the player's own (chunk-04-l3): the
  // page asks for one only through POST /api/double. Counted from the click, and
  // judged before the play-out is: a double the computer passes ends the game at
  // once, and one left waiting stops it, and neither is the play-out's fault.
  let doubles = 0;
  const at = (s: ApiState) => JSON.stringify([positionOf(s), s.turn, s.phase, s.dice]);
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/api/double") doubles += 1;
  });
  // The rolls the server really gave: what a turn should have played is only known for the ones
  // this check queued.
  const rolled = new Set<string>();
  page.on("response", async (response) => {
    const s = new URL(response.url()).pathname.startsWith("/api/") ? await response.json().catch(() => null) : null;
    if (Array.isArray(s?.dice) && s.dice.length === 2) rolled.add([...s.dice].sort().join("-"));
  });
  await button.click();
  await pageKeepsAnswering(page, "[aspect: ffhang] [needs: F66] the page stopped answering after Fast Forward was clicked");

  const finished = await expect
    .poll(async () => (await readState(page)).phase, { timeout: 60_000 })
    .toBe("gameover")
    .then(() => true, () => false);
  // Where it was a minute on: stopped, and at what, or only slow.
  let stands = "";
  if (!finished) {
    const then = await readState(page);
    await page.waitForTimeout(3_000);
    const now = await readState(page);
    stands = at(then) === at(now) ? `it had stopped: ${standsInWords(now)}` : "it was still playing";
  }
  expect(doubles, `[aspect: doubled] [needs: F64] Fast Forward asked for a double of the player's own ${doubles} time(s)`).toBe(0);
  const popupShown = finished && (await expect(page.getByTestId("modalOverlay")).toBeVisible().then(() => true, () => false));
  const frames = await stopFrames(page);

  // Judged in the order a player meets it: the dice, then the moves, then the end. A play-out that
  // stopped early was told before its dice were looked at, so when the next build ran to the end
  // with no dice showing, nobody could say the dice had been right the round before (1798252985).
  // The player's own first turn, as they watched it: the computer's pace (F62's
  // windows) — the roll up about a second before the first move, the moves
  // about half a second apart. A page that never drew the player's pieces
  // moving is not judged here.
  const { starts, first } = moveStarts(frames, clickAt);
  // No move of the player's in the frames although the race played out — never a
  // pass with nothing tested (it used to `return` here: 2026-11-21 audit, the operator
  // approved 11-23). F77 proves the recorder reads this page's moves (the
  // computer's, drawn one at a time); past it, a playout with none of the
  // player's moves drawn is what a player watching saw: the board jumping on.
  expect(finished || Number.isFinite(first), `[aspect: nomove] [needs: F64] ${seenMarker(stands)} a minute after one click none of the player's pieces had moved: ${stands}`).toBe(true);
  expect(Number.isFinite(first), "[aspect: unseen] [needs: F77] none of the player's moves were drawn while Fast Forward played the race out").toBe(true);
  const { shown, readable } = readableDice(frames, clickAt, first, atClick);
  expect(shown, "[aspect: dice] the player's dice never showed before Fast Forward's first move").toBe(true);
  expect(readable, `[aspect: first] the player's roll was up ${readable.toFixed(0)} ms before Fast Forward's first move`).toBeGreaterThanOrEqual(800);
  expect(finished, `[aspect: played] [needs: F64] ${seenMarker(stands)} a minute after one click the race had not finished: ${stands}`).toBe(true);
  expect(popupShown, "[aspect: popup] [needs: F51 F53] the race played out and no end-of-game pop-up showed").toBe(true);
  // One turn at a time: the player's two turns are seconds apart, and a first turn played in one
  // jump passed on the gap between them (run 1798254877). The computer's turn stands between.
  const theirs = frames.map((f) => ({ ...f, ...(f.other ?? { pieces: "", locs: "" }) }));
  const { starts: aiStarts, first: aiFirst } = moveStarts(theirs, clickAt);
  const mine = starts.filter((t) => t < aiFirst);
  const mineAgain = starts.find((t) => t > aiFirst) ?? Infinity;
  const aiTurn = aiStarts.filter((t) => t < mineAgain);
  // A turn that went over with a number still to play has one move in it, and no spacing: run
  // 1798256797 played the 2 of a 2-1 and passed, and was about to be told its moves "started
  // together". Read off the pieces: the player's 2-1 is always 3 pips here, the computer's 3-2 at
  // least 4 (a 3 can bear off the piece on 23).
  const pipsAt = (all: PaceFrame[], until: number, off: number) => {
    const at = [...all].reverse().find((f) => f.t < until) ?? all[0];
    return (at?.locs ?? "").split("|").filter((l) => /^\d+$/.test(l)).reduce((sum, l) => sum + Math.abs(off - Number(l)), 0);
  };
  const played = (all: PaceFrame[], from: number, until: number, off: number) => pipsAt(all, from, off) - pipsAt(all, until, off);
  const halves = [
    rolled.has("1-2") && mine.length === 1 && played(frames, mine[0]!, aiFirst, 0) < 3 ? "I rolled a 2 and a 1 and only one of them was played" : "",
    rolled.has("2-3") && aiTurn.length === 1 && played(theirs, aiFirst, mineAgain, 25) < 4 ? "the computer rolled a 3 and a 2 and played only one of them" : "",
  ].filter(Boolean);
  expect(halves.length, `[aspect: short] ${seenMarker(halves.join(", and "))} under Fast Forward a turn went over with a number still to play: ${halves.join(", and ")}`).toBe(0);
  const gapsOf = (all: number[]) => all.slice(1).map((t, i) => t - all[i]);
  const oneAtATime = (all: number[]) => all.length >= 2 && gapsOf(all).every((gap) => gap >= 350);
  const spacing = (all: number[]) => (all.length < 2 ? "together" : `${gapsOf(all).map((g) => `${g.toFixed(0)} ms`).join(", ")} apart`);
  // Both sides' moves are told together when both are wrong: one pace, one fault.
  const theirsToo = Number.isFinite(aiFirst) && !oneAtATime(aiTurn) ? `, and the computer's ${spacing(aiTurn)}` : "";
  expect(oneAtATime(mine), `[aspect: between] Fast Forward's moves for the player started ${spacing(mine)}${theirsToo}`).toBe(true);

  // The computer's turn between the player's two, at the same pace ("for each side in turn, at
  // the computer's own pace"). F62 and F77 watch the turn it takes after End Turn, which a page
  // can play by another road than this one.
  expect(Number.isFinite(aiFirst), "[aspect: aibetween] [needs: F62 F77] the computer's moves under Fast Forward were never drawn").toBe(true);
  const handedOver = Math.max(clickAt, ...starts.filter((t) => t < aiFirst));
  const upThen = [...frames].reverse().find((f) => f.t <= handedOver)?.dice ?? "";
  const roll = readableDice(frames, handedOver, aiFirst, upThen);
  expect(roll.shown, "[aspect: aidice] [needs: F62] the computer's dice never showed before its first move under Fast Forward").toBe(true);
  expect(roll.readable, `[aspect: aifirst] [needs: F62] the computer's roll was up ${roll.readable.toFixed(0)} ms before its first move under Fast Forward`).toBeGreaterThanOrEqual(800);
  expect(oneAtATime(aiTurn), `[aspect: aibetween] [needs: F77] the computer's moves under Fast Forward started ${spacing(aiTurn)}`).toBe(true);
});

// ── F101: one click starts it from anywhere in the turn ───────────────────────
// "Clicking it, at any point in your turn, plays out the rest of the game" (chunk-04-l3). F65
// clicks before the roll and F67 with the roll all played, a game's stage apart, so a build that
// did one and not the other was told twice that "nothing happened" with never a word of where it
// works; its model changed when the button shows (run 1798258935). The four points of a turn,
// side by side: the line says which go on and which don't.
test("[F101] REQ-FASTFORWARD-ANYTIME — the play-out begins wherever the roll stands", async ({ page, context }) => {
  test.setTimeout(120_000);
  const points = emptyPoints();
  points[4] = 5; points[5] = 5; points[6] = 5;
  points[19] = -5; points[20] = -5; points[21] = -5;
  const moments: [string, number | null][] = [
    ["before I roll", null],
    ["once I've rolled and not moved yet", 0],
    ["with one of my two numbers played", 1],
    ["with my roll all played", 2],
  ];
  const went: string[] = [], stayed: string[] = [], reads = new Set<string>();
  for (const [when, moves] of moments) {
    // A window of its own each time: one that Fast Forward is still running in would play on into
    // the next position.
    const own = await context.newPage();
    try {
      await postJson(page, "/api/new", {});
      const body = { points, bar: { white: 0, black: 0 }, off: { white: 0, black: 0 }, cube: { value: 1, owner: null }, difficulty: "easy", winner: null, message: "" };
      if (moves === null) {
        await setupState(page, { ...body, turn: "white", phase: "roll", dice: [], remainingDice: [] });
      } else {
        await seedRolled(page, body, [2, 1]);
        for (let i = 0; i < moves; i++) {
          const move = (await readState(page)).legalMoves[0]!;
          await postJson(page, "/api/move", { from: move.from, to: move.to, die: move.die });
        }
      }
      await own.goto("/");
      await boardUp(own, "when I opened the game");
      await waitForBoardSettled(own);
      const button = own.getByTestId("fastForwardBtn");
      await expect(button, "[aspect: noff] [needs: F64]").toBeVisible();
      const goes = (s: ApiState) => JSON.stringify([positionOf(s), s.turn]);
      const at = goes(await readState(page));
      await button.click();
      const on = await expect
        .poll(async () => goes(await readState(page)), { timeout: 8_000 })
        .not.toBe(at)
        .then(() => true, () => false);
      (on ? went : stayed).push(when);
      if (!on) reads.add((await button.innerText().catch(() => "")).replace(/\s+/g, " ").trim());
    } finally {
      await own.close();
    }
  }
  const word = reads.size === 1 && PAUSE.test([...reads][0]!) ? "nothing happens and the button stays on Pause" : "nothing happens";
  const said = `${went.length ? `it plays on when I click it ${listInWords(went)}, but ` : ""}when I click it ${listInWords(stayed)}, ${word}`;
  expect(stayed.length, `${seenMarker(said)} [needs: F66] Fast Forward doesn't start from every point in the turn: ${said}`).toBe(0);
});

test("[F66] REQ-FASTFORWARD-PAUSE — Pause stops Fast Forward and it carries on", async ({ page }) => {
  test.setTimeout(120_000);
  // A long race — fifteen a side, all home — so there is always more to play.
  await openApp(page);
  const points = emptyPoints();
  points[5] = 7; points[6] = 8;
  points[19] = -8; points[20] = -7;
  await setupState(page, {
    points, bar: { white: 0, black: 0 }, off: { white: 0, black: 0 },
    turn: "white", phase: "roll", dice: [], remainingDice: [],
    cube: { value: 1, owner: null }, difficulty: "easy", winner: null, message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  const button = page.getByTestId("fastForwardBtn");
  await expect(button, "[aspect: noff] [needs: F64]").toBeVisible();
  const goes = (s: ApiState) => JSON.stringify([positionOf(s), s.turn, s.phase, s.dice]);
  const clickedAt = goes(await readState(page));
  // Watched from the click on: Fast Forward that stops by itself after one roll has put its old
  // word back by the time the look below is made, and "never read Pause" would be untrue of it.
  await page.evaluate((pause) => {
    const w = window as unknown as { ffRead?: boolean };
    const says = new RegExp(pause.source, pause.flags);
    const look = setInterval(() => {
      const b = document.querySelector<HTMLElement>('[data-testid="fastForwardBtn"]');
      if (b && b.offsetParent !== null && says.test(b.innerText)) w.ffRead = true;
      if (w.ffRead) clearInterval(look);
    }, 40);
  }, { source: PAUSE.source, flags: PAUSE.flags });
  await button.click();
  // The page keeps answering while Fast Forward runs. Run 1793620683's page
  // locked its script thread about 2 s after the click and then crashed; with
  // nothing answering, the next look timed the test out and its general line
  // ("couldn't pause") was told about a page that had frozen outright.
  await pageKeepsAnswering(page, "[aspect: hang] the page stopped answering after Fast Forward was clicked");
  // A button that doesn't read Pause now is one of four things, each told as itself: it went from
  // the screen, the click did nothing at all, the play stopped by itself, or the game played and
  // the button kept its old word.
  if (!(await expect(button).toHaveText(PAUSE).then(() => true, () => false))) {
    await expect(button, "[aspect: gone] the Fast Forward button had gone from the screen while it ran").toBeVisible({ timeout: 1_000 });
    const now = await readState(page);
    if (await page.evaluate(() => (window as unknown as { ffRead?: boolean }).ffRead === true)) {
      const stands = standsInWords(now);
      expect(false, `[aspect: stopped] ${seenMarker(stands)} Fast Forward started and stopped by itself: ${stands}`).toBe(true);
    }
    expect(goes(now), "[aspect: dead] Fast Forward was clicked and nothing rolled and nothing moved").not.toBe(clickedAt);
    const reads = (await button.innerText().catch(() => "")).replace(/\s+/g, " ").trim();
    const kept = reads ? `it read "${reads.slice(0, 40)}"` : "it had no words on it";
    expect(false, `[aspect: running] ${seenMarker(kept)} the running Fast Forward button never read Pause: ${kept}`).toBe(true);
  }

  // Paused during the player's first roll, the turn stays theirs and the
  // button stays on screen. A button gone from the screen is found at once,
  // not by a click that waits out the test (run 1794523863: Fast Forward ended
  // the turn, the button vanished, and the click waited 120 s).
  await page.waitForTimeout(250);
  // Named (run 1795608058 L3, 2026-11-25): aspect-less, this step was told the
  // general line, then "Again I couldn't pause Fast Forward the way I wanted"
  // three rounds running — never that the button itself was gone.
  await expect(button, "[aspect: gone] the Fast Forward button had gone from the screen while it ran").toBeVisible({ timeout: 5_000 });
  // Pressed with words of its own: run 1798145471's page greyed the button out while it read
  // Pause, a bare click waited out the whole test, and a step that times out is told to no one.
  await press(button, "[aspect: pauseoff] the button reads Pause and can't be pressed");
  await expect(button, "[aspect: label] [needs: F64] after Pause the button never read Fast Forward again").toHaveText(FAST_FORWARD);

  // Nothing of the player's plays by itself once paused. Where the pause lands
  // is the build's pace, not the check's: the look above takes about 3 s, and
  // run 1795119387's Fast Forward had played the player's roll and handed the
  // computer its turn by then. The computer finishing its own turn after Pause
  // is ordinary play — the reference does it too (runAi completes before its
  // loop sees the pause) — and that build was told "pieces kept moving after
  // Pause" three rounds running about its computer finishing a turn at the
  // normal pace, then waiting on the player's roll (played by hand). Fast
  // Forward still running shows in the PLAYER's pieces: after whatever was in
  // flight has had 2 s to land, they never move again by themselves — long
  // enough for the computer's turn to finish and a still-running loop to roll
  // and move for the player.
  const playersOf = (s: ApiState) => JSON.stringify([s.points.map((n) => Math.max(n, 0)), s.bar.white, s.off.white]);
  await page.waitForTimeout(2_000);
  const held = playersOf(await readState(page));
  await page.waitForTimeout(7_000);
  expect(playersOf(await readState(page)), "[aspect: paused] the player's pieces still moved 2-9 s after Pause").toBe(held);

  // Clicked again, it carries on.
  await press(button, "[aspect: again] after Pause, Fast Forward could not be pressed again");
  await expect(button, `[aspect: running] ${seenMarker("the second time I started it")} Fast Forward clicked again never read Pause`).toHaveText(PAUSE);
  const carried = await expect
    .poll(async () => positionOf(await readState(page)), { timeout: 15_000 })
    .not.toBe(held)
    .then(
      () => true,
      () => false,
    );
  if (carried) return;
  // Still, and the player's roll is used up with the turn still theirs: Fast
  // Forward stops at the end of every roll, paused or not, and that is the
  // finding. Run 1794861279's did — it played the roll, never ended the turn —
  // and "after pausing, nothing moved" sent its model to the pause code.
  const still = await readState(page);
  expect(
    still.turn === "white" && still.phase === "move" && still.remainingDice.length === 0,
    "[aspect: turnend] Fast Forward played the player's roll and stopped: the turn never passed to the computer",
  ).toBe(false);
  expect(carried, "[aspect: resume] after Fast Forward was clicked again no piece moved").toBe(true);
});

test("[F67] REQ-FASTFORWARD-DOUBLE — a computer double stops Fast Forward until you answer", async ({ page }) => {
  test.setTimeout(240_000);
  // The operator, 2026-11-13: "i click fast forward -> AI wants to double -> double
  // message appears -> game pauses -> i accept -> game remains paused (its my
  // turn anyways) -> i click fast forward again (no matter if i've clicked roll
  // or not the game starts back into the fast forward state". Played through
  // twice: carrying on before the player rolls, then after.
  for (const rolledFirst of [false, true]) {
    await openApp(page);
    const { points, off } = await offerRace(page, "first", [2, 1]);
    await playRolledTurn(page, { points, bar: { white: 0, black: 0 }, off, cube: { value: 1, owner: null }, difficulty: "hard", winner: null, message: "" }, [2, 1]);
    await page.reload();
    await boardUp(page, "after I reloaded the page");
    const button = page.getByTestId("fastForwardBtn");
    await expect(button, "[aspect: noff] [needs: F64]").toBeVisible();
    const goes = (s: ApiState) => JSON.stringify([positionOf(s), s.turn, s.phase, s.dice]);
    const clickedAt = goes(await readState(page));
    await button.click();
    await pageKeepsAnswering(page, "[aspect: ffhang] [needs: F66] the page stopped answering after Fast Forward was clicked");
    // Nothing has gone on since the click: Fast Forward doesn't start from a played-out roll, and
    // there was never a computer's turn to double in (run 1798239772: its server only rolled or
    // moved, and did neither here).
    if (goes(await readState(page)) === clickedAt) await page.waitForTimeout(3_000);
    expect(
      goes(await readState(page)),
      "[aspect: turnkept] [needs: F66 F101] Fast Forward was clicked with the player's roll all played, and the computer's turn never began",
    ).not.toBe(clickedAt);

    // An offer is the computer's, made in the game: words on screen alone are not
    // one (run 1794568362's page said "double" on its own button and messages
    // while its computer never offered, and F67 went on to judge a stop that had
    // nothing to stop for). It waits on the computer offering at all (G24).
    let offered = false;
    const shown = await expect
      .poll(
        async () => {
          const waiting = (await readState(page)).phase === "doubleOffered";
          offered ||= waiting;
          return waiting && /double|offer/i.test(await shownDoubleText(page));
        },
        { timeout: 15_000 },
      )
      .toBe(true)
      .then(() => true, () => false);
    // The same race, handed over with End Turn, drew the offer from this server (offerRace): a
    // computer that only plays on here takes its turn by another road under Fast Forward.
    expect(offered, "[aspect: nodouble] [needs: F49 G12 G24] the computer's turn under Fast Forward went by without the double it offers after End Turn").toBe(true);
    expect(shown, "[aspect: offer] [needs: F49 G12 G24] nothing on screen said the computer was doubling").toBe(true);
    // Stopped: while the offer waits, nothing plays on — a button the player can
    // see does not read Pause. A hidden button's leftover text is not on screen
    // (run 1793627441 hid it with "Pause" inside, and the player was told the
    // button "still read Pause").
    await page.waitForTimeout(1_500);
    if (await button.isVisible()) {
      await expect(button, "[aspect: stopped] the button still read Pause while the computer's double waited").not.toHaveText(PAUSE);
    }

    // The player takes the double; the computer finishes its turn.
    const take = answerButton(page, TAKE);
    await expect(take, "[aspect: answer] [needs: F49 F56] no button to take the computer's double showed").toBeVisible();
    await playerClick(take);
    await expect(page.getByTestId("modalOverlay"), "[aspect: offerstays] [needs: F90] after the double was taken its pop-up stayed on screen").toBeHidden({ timeout: 3_000 });
    const cameBack = await expect
      .poll(async () => (await readState(page)).turn, { timeout: 20_000 })
      .toBe("white")
      .then(() => true, () => false);
    const stands = cameBack ? "" : standsInWords(await readState(page));
    expect(cameBack, `[aspect: frozen] [needs: G20 F90] ${seenMarker(stands)} after the double was taken the turn never came back to the player: ${stands}`).toBe(true);

    // Stays stopped: nothing plays by itself, and the button is back, reading Fast Forward.
    await page.waitForTimeout(2_000);
    const held = positionOf(await readState(page));
    await page.waitForTimeout(3_000);
    expect(positionOf(await readState(page)), "[aspect: stays] pieces moved by themselves after the double was taken").toBe(held);
    await expect(button, "[aspect: back] after the double was taken no Fast Forward button showed").toBeVisible();
    // Nothing plays and the button is there, so only its word is wrong: told as
    // that, not "didn't come back" — run 1793743564 heard that line as "start
    // playing again" and Fast Forward played the player's moves next round.
    await expect(button, "[aspect: label] [needs: F64] after the double was taken nothing played, but the button still read Pause").toHaveText(FAST_FORWARD);

    // Carries on when asked, from wherever the turn stands.
    if (rolledFirst) {
      await postJson<ApiState>(page, "/api/debug/roll", { dice: [2, 1] });
      await rollAndCheck(page, [2, 1], () => page.getByTestId("rollBtn").click());
      // Looked at once the dice have landed: right after the press the page still shows what it
      // showed before the roll, and a button that goes with the roll was passed as there.
      await waitForBoardSettled(page);
      await page.waitForTimeout(1_200);
    }
    const paused = positionOf(await readState(page));
    const whether = rolledFirst ? "I'd rolled first" : "I hadn't rolled yet";
    await expect(button, "[aspect: rolledgone] after the double was taken and the player rolled no Fast Forward button was there to carry on").toBeVisible();
    await press(button, `[aspect: carry] ${seenMarker(whether)} after the double was taken${rolledFirst ? " and the player rolled" : ""} Fast Forward could not be pressed to carry on`);
    await expect
      .poll(async () => positionOf(await readState(page)), {
        message: `[aspect: resume] ${seenMarker(whether)} Fast Forward clicked again after the double${rolledFirst ? " and the roll" : ""} did not start the automatic play`,
        timeout: 15_000,
      })
      .not.toBe(paused);
  }
});

// ── F72: an offer is answered with Accept or Decline ──────────────────────────
// The computer's offer is the player's to answer. A build that offered after every
// turn and left End Turn live handed the turn straight back to the computer when
// the player pressed it: the computer rolled, moved and offered again, and the
// player never got a turn (run 1791408711, played by hand). The same race as F49
// (a lead the hard computer doubles on) puts the offer on screen; then End Turn,
// if the page lets it be pressed, must not give the computer another turn.
test("[F72] REQ-DOUBLE-PENDING — the computer's offer holds the game", async ({ page }) => {
  test.setTimeout(90_000);
  await openApp(page);
  const { points, off } = await offerRace(page, "first", [2, 1]);
  await playRolledTurn(page, { points, bar: { white: 0, black: 0 }, off, cube: { value: 1, owner: null }, difficulty: "hard", winner: null, message: "" }, [2, 1]);
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await press(page.getByTestId("endTurnBtn"), "[aspect: noend] [needs: F47] End Turn was not available with nothing left to play");
  // An offer that never shows is F49's finding (both stage 17 now): this check
  // waits on it, never passes on it. It used to `return` here and record a PASS
  // with nothing tested (2026-11-21 grader audit, the operator approved the fix 11-23).
  const offerShown = await expect
    .poll(async () => /double|offer/i.test(await shownDoubleText(page)), { timeout: 10_000 })
    .toBe(true)
    .then(() => true, () => false);
  expect(offerShown, "[aspect: nooffer] [needs: G24] the computer's offer never showed, so nothing held the game").toBe(true);

  // Let the computer finish whatever it is doing, then press End Turn the way a
  // player does, if the button can be pressed at all.
  await page.waitForTimeout(2_500);
  const endTurn = page.getByTestId("endTurnBtn");
  // Enabled is not pressable: run 1793668943's build enabled End Turn under the
  // offer's pop-up, the click waited out the test, and the timeout was told as
  // "End Turn made the computer play again". A button the player can't press
  // leaves the offer holding.
  const pressed =
    (await endTurn.isEnabled()) &&
    (await endTurn.click({ timeout: 3_000 }).then(
      () => true,
      () => false,
    ));
  if (pressed) {
    let sawBlack = false;
    const deadline = Date.now() + 4_000;
    while (Date.now() < deadline && !sawBlack) {
      const s = await readState(page);
      if (s.turn === "black" && s.phase !== "doubleOffered") sawBlack = true;
      await page.waitForTimeout(150);
    }
    expect(
      sawBlack,
      "[aspect: endturn] pressing End Turn with the double waiting gave the computer another turn",
    ).toBe(false);
  }
});

// ── F73: either number first ──────────────────────────────────────────────────
// With two numbers a piece can play in either order, the game lists a move for
// each and lets the player take either first. A build that drew both hints but
// only played the bigger number's left the smaller one dead: clicking it did
// nothing (run 1791408711, played by hand). F04 reads the hints, G05 the forced
// case; this clicks the smaller number's.
test("[F73] REQ-DIE-ORDER — the smaller number can be played first", async ({ page }) => {
  test.setTimeout(60_000);
  await openApp(page);
  const points = emptyPoints();
  points[24] = 2;
  points[13] = 5;
  points[8] = 3;
  points[6] = 5;
  points[1] = -2;
  points[12] = -5;
  points[17] = -3;
  points[19] = -5;
  await seedRolled(
    page,
    { points, bar: { white: 0, black: 0 }, off: { white: 0, black: 0 }, cube: { value: 1, owner: null }, message: "" },
    [3, 5],
  );
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await waitForBoardSettled(page).catch(() => undefined);

  // From 13 a 3 reaches 10 and a 5 reaches 8, and either order plays both numbers.
  const hints = page.getByTestId("hint");
  const back = page.locator('[data-testid="checker"][data-color="white"][data-loc="13"]');
  const backCount = await back.count();
  expect(backCount, `[aspect: missingpiece] [needs: F03] ${noPieceInWords([13])} no piece on 13 to pick up`).toBeGreaterThan(0);
  await playerClickUntilShown(back.last(), hints);
  await expect.poll(async () => hints.count(), `[aspect: nohints] [needs: REQ-HINT/hint F03 F60 F59] ${seenMarker("I clicked the top piece of the stack")}`).toBeGreaterThan(1);

  // The 3's move is the hint drawn over point 10, read once the hints hold still
  // and judged by the point under its centre (F75's rule), then clicked where a
  // player sees it. A hint drawn anywhere else is the placement check's (F75).
  const boxes = await readPointBoxes(page);
  const over10 = (await settledHintPositions(page)).find((h) =>
    boxes.some((pt) => pt.num === 10 && h.x >= pt.x && h.x <= pt.x + pt.width && h.y >= pt.y && h.y <= pt.y + pt.height),
  );
  expect(over10, `[aspect: nohints] [needs: F75 F04] ${seenMarker("my piece on point 13 had none on point 10 for the 3")} no hint was drawn over point 10 for the 3`).toBeTruthy();
  await page.mouse.click(over10!.x, over10!.y);

  await expect
    .poll(async () => (await readState(page)).points[10], {
      message: `[aspect: arrived] [needs: F47 F04] ${clickedInWords(13, 10)} the piece did not go to 10 when the 3's move was clicked first`,
      timeout: 3_000,
    })
    .toBeGreaterThan(0);

  // The move is played, nothing is picked up, so no hint is left (chunk-04: a hint appears
  // "only after a piece is selected"). Run 1798150386 kept the picked POINT: with the 3 played
  // from 13, the 5's move of another piece on 13 stayed up, and a click meant to pick a piece
  // up on its point played that move instead. The whole-game check met it as "I clicked a
  // piece to move it and it never moved". A page that keeps the MOVED piece picked up, and
  // shows where it can go on to (10 to 5), is not this fault.
  await waitForBoardSettled(page).catch(() => undefined);
  const settled = await settledHintPositions(page);
  const still = settled
    .map((h) => boxes.find((pt) => h.x >= pt.x && h.x <= pt.x + pt.width && h.y >= pt.y && h.y <= pt.y + pt.height)?.num)
    .filter((n) => n !== 5);
  expect(
    still.length,
    `[aspect: leftover] [needs: F84] ${seenMarker(`I'd played a piece from 13 to 10, and a hint was still up${still[0] ? ` on ${still[0]}` : ""}`)} after the 3 was played from 13 to 10 with nothing picked up, ${still.length} hints are still on the board`,
  ).toBe(0);
});

test("[F78] REQ-DICE-USED — a played die stays on screen, greyed", async ({ page }) => {
  test.setTimeout(60_000);
  // The operator, run 1792224699 round 3: "the die disappears after i move it. what?
  // ... it should grey out the die slightly to signal it has been played." A
  // non-double 3-5 on the opening layout, the back piece on 13 moved by
  // clicking it and a hint as a player does; then the dice on screen are read
  // against themselves before the move: still two, and the faintest of them
  // visibly fainter than either was (its dark and light pixels drawn closer
  // together — dimmed or greyed, whatever colours the dice use).
  await openApp(page);
  const points = emptyPoints();
  points[24] = 2;
  points[13] = 5;
  points[8] = 3;
  points[6] = 5;
  points[1] = -2;
  points[12] = -5;
  points[17] = -3;
  points[19] = -5;
  await seedRolled(
    page,
    { points, bar: { white: 0, black: 0 }, off: { white: 0, black: 0 }, cube: { value: 1, owner: null }, message: "" },
    [3, 5],
  );
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await waitForBoardSettled(page).catch(() => undefined);

  const shownDice = async () =>
    page.getByTestId("die").evaluateAll((els) =>
      els
        .filter((el) => (el as HTMLElement).checkVisibility())
        .map((el) => {
          const r = el.getBoundingClientRect();
          return { x: r.x, y: r.y, width: r.width, height: r.height };
        }),
    );
  const before = await shownDice();
  expect(before.length, `[aspect: nodice] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same F39] ${seenMarker("I'd rolled a 3 and 5")} the 3-5 roll did not show two dice`).toBe(2);
  // Left to right: each die is judged against its own look before the move (class C02,
  // 2026-12-01: the faintest die after against the faintest before broke when a roll's
  // dice were drawn in their owners' colours — the computer's dark die set "before").
  const leftToRight = <T extends { x: number }>(boxes: T[]): T[] => [...boxes].sort((a, b) => a.x - b.x);
  const beforeBoxes = leftToRight(before);
  const beforeBackdrop = await diceBackdropBox(page);
  const spreadBefore = (await sampleBoxContrast(page, beforeBoxes)) as number[];
  const standoutBefore = (await sampleBoxStandout(page, beforeBoxes, beforeBackdrop)) as number[];

  const hints = page.getByTestId("hint");
  const back = page.locator('[data-testid="checker"][data-color="white"][data-loc="13"]');
  const backCount = await back.count();
  expect(backCount, `[aspect: missingpiece] [needs: F03] ${noPieceInWords([13])} no piece on 13 to pick up`).toBeGreaterThan(0);
  await playerClickUntilShown(back.last(), hints);
  await expect.poll(async () => hints.count(), `[aspect: nohints] [needs: REQ-HINT/hint F03 F60 F59] ${seenMarker("I clicked the top piece of the stack")}`).toBeGreaterThan(0);
  await playerClick(hints.first());
  await expect
    .poll(async () => (await readState(page)).remainingDice.length, `[aspect: notused] [needs: F92 F45] ${seenMarker("I'd rolled a 3 and 5 and played one of them")} the move did not use up a die`)
    .toBe(1);
  // Any fade or slide the page plays on a used die has finished by now.
  await page.waitForTimeout(1_500);

  const after = await shownDice();
  expect(after.length, `[aspect: gone] [needs: F45] ${seenMarker(after.length ? `I count ${after.length} on the screen` : "there are no dice left on the screen")} after a move ${after.length} of the two dice are left on screen`).toBe(2);
  const afterBoxes = leftToRight(after);
  const afterBackdrop = await diceBackdropBox(page);
  const spreadAfter = (await sampleBoxContrast(page, afterBoxes)) as number[];
  const standoutAfter = (await sampleBoxStandout(page, afterBoxes, afterBackdrop)) as number[];
  // The die that faded most against its own look before, by EITHER measure:
  // it stands out less from what is behind it, or its face and number drew
  // closer together. Fading by either measure counts; only when neither shows
  // fading may the check say the die did not fade.
  const spreadRatio = (i: number) => spreadAfter[i] / Math.max(spreadBefore[i] ?? spreadAfter[i], 1e-6);
  const standoutRatio = (i: number) => {
    const a = standoutAfter[i];
    const b = standoutBefore[i];
    if (a == null || b == null) return 1;
    return a / Math.max(b, 1e-6);
  };
  const fadeRatio = (i: number) => Math.min(spreadRatio(i), standoutRatio(i));
  const most = spreadAfter.map((_, i) => i).reduce((m, i) => (fadeRatio(i) < fadeRatio(m) ? i : m), 0);
  const faintest = fadeRatio(most);
  const sa = (standoutAfter[most] ?? 0).toFixed(2);
  const sb = (standoutBefore[most] ?? 0).toFixed(2);
  const pa = (spreadAfter[most] ?? 0).toFixed(2);
  const pb = (spreadBefore[most] ?? 0).toFixed(2);
  // No change a player could see (under a twentieth) is the player's "looks the
  // same"; a die dimmed, but by less than the fifth that reads as greyed out, is
  // a measurement near its limit, told by the team with the numbers.
  expect(
    faintest <= 0.95,
    `[aspect: grey] [needs: F45] after a move no die is fainter than before: the most changed die stands out ${sa} from the panel against ${sb} before it, and its number stands out ${pa} against ${pb} before it`,
  ).toBe(true);
  expect(
    faintest <= 0.8,
    `[aspect: slight] [needs: F45] the die just played still shows at ${Math.round(100 * faintest)}% of the strength it had before the move`,
  ).toBe(true);
});

// ── F99: a button lights up only when it can be used ─────────────────────────
// The spec's colours for a button that can't be used (pieces/05) were read at the start of
// a game only (P509). Run 1798127108 lit Undo before a piece had moved and End Turn right
// after the opening roll. Which can be used, when: Roll at a roll, Double before the roll
// (canDouble), Undo once a move was played this turn, End Turn once the turn is over
// (chunk-03). That a button lights when it CAN be used is each button's own check.
test("[F99] REQ-BUTTONS — nothing lights up before it can be used", async ({ page }) => {
  test.setTimeout(90_000);
  const NAMES = { rollBtn: "Roll", doubleBtn: "Double", undoBtn: "Undo", endTurnBtn: "End Turn" } as const;
  type Button = keyof typeof NAMES;
  const LIT = [74, 163, 255], GREY = [44, 62, 82];
  const seen: string[] = [];
  // The five are on screen from the start (spec, piece 5), and one that can't be used is grey,
  // not gone: run 1798221728 hid Roll and Double for the whole of the computer's turn, and a
  // player's panel jumped about while no check looked.
  const gone: string[] = [];
  const look = async (when: string, off: Button[]) => {
    const all = Object.entries({ ...NAMES, newGameBtn: "New Game" });
    const there = await Promise.all(all.map(([id]) => page.getByTestId(id).first().isVisible().catch(() => false)));
    const away = all.filter((_, i) => !there[i]).map(([, name]) => name);
    if (away.length) gone.push(`${listInWords(away)} ${away.length > 1 ? "weren't" : "wasn't"} there ${when}`);
    const boxes = await Promise.all(off.map((id) => page.getByTestId(id).boundingBox().catch(() => null)));
    const faces = await sampleBoxMedianColour(page, boxes);
    const apart = (a: number[], b: number[]) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
    const lit = off.filter((_, i) => faces[i] && apart(faces[i]!, LIT) < apart(faces[i]!, GREY)).map((id) => NAMES[id]);
    if (lit.length) seen.push(`${lit.join(" and ")} ${lit.length > 1 ? "were" : "was"} lit ${when}`);
  };
  const playOne = async () => {
    const left = (await readState(page)).remainingDice;
    await waitForBoardSettled(page).catch(() => undefined);
    const hints = page.getByTestId("hint");
    expect(
      await pickUpAPiece(page, hints),
      `[aspect: nohints] [needs: F03 F45 F59] ${seenMarker(`with ${diceInWords(left)} to play, I clicked every piece that could move and nothing showed where it could go`)} no checker could be picked up`,
    ).toBe(true);
    await playTheHint(page, hints.first(), "[needs: F45 F59]");
    await waitForBoardSettled(page).catch(() => undefined);
  };

  await openApp(page);
  await postJson<ApiState>(page, "/api/new", { difficulty: "easy" });
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [5, 3] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await rollAndCheck(page, [5, 3], () => clickOpeningRoll(page));
  await page.waitForTimeout(1_000);
  await look("right after I rolled, before I'd moved anything", ["rollBtn", "doubleBtn", "undoBtn", "endTurnBtn"]);
  await playOne();
  await look("with one of my two numbers still to play", ["rollBtn", "doubleBtn", "endTurnBtn"]);
  await playOne();
  await look("with both my numbers played", ["rollBtn", "doubleBtn"]);
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [2, 1] });
  await press(page.getByTestId("endTurnBtn"), "[aspect: noend] [needs: F47] End Turn was not available with nothing left to play");
  await page.waitForTimeout(400);
  await look("while the computer was taking its turn", ["rollBtn", "doubleBtn", "undoBtn", "endTurnBtn"]);
  await expect
    .poll(async () => { const s = await readState(page); return s.turn === "white" && s.phase === "roll"; }, { message: "[aspect: noback] [needs: F88] the computer's turn never came back", timeout: 15_000 })
    .toBe(true);
  await expect(page.getByTestId("rollBtn"), `[aspect: noroll] [needs: F88] ${seenMarker("after the computer had played its turn")} Roll never came back after the computer's turn`).toBeEnabled({ timeout: 10_000 });
  await page.waitForTimeout(500);
  await look("before I'd rolled", ["undoBtn", "endTurnBtn"]);
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [4, 2] });
  await rollAndCheck(page, [4, 2], () => page.getByTestId("rollBtn").click());
  await page.waitForTimeout(1_000);
  await look("right after a later roll, before I'd moved anything", ["rollBtn", "doubleBtn", "undoBtn", "endTurnBtn"]);
  // The one with no aspect first: the report keeps a second finding only when it names one (lib/frontend.mjs).
  expect.soft(seen.length, `${seen.length ? seenMarker(seen.join(", ")) : ""} ${seen.join(", ") || "none"}`).toBe(0);
  expect(gone.length, `[aspect: gone] ${gone.length ? seenMarker(gone.join(", ")) : ""} ${gone.join(", ") || "none"}`).toBe(0);
});

// ── F97: a later roll in the roller's own colour ─────────────────────────────
// F61 judges the OPENING pair only; nothing judged a later roll, so a build
// that drew one pale and one dark die after the opening passed silently. This
// plays a later WHITE roll and a later COMPUTER roll, attributes each from the
// game's own state (lastRoll.owner — never the message line), and reads the two
// dice from the PICTURE: each die's fill against a white and a black piece.
test("[F97] REQ-DICE-COLOUR — later rolls show the roller's own dice in the roller's colour", async ({ page }) => {
  test.setTimeout(60_000);
  await openApp(page);

  const visibleDice = () =>
    page.getByTestId("die").evaluateAll((els) =>
      els
        .filter((el) => (el as HTMLElement).checkVisibility())
        .map((el) => {
          const r = el.getBoundingClientRect();
          return { x: r.x, y: r.y, width: r.width, height: r.height };
        }),
    );

  // The first fully on-screen piece of each side, as drawn — the paint the dice
  // are judged against. Never a data-owner tag and never a stylesheet value.
  const pieceBox = async (colour: "white" | "black") => {
    const boxes = await page.locator(`[data-testid="checker"][data-color="${colour}"]`).evaluateAll((els) =>
      els
        .filter((el) => (el as HTMLElement).checkVisibility())
        .map((el) => {
          const r = el.getBoundingClientRect();
          return { x: r.x, y: r.y, width: r.width, height: r.height };
        })
        .filter(
          (r) =>
            r.width > 8 && r.height > 8 && r.x >= 0 && r.y >= 0 && r.x + r.width <= innerWidth && r.y + r.height <= innerHeight,
        ),
    );
    return boxes[0] ?? null;
  };

  const dist = (a: number[], b: number[]) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);

  const judgeRoll = async (when: string) => {
    // WHO ROLLED comes from the game's own state, never the message line.
    const st = await readState(page);
    const owner = st.lastRoll?.owner;
    expect(
      owner === "white" || owner === "black",
      `[setup] [needs: REQ-STATE/state.lastRoll] ${when}: the game's own state says lastRoll.owner is ${JSON.stringify(owner)}, so this check cannot name the side whose colour the dice must match — a grader/attribution problem, never a skip`,
    ).toBe(true);
    const roller = owner as "white" | "black";

    const dice = await visibleDice();
    expect(
      dice.length,
      `[aspect: dice] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(dice.length ? `${when} I count ${dice.length}` : `${when} there are none`)} ${when}: the screen shows ${dice.length} dice, not the roller's two`,
    ).toBe(2);

    // A build may draw its dice with a fading roll animation (a `die rolling`
    // class that starts them see-through for ~0.6 s), and the colour and the
    // "played" state below are read off each die's computed style. Read only once
    // the dice have settled on the picture: a die caught mid-fade reads as already
    // played. Dice that never settle are F93's finding, never a guess made here.
    expect(
      await waitForDiceSettled(page),
      "[aspect: dicemoving] [needs: F93] the dice never held still after the roll",
    ).toBe(true);

    // A die the HUMAN has already played is faded (`.die.used`, opacity .32) and
    // its colour is no longer its own. The computer's own dice render faded from
    // the moment they appear (renderDice(s.aiDice, [], "ai")), so a fade there is
    // the normal look — only a faded die on the human's roll is judged. Whether
    // it was really played is the game's OWN state (remaining dice shorter than
    // the roll, or the roll gone), never the fade alone: played → looked too
    // late (setup alarm); unplayed and faded → the build's fault, told.
    if (roller === "white") {
      const played = await page.getByTestId("die").evaluateAll((els) =>
        els
          .filter((el) => (el as HTMLElement).checkVisibility())
          .filter((el) => Number.parseFloat(getComputedStyle(el as HTMLElement).opacity) < 0.9).length,
      );
      const now = await readState(page);
      // Same dice-only rule as F61: a die left the roll (remainingDice shorter than
      // dice) or the roll is gone (dice cleared). The turn is not used — the opening
      // hands the turn to black by right of the throw before any die is played.
      const alreadyPlayed = now.dice.length === 0 || now.remainingDice.length < now.dice.length;
      if (alreadyPlayed) {
        expect(
          played,
          `[setup] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${when}: the dice were already played (faded) when the check looked, so their colour can no longer be read — the grader looked too late`,
        ).toBe(0);
      } else {
        expect(
          played,
          `[aspect: faded] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(played === 1 ? "one of the two" : "both of them")} ${when}: the dice already look greyed out as if played before any was played: ${played} of the two dice read faded (opacity < 0.9) while the game's state says no die is spent`,
        ).toBe(0);
      }
    }

    const [whitePiece, blackPiece] = [await pieceBox("white"), await pieceBox("black")];
    expect(
      whitePiece !== null && blackPiece !== null,
      "[setup] [needs: REQ-RENDER/checker] expected a white and a black piece on the board to read",
    ).toBe(true);

    // ONE picture: both dice, the two piece paints and the panel behind the dice.
    const backdrop = await diceBackdropBox(page);
    const [dieAFill, dieBFill, whitePaint, blackPaint, backdropPaint] = await sampleBoxMedianColour(page, [...dice, whitePiece, blackPiece, backdrop]);
    expect(
      whitePaint !== null && blackPaint !== null,
      `[setup] [needs: REQ-RENDER/die REQ-RENDER/checker] ${when}: a piece paint did not read from the picture`,
    ).toBe(true);

    // Recover each die's face through its OWN effective opacity (own × ancestors),
    // never a fixed amount. The computer's dice render faded from birth — a dark
    // die fading into the dark panel is recovered to its dark face; a PALE die
    // faded the same way is recovered to its pale face and fails. At opacity 1
    // nothing changes, so a die faded by a filter or a colour swap is judged as
    // drawn.
    const alphas = await effectiveDieOpacities(page);
    // A faded die read without what shows through it reads as neither colour: never judged that way.
    expect(
      alphas.every((a) => a >= 0.99) || backdropPaint !== null,
      `[setup] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${when}: the dice are faded and nothing of the panel behind them could be read to see their own colour`,
    ).toBe(true);
    // A die has to be there before its colour can be. A faint one is too close to what is behind it to say.
    if (alphas.every((a) => a >= 0.99)) {
      const texts = await page.locator('[data-testid="die"]').evaluateAll((els) => els.filter((el) => (el as HTMLElement).checkVisibility()).map((el) => (el.textContent ?? "").trim()));
      const bodies = await dieBodies(page, dice);
      const noDice = noDiceInWords(bodies.map((b, i) => ({ ...b, text: texts[i] ?? "" })), blackPaint!);
      expect(noDice, `[aspect: bare] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same REQ-RENDER/checker] ${seenMarker(noDice ?? "")} ${when}: the dice are not drawn: ${JSON.stringify(bodies.map((b) => b.body))}`).toBeNull();
    }
    const likeBlack = (fill: number[]) => dist(fill, blackPaint!) < dist(fill, whitePaint!);
    const fills = [dieAFill, dieBFill].map((fill, i) =>
      fill && backdropPaint ? recoverFill(fill, backdropPaint, alphas[i] ?? 1) : fill,
    );
    // BOTH dice must read as the roller's colour — the opposite of F61, which
    // asks the opening pair to differ. A two-tone pair, a pair in the other
    // side's colour, or one off-colour die all fail here.
    const wrong = fills.filter((fill) => fill === null || likeBlack(fill) !== (roller === "black"));
    const read = (fill: number[] | null) =>
      fill === null ? "unread" : `rgb(${fill.join(",")}) reads ${likeBlack(fill) ? "dark" : "pale"}`;
    expect(
      wrong.length,
      `[brief] a roll after the opening did not show both dice in the rolling side's colour — [aspect: colour] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(`${roller === "white" ? "I" : "the computer"} rolled, and ${wrong.length === 1 ? "one of them isn't" : "neither of them is"}`)} ${when}: ${roller} rolled; the two dice's faces are ${read(fills[0])} and ${read(fills[1])}, against white pieces rgb(${whitePaint!.join(",")}) and black pieces rgb(${blackPaint!.join(",")})`,
    ).toBe(0);
  };

  // ── A later roll by the HUMAN: seeded at the player's roll, rolled by the
  // page's own /api/roll (lastRoll.owner "white"), then reloaded. ──
  await seedRolled(
    page,
    {
      points: startingPoints(),
      bar: { white: 0, black: 0 },
      off: { white: 0, black: 0 },
      cube: { value: 1, owner: null },
      message: "",
      turn: "white",
      phase: "roll",
      dice: [],
      remainingDice: [],
    },
    [3, 5],
  );
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await waitForBoardSettled(page).catch(() => undefined);
  await judgeRoll("on the roll after the opening");

  // ── A later roll by the COMPUTER, reached as a game reaches it: a finished turn of
  // the player's own and End Turn. Loaded instead (turn "black", phase "roll", then a
  // reload), run 1798158425's page never moved: its own play waits in phase "move"
  // until the dice are thrown, a state the spec leaves to it. Every check of its real
  // turn passed, and this setup stopped the run on a GRADER ALARM. The roll is known by
  // its faces changing, not by a call: a server may play the computer's whole turn
  // inside End Turn. Easy never doubles, and the queued 6-5 is not the player's 3-1. ──
  await playOwnFinishedTurn(page);
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await postJson<ApiState>(page, "/api/debug/roll", { dice: [6, 5] });
  const endTurn = page.getByTestId("endTurnBtn");
  await expect(endTurn, "[aspect: noend] [needs: F47] End Turn was not available with nothing left to play").toBeEnabled();
  await waitForBoardSettled(page).catch(() => undefined);
  const mine = (await diceNow(page)).dice;
  await press(endTurn, "[aspect: noend] [needs: F47] End Turn was not available with nothing left to play");
  await expect
    .poll(
      async () => {
        const now = (await diceNow(page)).dice;
        return now !== "" && now !== mine;
      },
      { message: "[aspect: noairoll] [needs: F47] after End Turn the computer's dice never came up", timeout: 15_000, intervals: [50] },
    )
    .toBe(true);
  // Past the rolling placeholders (520 ms) and their shake (.5 s).
  await page.waitForTimeout(700);
  await expect
    .poll(async () => (await visibleDice()).length, {
      message: "[aspect: dice] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] [seen: the computer rolled and two dice never came up] the computer's roll left fewer than two dice on screen",
      timeout: 5_000,
    })
    .toBe(2);
  await judgeRoll("on the computer's roll after the opening");

  // ── Its turn over, and mine to roll: dice still up are the ones it threw, and a die that
  // has been played "greys out but keeps its colour" (chunk-04). Run 1798235249's page drew
  // every roll in the colour of whoever's turn it was, so the computer's black dice turned
  // white the moment the turn came back (F62's repainted is the same, the other way round).
  // A page that takes them away is as right as one that leaves them. ──
  await expect
    .poll(async () => { const s = await readState(page); return s.turn === "white" && s.phase === "roll"; }, { message: "[aspect: noback] [needs: F88] the computer's turn never came back", timeout: 20_000 })
    .toBe(true);
  // The server hands the turn back before the page has finished showing it: the player's
  // turn has come when Roll can be pressed.
  await expect(page.getByTestId("rollBtn"), `[aspect: noroll] [needs: F88] ${seenMarker("after the computer had played its turn")} Roll never came back after the computer's turn`).toBeEnabled({ timeout: 15_000 });
  await page.waitForTimeout(700);
  const left = await visibleDice();
  const [mine2, its2] = [await pieceBox("white"), await pieceBox("black")];
  const paints = left.length === 2 && mine2 && its2 ? await sampleBoxMedianColour(page, [...left, mine2, its2, await diceBackdropBox(page)]) : [];
  const solid = left.length === 2 ? await effectiveDieOpacities(page) : [];
  const white2 = paints[2], black2 = paints[3], behind = paints[4];
  const nowPale = paints.slice(0, 2).filter((fill, i) => {
    if (!fill || !white2 || !black2) return false;
    const own = behind ? recoverFill(fill, behind, solid[i] ?? 1) : fill;
    return dist(own, white2) < dist(own, black2);
  }).length;
  expect(
    nowPale,
    `[aspect: turned] [needs: REQ-RENDER/die REQ-TESTID/die REQ-DEBUG/debug.same] ${seenMarker(nowPale === 2 ? "both of them" : "one of them")} once the computer's turn was over ${nowPale} of the two dice it threw are drawn in the player's colour`,
  ).toBe(0);
});
