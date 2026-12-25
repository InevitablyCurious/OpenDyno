// ─────────────────────────────────────────────────────────────────────────────
// STACK DRAWING — how a tall stack looks, and which piece moves through it.
//
// Four faults no other check can see:
//
// F57 — a point holds more checkers than it can draw. The contract: a
// numbered point draws at most six pieces, and from seven up the top
// (farthest-from-edge) piece carries a [data-testid="checkerCount"] badge
// whose text is the integer total. Two aspects, two distinct faults: the cap
// (how many pieces are drawn) and the count (what the badge reads).
//
// F58 — WHICH piece leaves a stack. The contract: the top one, the farthest
// from the board's edge. Final positions cannot judge this — a stack draws at
// the same spots whichever of its pieces left — so the check follows the
// pieces themselves: the page's own elements, held before the move. When one
// of them is the piece now on the destination, it must be the one that sat on
// top. A page that draws every piece afresh after a move leaves nothing to
// follow, and is not judged: a position in the page's element list is no
// identity (run 1790661859's build rebuilt every point on each render).
//
// F59 — WHERE an arrival lands. The contract: the far end of the destination
// stack — the top, farthest from the edge — never slid in at the edge. The
// mover is followed the same way; on a bottom-row point the far end is the
// smallest y.
//
// F71 — HOW a point's pieces are spaced along it. The contract: a stack a
// player reads keeps an EVEN pitch — the reference steps every piece one
// checker-size from the last from two to five pieces, and at six compresses
// the step just enough (~6%) that the sixth still fits the point. F57 counts
// the pieces a stack draws, and F43 asks only that they are not collapsed
// onto one spot; neither sees the spacing. Both halves are judged as
// proportions of the candidate's own drawn pitches, never in px: a
// differently-sized but correct board still passes.
//
// Rows: the top row (points 13-24) stacks DOWN from the top edge, so the
// farthest-from-edge piece has the LARGEST y; the bottom row (1-12) stacks UP
// from the bottom edge, so the farthest-from-edge piece has the SMALLEST y.
// ─────────────────────────────────────────────────────────────────────────────

import { type Page } from "@playwright/test";
import { boardUp, expect, playerClickUntilShown, playMoveThroughServer, rollAndCheck, setupState, test } from "./fixtures.ts";
import { waitForBoardSettled } from "./board-geometry.ts";
import { seenMarker, clickedInWords, noPieceInWords } from "./player-words.ts";
import { leavesOut } from "../lib/harness.ts";

interface ApiState {
  legalMoves: { from: number; to: number; die: number }[];
  remainingDice?: number[];
}

async function postJson<T>(page: Page, path: string, data: unknown = {}): Promise<T> {
  const response = await page.request.post(path, { data });
  expect(response.ok(), `POST ${path} failed (${response.status()})`).toBeTruthy();
  return (await response.json()) as T;
}

async function readState(page: Page): Promise<ApiState> {
  return postJson<ApiState>(page, "/api/state", {});
}

function emptyPoints(): number[] {
  return new Array(26).fill(0);
}

test("[F58] REQ-GEOMETRY — the top piece slides away", async ({ page }) => {
  await page.goto("/");
  await boardUp(page, "when I opened the game");

  // The opening position with the roll fixed to 2-1, as F45 sets it: the back
  // piece on 13 has one move, to the empty 11 (black holds 12).
  await postJson(page, "/api/new", {});
  await postJson(page, "/api/debug/roll", { dice: [2, 1] });
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  // A Roll shut at the start of a game is F61's finding, not this check's.
  const canRoll = await page.getByTestId("rollBtn").click({ trial: true, timeout: 5_000 }).then(() => true, () => false);
  expect(canRoll, `[aspect: noroll] [needs: F61] ${seenMarker("at the start of a game")} the Roll button could not be clicked at the start of a game`).toBe(true);
  await rollAndCheck(page, [2, 1], () => page.getByTestId("rollBtn").click());
  await expect
    .poll(async () => page.getByTestId("die").count(), `[aspect: nodice] [needs: REQ-RENDER/die F61] ${seenMarker("none came up")} no dice showed after the roll`)
    .toBeGreaterThanOrEqual(2);

  const before = await readState(page);
  expect(before.legalMoves.some((m) => m.from === 13 && m.to === 11), `[aspect: missingmove] [needs: G03 G31] ${leavesOut(before, "13 to 11 with the 2")}`).toBe(true);

  // The pieces on 13 before the move, held in the page. Point 13 is a
  // top-row point: the stack grows down from the top edge, so the top piece —
  // the farthest from the edge, the one a player lifts — has the LARGEST y.
  const held = await page.evaluate(() => {
    const els = [...document.querySelectorAll('[data-testid="checker"][data-color="white"][data-loc="13"]')] as HTMLElement[];
    if (els.length === 0) return 0;
    const top = els.reduce((a, b) => (b.getBoundingClientRect().y > a.getBoundingClientRect().y ? b : a));
    (window as unknown as { __stack13: unknown }).__stack13 = { top, rest: els.filter((el) => el !== top) };
    return els.length;
  });
  expect(held, `[aspect: missingpiece] [needs: P701] ${noPieceInWords([13])} the opening position drew no white checker on point 13`).toBeGreaterThan(0);

  const hints = page.getByTestId("hint");
  const back = page.locator('[data-testid="checker"][data-color="white"][data-loc="13"]');
  const backCount = await back.count();
  // A click that cannot land is CLICK MISSED's (playerClick). Clicks that land and
  // bring up no hint are this step's: playerClickUntilShown returns after eight
  // tries without throwing, so the poll below is where the player's "I tapped it
  // over and over" is measured (2026-11-25 C21 review: the aspect sat on the
  // click's catch, where CLICK MISSED always spoke first).
  await playerClickUntilShown(back.last(), hints);
  await expect
    .poll(async () => hints.count(), `[aspect: nohints] [needs: REQ-HINT/hint F60] ${seenMarker("I clicked my piece on 13 over and over and nothing showed where it could go")} the back piece was tapped eight times and no hint came up`)
    .toBeGreaterThan(0);

  // Click where the piece will sit — F45's own click: point 11's spot in the
  // bottom row, whose stacks start at the bottom edge, so the first piece of
  // a stack there is its lowest.
  const spot = await page.evaluate(() => {
    const point = document.querySelector('[data-testid="point"][data-point="11"]');
    if (!point) return null;
    const firsts: number[] = [];
    for (let p = 1; p <= 12; p++) {
      const stack = [...document.querySelectorAll(`[data-testid="checker"][data-loc="${p}"]`)].map((el) => {
        const r = el.getBoundingClientRect();
        return r.y + r.height / 2;
      });
      if (stack.length > 0) firsts.push(Math.max(...stack));
    }
    if (firsts.length === 0) return null;
    firsts.sort((a, b) => a - b);
    const box = point.getBoundingClientRect();
    return { x: box.x + box.width / 2, y: firsts[Math.floor(firsts.length / 2)] };
  });
  expect(spot, `[aspect: nopoint] [needs: P303 P701] ${seenMarker("point 11")} the board drew no point 11, and no bottom-row stack to aim the click at`).not.toBeNull();
  await page.mouse.click(spot!.x, spot!.y);

  await expect
    .poll(async () => page.locator('[data-testid="checker"][data-color="white"][data-loc="11"]').count(), {
      message: `[aspect: arrived] [needs: F45] ${clickedInWords(13, 11)} the click where the piece could go played no move — no white checker carries data-loc 11`,
      timeout: 3_000,
    })
    .toBeGreaterThan(0);

  // Which held piece is now on 11: the top one, another one, or none — a page
  // that draws every piece afresh leaves none to follow, and is not judged.
  await waitForBoardSettled(page);
  const moved = await page.evaluate(() => {
    const held = (window as unknown as { __stack13: { top: HTMLElement; rest: HTMLElement[] } }).__stack13;
    const onEleven = (el: HTMLElement) => el.isConnected && el.dataset.loc === "11";
    if (onEleven(held.top)) return "top";
    return held.rest.some(onEleven) ? "other" : "unfollowed";
  });
  expect(moved, "a piece other than the top of the stack on 13 is the one that moved to 11").not.toBe("other");
});

test("[F59] REQ-GEOMETRY — a piece lands at the far end", async ({ page }) => {
  await page.goto("/");
  await boardUp(page, "when I opened the game");

  // A crafted position: one white on 11, one on 13, fifteen per side, black
  // out of the way on its opening points. White is at the START of their turn,
  // so the 6-2 is rolled through the page and its 6 played through the server
  // (24→18): the move history is real, for a build that recomputes the
  // remaining dice from what it has played. The 2 that is left gives the piece
  // on 13 exactly one move — onto the point that ALREADY holds a white checker.
  const points = emptyPoints();
  points[5] = 5;
  points[6] = 3;
  points[8] = 3;
  points[11] = 1;
  points[13] = 1;
  points[24] = 2;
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
    dice: [],
    remainingDice: [],
    message: "",
  });
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await page.request.post("/api/debug/roll", { data: { dice: [2, 6] } });
  await rollAndCheck(page, [2, 6], () => page.getByTestId("rollBtn").click());
  // Play the 6 through the server (24→18), leaving the 2 — white to move with a
  // 2 left to play: the piece on 13 has one move, onto 11.
  await playMoveThroughServer(page, { from: 24, to: 18, die: 6 });
  await page.reload();
  await boardUp(page, "after I reloaded the page");

  const before = await readState(page);
  expect(
    [...(before.remainingDice ?? [])].sort((a, b) => a - b),
    `the 6 played through the server as 24→18 is still unspent: the dice left to play read ${JSON.stringify(before.remainingDice)} where only the 2 may be left`,
  ).toEqual([2]);
  expect(before.legalMoves.some((m) => m.from === 13 && m.to === 11), `[aspect: missingmove] [needs: G03] ${leavesOut(before, "13 to 11 with the 2")}`).toBe(true);

  // The mover and the piece already on 11, held in the page.
  const held = await page.evaluate(() => {
    const mover = document.querySelector('[data-testid="checker"][data-color="white"][data-loc="13"]');
    const resident = document.querySelector('[data-testid="checker"][data-color="white"][data-loc="11"]');
    (window as unknown as { __arrival: unknown }).__arrival = { mover, resident };
    return [...(mover ? [] : [13]), ...(resident ? [] : [11])];
  });
  expect(held.length === 0, `[aspect: missingpiece] [needs: P701] ${noPieceInWords(held)} the position's pieces on ${held.join(" and ")} were not drawn`).toBe(true);

  const hints = page.getByTestId("hint");
  const piece = page.locator('[data-testid="checker"][data-color="white"][data-loc="13"]');
  // As in F58: a click that cannot land is CLICK MISSED's; clicks that land and
  // bring up no hint are told here.
  await playerClickUntilShown(piece.last(), hints);
  await expect
    .poll(async () => hints.count(), `[aspect: nohints] [needs: REQ-HINT/hint F60] ${seenMarker("with a 2 left to play, I clicked my piece on 13 over and over and nothing showed where it could go")} the piece on 13 was tapped eight times and no hint came up`)
    .toBeGreaterThan(0);

  // Play 13→11 by clicking the hint drawn over point 11. The point already
  // holds a checker, so the arrival spot — and the hint that plays it — sits
  // at the FAR end of that stack, not at the edge spot F45 aims at on an
  // empty point. With no hint tagged over the point, fall back to the far-end
  // spot itself: one checker-height farther from the bottom edge than the
  // piece already there.
  const dest = await page.evaluate(() => {
    const point = document.querySelector('[data-testid="point"][data-point="11"]');
    if (!point) return null;
    const pb = point.getBoundingClientRect();
    const hint = [...document.querySelectorAll('[data-testid="hint"]')].find((h) => {
      const r = h.getBoundingClientRect();
      const cx = r.x + r.width / 2;
      const cy = r.y + r.height / 2;
      return cx >= pb.x && cx <= pb.x + pb.width && cy >= pb.y && cy <= pb.y + pb.height;
    });
    if (hint) {
      const r = hint.getBoundingClientRect();
      return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
    }
    const stack = [...document.querySelectorAll('[data-testid="checker"][data-loc="11"]')].map((el) =>
      el.getBoundingClientRect(),
    );
    if (stack.length === 0) return null;
    // Bottom row: the far end of the stack is the smallest y.
    const far = stack.reduce((a, b) => (b.y < a.y ? b : a));
    return { x: pb.x + pb.width / 2, y: far.y + far.height / 2 - far.height };
  });
  expect(dest, `[aspect: nopoint] [needs: P303 P701 F03] ${seenMarker("point 11")} the board drew no point 11, no hint over it, and no tagged checker on it`).not.toBeNull();
  await page.mouse.click(dest!.x, dest!.y);

  await expect
    .poll(async () => page.locator('[data-testid="checker"][data-color="white"][data-loc="11"]').count(), {
      message: `[aspect: arrived] [needs: F45] ${clickedInWords(13, 11)} the click on point 11 played no move — 11 never gained the arriving checker`,
      timeout: 3_000,
    })
    .toBeGreaterThanOrEqual(2);

  // Read the geometry only once the arrival has finished sliding into place.
  // Point 11 is a BOTTOM-row point: the stack grows up from the bottom edge,
  // so the far end is the SMALLEST y. When both held pieces are still the ones
  // on 11 the arrival must sit farther from the edge; a page that drew them
  // afresh leaves nothing to follow, and is not judged.
  await waitForBoardSettled(page);
  const landed = await page.evaluate(() => {
    const { mover, resident } = (window as unknown as { __arrival: { mover: HTMLElement; resident: HTMLElement } }).__arrival;
    const on = (el: HTMLElement) => el.isConnected && el.dataset.loc === "11";
    if (!on(mover) || !on(resident)) return "unfollowed";
    return mover.getBoundingClientRect().y < resident.getBoundingClientRect().y ? "far end" : "at the edge";
  });
  expect(landed, "the piece that arrived on 11 lands at the edge, below the piece already there").not.toBe("at the edge");
});
