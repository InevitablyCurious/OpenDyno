// Piece 1: the board on the left, the right shape, with room for the panel and nothing to scroll.
// What each check is for, and where its lines lie: checks.json. How it looks: look.ts.

import type { Page } from "@playwright/test";

import { changed, fail, look, percent, scrolls, shape, test, unsure, type Look } from "./look.ts";

const SHAPE = 1.4;
/** A player's two ordinary laptop screens, each opened afresh. */
const SCREENS = [{ width: 1280, height: 800 }, { width: 1440, height: 900 }];

const size = (s: { width: number; height: number }) => `${s.width}×${s.height}`;
/** One mistake, one complaint: what the changed windows show waits on the first two screens being right. */
const WAITS = "[needs: P103 P105 P106 P107]";
const nothing = 'nothing on the page changed when the part tagged "board" was hidden';

/** The board on each screen. A board that doesn't show is P103's to tell; the rest wait on it. */
async function onEachScreen(page: Page, judge: (board: Look, at: string) => void | Promise<void>): Promise<void> {
  // A plain fault on the second screen is told before a doubt on the first.
  const doubts: Error[] = [];
  for (const screen of SCREENS) {
    await page.setViewportSize(screen);
    await page.goto("/");
    const board = await look(page, "board");
    if (!board || board.seen === "none") fail(`[aspect: none] [needs: P103] ${nothing}`);
    try {
      await judge(board, size(screen));
    } catch (e) {
      if (!String((e as Error).message).includes("[cannot-tell]")) throw e;
      doubts.push(e as Error);
    }
  }
  if (doubts.length) throw doubts[0];
}

/** The outline nearest the right shape: with its frame or without, whichever is closer. */
function nearestShape(board: Look): { off: number; text: string } {
  const off = Math.min(...board.outlines.map((o) => Math.abs(shape(o) - SHAPE)));
  return { off, text: `${shape(board.drawn).toFixed(2)} times as wide as it is tall` };
}

test("[P101] REQ-OPENS — the page opens without an error", async ({ page, baseURL }) => {
  const found: string[] = [];
  const first = (text: string) => text.split("\n")[0].slice(0, 200);
  page.on("console", (m) => { if (m.type() === "error") found.push(`[aspect: console] ${first(m.text())}`); });
  page.on("pageerror", (e) => found.push(`[aspect: page] ${first(e.message)}`));
  for (const host of ["localhost", "127.0.0.1"]) {
    await page.goto(baseURL!.replace("localhost", host));
    // An error may come with the game's first answer from the server.
    await page.waitForLoadState("networkidle").catch(() => undefined);
    await page.waitForTimeout(1_000);
    if (found.length) fail(found[0]);
  }
});

/** The names the spec fixes for piece 1 (prompts/pieces/01-board-and-side-panel.md). */
const NAMES = [
  "scoreWhite", "scoreBlack", "difficulty", "newGameBtn", "board", "playfield", "checkerLayer", "pointHints",
  "turnIndicator", "pipWhite", "pipBlack", "cube", "cubeVal", "cubeOwner", "dice", "rollBtn", "doubleBtn", "undoBtn",
  "endTurnBtn", "message", "modalOverlay", "modalTitle", "modalBody", "modalBtns",
];

test("[P102] REQ-NAMES — the fixed hidden names are there once", async ({ page }) => {
  await page.goto("/");
  const count = () => page.evaluate((names) => names.map((n) => ({
    name: n,
    tags: document.querySelectorAll(`[data-testid="${n}"]`).length,
    ids: document.querySelectorAll(`[id="${n}"]`).length,
  })), NAMES);
  // The page may put a part in a moment after it opens.
  let found = await count();
  for (let i = 0; i < 12 && found.some((f) => f.tags !== 1 || f.ids !== 1); i += 1) {
    await page.waitForTimeout(250);
    found = await count();
  }
  const named = (list: typeof found) => list.map((f) => `"${f.name}"`).join(", ");
  const untagged = found.filter((f) => f.tags === 0), twice = found.filter((f) => f.tags > 1);
  const noId = found.filter((f) => f.ids === 0), idTwice = found.filter((f) => f.ids > 1);
  if (untagged.length) fail(`[aspect: missing] tagged ${named(untagged)}`);
  if (twice.length) fail(`[aspect: twice] tagged ${named(twice)}`);
  if (noId.length) fail(`[aspect: missing] with the id ${named(noId)}`);
  if (idTwice.length) fail(`[aspect: twice] with the id ${named(idTwice)}`);
});

test("[P103] REQ-SHOWS — the board shows", async ({ page }) => {
  for (const screen of SCREENS) {
    await page.setViewportSize(screen);
    await page.goto("/");
    const board = await look(page, "board");
    // Without its tag there is nothing to hide: that is P102's to tell.
    const tagged = await page.locator('[data-testid="board"]').count();
    if (!board || board.seen === "none") fail(tagged ? `[aspect: none] ${nothing}` : `[aspect: none] [needs: P102] ${nothing}`);
    if (board.covered > 0.04) fail(`[aspect: covered] something else lies over ${percent(board.covered)} of the board`);
    if (board.seen === "faint") unsure("the board can hardly be told from the page around it");
  }
});

test("[P104] REQ-PLACE — the board is on the left, with room on its right", async ({ page }) => {
  await onEachScreen(page, (board, at) => {
    const left = board.drawn.x / board.window.w, right = (board.drawn.x + board.drawn.w) / board.window.w;
    if (left > 0.11) fail(`[aspect: leftedge] [needs: P103] at ${at} the board starts ${percent(left)} of the way across the window`);
    if (right > 0.91) fail(`[aspect: rightedge] [needs: P103 P107] at ${at} the board runs to ${percent(right)} of the way across the window`);
    if (left > 0.1) unsure(`at ${at} the board starts ${(left * 100).toFixed(1)}% of the way across`);
    if (right > 0.9) unsure(`at ${at} the board runs to ${(right * 100).toFixed(1)}% of the way across`);
  });
});

test("[P105] REQ-WIDTH — the board takes about 80% of the width", async ({ page }) => {
  await onEachScreen(page, (board, at) => {
    const share = board.drawn.w / board.window.w;
    if (share < 0.66) fail(`[aspect: narrow] [needs: P103 P106 P107] at ${at} the board is ${percent(share)} of the window's width`);
    if (share < 0.695) unsure(`at ${at} the board is ${(share * 100).toFixed(1)}% of the window's width`);
  });
});

test("[P106] REQ-SHAPE — the board is 1.4 times as wide as it is tall", async ({ page }) => {
  await onEachScreen(page, (board, at) => {
    const { off, text } = nearestShape(board);
    if (off > 0.07) fail(`[aspect: shape] [needs: P103 P107] at ${at} the board is ${text}`);
    if (off > 0.032) unsure(`at ${at} the board is ${text}, with its frame or without`);
  });
});

test("[P107] REQ-FITS — nothing to scroll, no edge cut off", async ({ page }) => {
  await onEachScreen(page, async (board, at) => {
    const ways = await scrolls(page, "board");
    if (ways.length) fail(`[aspect: scroll] [needs: P103] [seen: the page scrolls ${ways.join(" and ")}] at ${at}`);
    if (board.cut.length) fail(`[aspect: clip] [needs: P103] at ${at} the board is cut off at the ${board.cut.join(" and the ")}`);
  });
});

test("[P108] REQ-WINDOW — the board keeps up as the window changes", async ({ page }) => {
  const first = { width: 1440, height: 900 };
  await page.setViewportSize(first);
  await page.goto("/");
  const before = await look(page, "board");
  if (!before || before.seen === "none") fail(`[aspect: none] [needs: P103] ${nothing}`);
  const doubts: string[] = [];
  for (const now of [[1440, 648], [1152, 720], [1000, 900], [2304, 1440]].map(([width, height]) => ({ width, height }))) {
    await page.setViewportSize(now);
    const board = await look(page, "board");
    const at = `with the window at ${size(now)}`;
    if (!board || board.seen === "none") fail(`[aspect: gone] ${WAITS} ${at} nothing of the board shows`);
    if (board.cut.length || (await scrolls(page, "board")).length) fail(`[aspect: fit] ${WAITS} [seen: it doesn't fit ${at}] ${at} the board doesn't fit`);
    const { off, text } = nearestShape(board);
    if (off > 0.07) fail(`[aspect: shape] ${WAITS} ${at} the board is ${text}`);
    if (off > 0.032) doubts.push(`${at} the board is ${text}`);
    const fills = Math.max(board.drawn.w / now.width, board.drawn.h / now.height);
    if (fills < 0.645 && fills >= 0.62) doubts.push(`${at} the board is ${(fills * 100).toFixed(1)}% of it at most`);
    if (fills < 0.62) fail(`[aspect: fill] ${WAITS} ${at} the board is ${percent(board.drawn.w / now.width)} of its width and ${percent(board.drawn.h / now.height)} of its height`);
  }
  await page.setViewportSize(first);
  const after = await look(page, "board");
  const back = after ? after.drawn.w / before.drawn.w : 0;
  if (Math.abs(back - 1) > 0.03) {
    fail(`[aspect: changed] ${WAITS} back at ${size(first)} the board is ${percent(back)} as wide as it was there before`);
  }
  const differs = await changed(page, before, after!);
  if (differs > 0.05) {
    fail(`[aspect: changed] ${WAITS} back at ${size(first)}, ${percent(differs)} of the board looks different from before`);
  }
  if (doubts.length) unsure(doubts[0]);
});
