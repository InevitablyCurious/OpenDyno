import { type Locator, type Page } from "@playwright/test";
import { boardUp, expect, pickUpAPiece, playerClick, playerClickUntilShown, rollAndCheck, settledHintPositions, setupState, test } from "./fixtures.ts";
import { BASE_URL, SETUP_REFUSED } from "../lib/harness.ts";
import { readDrawnBoard, readPointBoxes } from "./board-geometry.ts";
import { pointsInWords, seenMarker, timesInWords } from "./player-words.ts";

function emptyPts() {
  return new Array(26).fill(0);
}

function fullState(partial: Record<string, any> = {}) {
  const base = {
    points: emptyPts(),
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "move",
    dice: [] as number[],
    remainingDice: [] as number[],
    cube: { value: 1, owner: null as "white" | "black" | null },
    difficulty: "medium",
    score: { white: 0, black: 0 },
    winner: null as "white" | "black" | null,
    winType: null as "single" | "gammon" | "backgammon" | null,
    pointsWon: 0,
    doubleOfferedBy: null as "white" | "black" | null,
    message: "",
  };

  return {
    ...base,
    ...partial,
    points: Array.isArray(partial.points) ? [...partial.points] : [...base.points],
    bar: { ...base.bar, ...(partial.bar ?? {}) },
    off: { ...base.off, ...(partial.off ?? {}) },
    dice: Array.isArray(partial.dice) ? [...partial.dice] : [...base.dice],
    remainingDice: Array.isArray(partial.remainingDice)
      ? [...partial.remainingDice]
      : [...base.remainingDice],
    cube: { ...base.cube, ...(partial.cube ?? {}) },
    score: { ...base.score, ...(partial.score ?? {}) },
  };
}

async function postDebugState(page: Page, partial: Record<string, any>) {
  await setupState(page, fullState(partial));
}

async function postDebugRoll(page: Page, dice: number[]) {
  const response = await page.request.post("/api/debug/roll", {
    data: { dice },
  });
  if (!response.ok()) {
    throw new Error(`${SETUP_REFUSED}: /api/debug/roll answered HTTP ${response.status()}`);
  }
}

async function fetchState(page: Page) {
  const response = await page.request.post("/api/state", { data: {} });
  expect(response.ok(), `POST /api/state failed (${response.status()})`).toBe(true);
  return response.json();
}

// A piece on the bar is drawn on the bar (class C01, 2026-12-01): proof run 1796164819's
// page tagged a white checker data-loc="bar" but drew it in the board's top-left corner,
// over the computer's stack on 13, with the bar strip empty. F10 counted the tag, passed
// "on the bar", and told "I clicked my checker on the bar and no hints appeared" three
// rounds — a click that landed on the point under it. Where it is drawn is read against
// the bar's paint (readDrawnBoard), and said in a player's words; null when it sits on
// the bar or there is nothing to judge (no bar paint, no box: other steps tell those).
async function whereOffTheBar(page: Page, piece: Locator): Promise<string | null> {
  const board = await readDrawnBoard(page);
  const box = await piece.first().boundingBox();
  if (!box || !board.bar.present) return null;
  const cx = box.x + box.width / 2;
  const cy = box.y + box.height / 2;
  const slack = Math.max(4, box.width * 0.25);
  if (cx >= board.bar.x - slack && cx <= board.bar.x + board.bar.width + slack) return null;
  const row = cy < board.middleLine ? "top" : "bottom";
  const side = cx < board.bar.x + board.bar.width / 2 ? "left" : "right";
  return `it's drawn at the ${row} ${side} of the board instead`;
}

test("[F10] REQ-BAR — bar re-entry visual", async ({ page }) => {
  await page.goto("/");
  await boardUp(page, "when I opened the game");

  const points = emptyPts();
  points[6] = 14;
  points[13] = -15;

  await postDebugState(page, {
    points,
    bar: { white: 1, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
  });
  await postDebugRoll(page, [3, 5]);

  await page.reload();
  const rollBtn = page.locator('[data-testid="rollBtn"]');
  await expect(rollBtn, "[aspect: rollbutton] the Roll button is not on screen after the page is reloaded with the dice queued").toBeVisible();
  await rollAndCheck(page, [3, 5], () => rollBtn.click());

  const whiteBarChecker = page.locator(
    '[data-testid="checker"][data-color="white"][data-loc="bar"]',
  );
  await expect(whiteBarChecker, "[aspect: onbar] [needs: P901] the player's piece on the bar is not drawn there").toHaveCount(1);
  const away = await whereOffTheBar(page, whiteBarChecker);
  expect(away, `[aspect: offbar] [needs: P901] ${away ? seenMarker(away) : ""} the player's piece on the bar is drawn away from the bar`).toBeNull();
  // The roll animates before the state is applied: wait for the dice to stop
  // changing so the bar checker is clickable when we click it.
  await expect
    .poll(async () => {
      const dice = page.locator('[data-testid="die"]');
      if ((await dice.count()) < 2) return false;
      const a = await dice.evaluateAll((els) => els.map((el) => el.innerHTML).join("|"));
      await page.waitForTimeout(200);
      const b = await dice.evaluateAll((els) => els.map((el) => el.innerHTML).join("|"));
      return a === b;
    }, "[aspect: dicemoving] [needs: F93] the dice never held still after the roll")
    .toBe(true);
  const hints = page.locator('[data-testid="hint"]');
  // Clicked again until hints show, as a player clicks again: a click landing
  // while the roll still redraws the board is wiped by the redraw. The golden
  // failed here twice under the image's parallel workers (rebuilds at 547e701
  // and 9a0c86e), and a check that fails the reference can tell a correct
  // build its bar piece showed no hints.
  await playerClickUntilShown(whiteBarChecker, hints);
  // None at all is one complaint; one too few or too many is another, with the number.
  await expect(hints.first(), "[aspect: hints] [needs: F03] a click on the piece on the bar brought up no hint").toBeAttached();
  const shown = await expect(hints).toHaveCount(2).then(() => 2, () => hints.count());
  expect(shown, `[aspect: hintnumber] [needs: F03] ${seenMarker(`I'd rolled a 3 and a 5, both could bring it in, and I count ${shown}`)} the piece on the bar has ${shown} hints for its two ways in`).toBe(2);
  // Where they are drawn, judged as F75 judges a piece on a point: the point
  // under each hint's centre is one the piece can come in on. The operator, playing
  // run 1795117307's build (2026-11-19): "one of the pieces was sent to the
  // bar. when i clicked to move the piece the hint shows on the bar" — its page
  // drew every entry hint on the bar itself, and no check looked at where.
  const entries = new Set<number>(
    ((await fetchState(page)).legalMoves as { from: number; to: number }[]).filter((m) => m.from === 0).map((m) => m.to),
  );
  const boxes = await readPointBoxes(page);
  const centres = await hints.evaluateAll((els) =>
    els
      .filter((el) => (el as HTMLElement).checkVisibility())
      .map((el) => {
        const r = el.getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
      }),
  );
  const wrongSpots = centres
    .map((h) => boxes.find((pt) => h.x >= pt.x && h.x <= pt.x + pt.width && h.y >= pt.y && h.y <= pt.y + pt.height)?.num ?? null)
    .filter((at) => at === null || !entries.has(at));
  const wrongPoints = wrongSpots.filter((at): at is number => at !== null);
  const astray = wrongSpots.map((at) => (at === null ? "no point" : `point ${at}`));
  expect(
    astray,
    `[aspect: entryhint] [needs: F03] ${seenMarker(wrongPoints.length ? `I saw one on ${pointsInWords(wrongPoints)}` : "one wasn't on any point")} the bar piece's hints sit on ${astray.join(", ")}, not on the points it can come in on (${[...entries].join(", ")})`,
  ).toEqual([]);
  await playerClick(hints.first());

  await expect(whiteBarChecker, "[aspect: reentry] [needs: F03 F45]").toHaveCount(0);
  const state = await fetchState(page);
  expect(state.bar.white, "[aspect: barheld] [needs: G06] the server still holds the piece on the bar").toBe(0);

  await expect
    .poll(async () => {
      const on20 = await page
        .locator('[data-testid="checker"][data-color="white"][data-loc="20"]')
        .count();
      const on22 = await page
        .locator('[data-testid="checker"][data-color="white"][data-loc="22"]')
        .count();
      return on20 + on22;
    }, "[aspect: reentry] [needs: G06] the piece came in on neither 20 nor 22")
    .toBeGreaterThan(0);

  // The landing point takes the click too, away from the hint: "with a piece picked up,
  // clicking anywhere in the column of a point it can move to plays that move", and a piece on
  // the bar is a piece picked up like any other. 20 and 22 stand in the top row, whose stacks
  // and hints start at the top edge, so the far end of the column is bare.
  await postDebugState(page, { points, bar: { white: 1, black: 0 }, off: { white: 0, black: 0 }, turn: "white", phase: "roll", dice: [], remainingDice: [] });
  await postDebugRoll(page, [3, 5]);
  await page.reload();
  await boardUp(page, "after I reloaded the page");
  await rollAndCheck(page, [3, 5], () => rollBtn.click());
  await playerClickUntilShown(whiteBarChecker, hints);
  await expect(hints.first(), "[aspect: hints] [needs: F03] a click on the piece on the bar brought up no hint").toBeAttached();
  const column = (await readPointBoxes(page)).find((pt) => pt.num === 22);
  expect(column, `[aspect: nopoint] [needs: REQ-TESTID/point F03] ${seenMarker("point 22")}`).toBeDefined();
  await page.mouse.click(column!.x + column!.width / 2, column!.y + column!.height * 0.8);
  const cameIn = await expect
    .poll(async () => (await fetchState(page)).bar.white, { timeout: 3_000 })
    .toBe(0)
    .then(() => true, () => false);
  expect(cameIn, "[aspect: landing] [needs: F45] a click on point 22, away from the hint, did not bring the piece in off the bar").toBe(true);
});

test("[F12] REQ-NEWGAME — the win is announced", async ({ page }) => {
  await page.goto("/");
  await boardUp(page, "when I opened the game");

  const points = emptyPts();
  points[13] = -13;

  await postDebugState(page, {
    points,
    bar: { white: 0, black: 0 },
    off: { white: 15, black: 2 },
    turn: "white",
    phase: "gameover",
    winner: "white",
    winType: "single",
    message: "You win!",
  });

  await page.reload();
  await boardUp(page, "after I reloaded the page");

  // A player is told nothing announced the win only when nothing on the page
  // did — the banner or the end pop-up. A pop-up saying "You win" over a banner
  // that doesn't is the brief's banner wording, the team's to tell: one line for
  // both told such a build "there's no win message or victory popup".
  // Capitals are not the player's concern: "You win!" says it as well as "Win".
  const modalOverlay = page.locator('[data-testid="modalOverlay"]');
  const popupShown = () => modalOverlay.isVisible().catch(() => false);
  const banner = () => page.locator('[data-testid="message"]').innerText().catch(() => "");
  const popupTitle = async () =>
    (await popupShown()) ? await page.locator('[data-testid="modalTitle"]').innerText().catch(() => "") : "";
  // Announced is anything a player reads as their win: the player is white, so
  // "White wins!" tells them as plainly as "You win" (the brief's exact words
  // are the banner aspect below, the team's).
  await expect
    .poll(async () => /\bwin|\bwon\b|victor/i.test(await banner()) || /win/i.test(await popupTitle()), "the win was not announced on the page")
    .toBe(true);
  if (await popupShown()) {
    await expect(page.locator('[data-testid="modalTitle"]'), "[aspect: popup] the end pop-up's title does not say win").toContainText(/win/i);
  }
  const said = await banner();
  expect(/you win/i.test(said), `[aspect: banner] the win banner (message) reads "${said.trim()}", not "You win"`).toBe(true);
});

test("[F22] REQ-NEWGAME — board resets for the next game", async ({ page }) => {
  await page.goto("/");
  await boardUp(page, "when I opened the game");

  const points = emptyPts();
  points[13] = -13;

  await postDebugState(page, {
    points,
    bar: { white: 0, black: 0 },
    off: { white: 15, black: 2 },
    turn: "white",
    phase: "gameover",
    winner: "white",
    winType: "single",
    message: "You win!",
  });

  await page.reload();
  // New Game as a player reaches it: the end pop-up's own button when the
  // pop-up is up, else the page's. Run 1793780359's pop-up covered newGameBtn,
  // a forced click landed on the pop-up, and the player would have been told
  // the board never reset — its pop-up's New Game reset all 30.
  const inPopup = page.getByTestId("modalBtns").getByRole("button", { name: /new game/i });
  if (await inPopup.isVisible().catch(() => false)) await inPopup.click();
  else await page.locator('[data-testid="newGameBtn"]').click({ force: true });

  // Each part of the reset is its own line: the pieces back where a game starts,
  // the end pop-up out of sight (what a player sees) and the brief's hidden class
  // on it (what the team's software reads). One hedged line for all of them told
  // builds "the pieces are still where the last game left them, or the victory
  // popup is still open" when only one was true, or neither to a player.
  const reset = "[aspect: pieces] after New Game the pieces are not in the starting position";
  await expect(page.locator('[data-testid="checker"]'), reset).toHaveCount(30);
  await expect(
    page.locator('[data-testid="checker"][data-color="white"][data-loc="24"]'),
    reset,
  ).toHaveCount(2);
  await expect(
    page.locator('[data-testid="checker"][data-color="white"][data-loc="13"]'),
    reset,
  ).toHaveCount(5);
  await expect(
    page.locator('[data-testid="checker"][data-color="white"][data-loc="8"]'),
    reset,
  ).toHaveCount(3);
  await expect(
    page.locator('[data-testid="checker"][data-color="white"][data-loc="6"]'),
    reset,
  ).toHaveCount(5);
  await expect(
    page.locator('[data-testid="checker"][data-color="black"][data-loc="1"]'),
    reset,
  ).toHaveCount(2);
  await expect(
    page.locator('[data-testid="checker"][data-color="black"][data-loc="12"]'),
    reset,
  ).toHaveCount(5);
  await expect(
    page.locator('[data-testid="checker"][data-color="black"][data-loc="17"]'),
    reset,
  ).toHaveCount(3);
  await expect(
    page.locator('[data-testid="checker"][data-color="black"][data-loc="19"]'),
    reset,
  ).toHaveCount(5);

  const overlay = page.locator('[data-testid="modalOverlay"]');
  await expect(overlay, "[aspect: popup] after New Game the end pop-up is still on screen").toBeHidden();
  await expect(
    overlay,
    "[aspect: hiddenclass] after New Game the end pop-up is out of sight but modalOverlay does not carry the hidden class",
  ).toHaveClass(/(^|\s)hidden(\s|$)/);
});

test("[F23] REQ-NEWGAME — new game without reload", async ({ page }) => {
  await page.goto("/");
  await boardUp(page, "when I opened the game");

  const points = emptyPts();
  points[13] = -13;

  await postDebugState(page, {
    points,
    bar: { white: 0, black: 0 },
    off: { white: 15, black: 2 },
    turn: "white",
    phase: "gameover",
    winner: "white",
    winType: "single",
    message: "You win!",
  });

  await page.reload();

  await page.evaluate(() => {
    (window as any).__navmark = 1;
  });

  await page.locator('[data-testid="newGameBtn"]').click({ force: true });

  // Read the mark late. A reload wipes window properties, but the old document
  // lives until the new one commits, so an immediate read can still see the
  // mark on a page that is mid-reload — the combined gate this was split from
  // got that spacing from its ten board assertions. A click-triggered reload
  // of a local page commits well inside 500ms.
  await page.waitForTimeout(500);

  await expect
    .poll(() => page.evaluate(() => (window as any).__navmark))
    .toBe(1);
});

// [F86] REQ-HINT — a move hint looks like a faint green piece. The operator,
// 2026-10-18, on the old hint-animation check: "remove that requirement … if
// anything the hints should be piece sized and dimmed and light green or
// something. no animation." Read from the hint's own computed style: its box
// against the pieces on the board, a light-green paint (its fill, border or
// text), dimmed (that paint, or the hint, see-through), and no animation.
test("[F86] REQ-HINT — a move hint looks like a faint green piece", async ({ page }) => {
  await page.goto("/");
  await boardUp(page, "when I opened the game");

  const points = emptyPts();
  points[6] = 15;
  points[13] = -15;
  await postDebugState(page, {
    points,
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    turn: "white",
    phase: "roll",
    dice: [],
    remainingDice: [],
  });
  await page.reload();
  await postDebugRoll(page, [3, 5]);
  await rollAndCheck(page, [3, 5], () => page.getByTestId("rollBtn").click());
  const pickedUp = await pickUpAPiece(page, page.locator('[data-testid="hint"]'));
  expect(pickedUp, `[aspect: nohints] [needs: REQ-HINT/hint F03 F60 F59] ${seenMarker("I clicked the top piece of the stack")}`).toBeTruthy();
  // Measured once the hints hold still, on one a player can see: run 1795223874
  // (a2) redraws its hints after a pick, and the first hint element, visible a
  // moment before, read "a hint is 0 px across" in 1 of 3 grades.
  await settledHintPositions(page);
  const hint = page.locator('[data-testid="hint"]').filter({ visible: true }).first();
  await expect(hint, `[aspect: nohints] [needs: REQ-HINT/hint F03] ${seenMarker("I clicked every piece that had a move")}`).toBeVisible();

  const look = await hint.evaluate((el) => {
    const css = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    const rgba = (c: string) => (c.match(/[\d.]+/g) ?? []).map(Number);
    const paints = [css.backgroundColor, css.borderTopColor, css.color]
      .map(rgba)
      .filter((v) => v.length >= 3 && (v.length < 4 || v[3] > 0));
    const green = paints.filter(([R, G, B]) => G >= 150 && G > R + 30 && G > B + 30);
    return {
      size: Math.max(r.width, r.height),
      green: green.length > 0,
      dim: Number(css.opacity) < 1 || green.some((v) => v.length >= 4 && v[3] < 1),
    };
  });
  const piece = await page
    .locator('[data-testid="checker"][data-loc="6"]')
    .first()
    .evaluate((el) => el.getBoundingClientRect().width);
  expect(
    look.size >= 0.7 * piece && look.size <= 1.3 * piece,
    `[aspect: size] [needs: P704 F03] ${seenMarker(`one is ${timesInWords(look.size / Math.max(1, piece), "wide as a piece")}`)} a hint is ${Math.round(look.size)} px across and a piece ${Math.round(piece)} px`,
  ).toBe(true);
  expect(look.green, "[aspect: green] [needs: F03] the hint is not light green").toBe(true);
  expect(look.dim, "[aspect: dim] [needs: F03] the hint is drawn solid, not dimmed").toBe(true);
});

// The page must work on whichever host name the user reached it by. `localhost`
// and `127.0.0.1` are the same machine but DIFFERENT browser origins, so a page
// that hardcodes an absolute API base works on one and dies on the other — every
// call becomes a cross-origin request the server never allowed. Checking BOTH
// names in one gate makes this self-diagnosing: whichever name was hardcoded,
// the other one fails here, and a page built on root-relative paths follows the
// address it was loaded from and passes both.
test("[F15] REQ-SAME-ORIGIN — the app works on either host name", async ({
  page,
}) => {
  const origins = [BASE_URL, BASE_URL.replace("localhost", "127.0.0.1")];
  expect(new Set(origins).size, "[setup] [needs: P103] the two origins must differ").toBe(2);

  // Console errors at either address are F27's (the team's): a player never
  // sees the console. This check is the board a player sees at each address.
  for (const origin of origins) {
    await page.goto(`${origin}/`);
    await expect(
      page.getByTestId("board"),
      `[needs: P103] board never appeared at ${origin}`,
    ).toBeVisible();

    // State actually arrived and rendered — not just an empty shell.
    await expect(
      page.getByTestId("point"),
      `[needs: REQ-RENDER/point REQ-TESTID/point] points never rendered at ${origin}`,
    ).toHaveCount(24);
    await expect(
      page.getByTestId("checker"),
      `[needs: REQ-RENDER/checker REQ-TESTID/checker] checkers never rendered at ${origin}`,
    ).toHaveCount(30);
  }
});
