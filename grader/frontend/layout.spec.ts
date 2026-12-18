import { type Page } from "@playwright/test";
import { expect, test } from "./fixtures.ts";
import { buttonLabelCutOff, drawnBoardBox, readBoardParts, readButtonLabelFit, readDrawnBoard } from "./board-geometry.ts";
import { seenMarker, shareInWords, windowInWords } from "./player-words.ts";

// [F35]–[F38] REQ-LAYOUT — the page the build prompt asks for (chunk-04,
// The operator 2026-09-25): "The board should be on the left and fill the screen,
// with all the roll, double and other buttons and game info on the right —
// about 80% of the width for the board and 20% for the buttons. That's on an
// ordinary laptop screen, 1280×800 or 1440×900, with nothing to scroll."
//
// Measured on a fresh game at both sizes. "The board" is what is DRAWN — the
// span of the points, the bar and the off tray — never the element that holds
// it: a board keeping its shape inside a wider box leaves margins the player
// sees as empty space (the reference's box is 86% of a 1920px window while
// its drawn board is 76%). The reference measures 76%/79% of the width and
// 88%/89% of the height at the two sizes; the bands below leave it room.

const SIZES = [
  { width: 1280, height: 800 },
  { width: 1440, height: 900 },
];
// What the prompt puts on the right. The scores may sit anywhere (the
// reference shows them in its top bar), and the dice are drawn where the page
// chooses — the same chunk says "visible on the board".
const RIGHT_SIDE = [
  "rollBtn", "doubleBtn", "undoBtn", "endTurnBtn", "cube", "pipWhite", "pipBlack",
  "turnIndicator", "message", "difficulty", "newGameBtn",
];
const BUTTONS = ["rollBtn", "doubleBtn", "undoBtn", "endTurnBtn", "newGameBtn", "difficulty"];
const BOARD_HEIGHT_MIN = 0.7;

interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}
interface Control extends Box {
  shown: boolean;
  clipped: boolean;
  tag: string;
  // Nothing in it to show: no text and nothing drawn inside. An empty message
  // box on a fresh game is not information hidden from the player (run
  // 1790401782: an empty `message`, 0 px wide, told as "game info I need
  // aren't showing").
  empty: boolean;
}
interface Layout {
  size: string;
  vw: number;
  vh: number;
  scrollW: number;
  scrollH: number;
  boardScrollsSideways: boolean;
  trayDrawn: boolean;
  trayClearOfPoints: boolean;
  // Pieces with more than a tenth of their drawn circle past the window edge,
  // by the edge they cross (a piece in a corner counts for both), and how many
  // there are on the board.
  piecesPast: { bottom: number; top: number; left: number; right: number };
  piecesHidden: { count: number; below: number[]; above: number[]; left: number[]; right: number[] };
  pieces: number;
  drawn: Box | null;
  controls: Record<string, Control | null>;
}

async function openAt(page: Page, size: { width: number; height: number }): Promise<Layout> {
  await page.setViewportSize(size);
  await page.goto("/");
  // A page that never shows its board is the load check's complaint, told
  // there (a needs marker, harness/adapters/challenge/stages.py).
  await expect(page.locator('[data-testid="board"]'), "[needs: P103]").toBeVisible();
  await page.request.post("/api/new", { data: {} });
  await page.reload();
  await expect(page.locator('[data-testid="board"]'), "[needs: P103]").toBeVisible();
  // The message arrives with the game's state, a moment after the board: read before it, the
  // box is empty and drops out of every placement check (planted row BOARD-L1-LAYOUT-MESSAGE-ONE
  // went untold once under load, 2026-12-13). A game with nothing to say keeps its empty box.
  await page
    .waitForFunction(() => (document.querySelector('[data-testid="message"]')?.textContent ?? "").trim() !== "", undefined, { timeout: 2_000 })
    .catch(() => undefined);
  const layout = (await page.evaluate(
    ({ ids }) => {
      const controls: Record<string, unknown> = {};
      // What is drawn on top at a control decides whether a player sees it: a
      // control the board is drawn over is not showing, however its own style
      // reads (run 1790439223's difficulty and New Game sat under the board's
      // points; its difficulty check was told "nothing actually changes"). The
      // controls are made hit-testable for the reading — a page may let clicks
      // pass through its info boxes — and put back after it.
      const probe = document.createElement("style");
      probe.textContent = ids
        .map((id) => `[data-testid="${id}"], [data-testid="${id}"] * { pointer-events: auto !important; }`)
        .join("\n");
      document.head.appendChild(probe);
      const onTop = (el: HTMLElement, r: DOMRect) => {
        for (const fy of [0.5, 0.25, 0.75]) {
          for (const fx of [0.5, 0.25, 0.75]) {
            const x = r.left + r.width * fx;
            const y = r.top + r.height * fy;
            if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
            const hit = document.elementFromPoint(x, y);
            if (hit && (hit === el || el.contains(hit))) return true;
          }
        }
        return false;
      };
      for (const id of ids) {
        const el = document.querySelector<HTMLElement>(`[data-testid="${id}"]`);
        if (!el) {
          controls[id] = null;
          continue;
        }
        const r = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        const shown =
          r.width > 0 &&
          r.height > 0 &&
          cs.visibility !== "hidden" &&
          cs.display !== "none" &&
          Number(cs.opacity) > 0.05 &&
          (onTop(el, r) || !(r.right > 0 && r.bottom > 0 && r.left < innerWidth && r.top < innerHeight));
        // A squished button cuts its own label off; a <select> reports its
        // option list, not its face, so only buttons are read for this.
        // Measured on the node side, from the label's own text box
        // (readButtonLabelFit + buttonLabelCutOff below).
        const empty = !(el.textContent ?? "").trim() && !el.querySelector("img,svg,canvas,button,select,input,option");
        controls[id] = { x: r.left, y: r.top, w: r.width, h: r.height, shown, clipped: false, tag: el.tagName, empty };
      }
      probe.remove();
      const board = document.querySelector<HTMLElement>('[data-testid="board"]');
      const pieceEls = [...document.querySelectorAll<HTMLElement>('[data-testid="checker"]')]
        .map((el) => el.getBoundingClientRect())
        .filter((r) => r.width > 0 && r.height > 0);
      const inWindow = (r: DOMRect) =>
        Math.max(0, Math.min(r.right, innerWidth) - Math.max(r.left, 0)) *
        Math.max(0, Math.min(r.bottom, innerHeight) - Math.max(r.top, 0));
      // Partly in the window: a player sees the piece cut off at the edge. Wholly outside it: no one sees it.
      const pastEdge = pieceEls.filter((r) => inWindow(r) > 0 && inWindow(r) < 0.9 * r.width * r.height);
      const hiddenEls = pieceEls.filter((r) => inWindow(r) === 0);
      const piecesHidden = {
        count: hiddenEls.length,
        below: hiddenEls.filter((r) => r.top >= innerHeight).map((r) => Math.round(r.top)),
        above: hiddenEls.filter((r) => r.bottom <= 0).map((r) => Math.round(r.bottom)),
        left: hiddenEls.filter((r) => r.right <= 0).map((r) => Math.round(r.right)),
        right: hiddenEls.filter((r) => r.left >= innerWidth).map((r) => Math.round(r.left)),
      };
      const piecesPast = {
        bottom: pastEdge.filter((r) => r.bottom > innerHeight).length,
        top: pastEdge.filter((r) => r.top < 0).length,
        left: pastEdge.filter((r) => r.left < 0).length,
        right: pastEdge.filter((r) => r.right > innerWidth).length,
      };
      return {
        piecesPast,
        piecesHidden,
        pieces: pieceEls.length,
        size: `${innerWidth}×${innerHeight}`,
        vw: innerWidth,
        vh: innerHeight,
        scrollW: document.documentElement.scrollWidth,
        scrollH: document.documentElement.scrollHeight,
        // A board wider than its box makes the player scroll only when it
        // scrolls. Overflow that is shown or clipped is no scrollbar: checkers
        // hanging 7 px over the frame were told as "I have to scroll to see the
        // whole game" on a page that did not scroll (run 1790365975).
        boardScrollsSideways: board
          ? ["auto", "scroll"].includes(getComputedStyle(board).overflowX) &&
            board.scrollWidth > board.clientWidth + 1
          : false,
        controls,
      };
    },
    { ids: RIGHT_SIDE },
  )) as Omit<Layout, "drawn" | "trayDrawn" | "trayClearOfPoints">;
  const labelFits = await readButtonLabelFit(page, BUTTONS);
  for (const [id, c] of Object.entries(layout.controls)) {
    if (c && labelFits[id]) c.clipped = buttonLabelCutOff(labelFits[id]!);
  }
  // The drawn tray — the strip the player sees at the far right — not the tag
  // box: a see-through zone tagged "off-tray" is not the tray.
  const drawnBoard = await readDrawnBoard(page);
  const tray = drawnBoard.tray;
  // A see-through zone tagged "off-tray" is not the tray a player sees: read the
  // DRAWN tray's x-range (the reader's, from the picture), never the tag box.
  const trayClearOfPoints = !drawnBoard.points.some(
    (point) =>
      Math.min(tray.x + tray.width, point.column.x + point.column.width) -
        Math.max(tray.x, point.column.x) >
      3,
  );
  // The drawn board — points, bar, and the off tray when it is on the board — by the one rule every
  // check shares (board-geometry.ts trayOnBoard), never a rule of this reader's own.
  return {
    ...layout,
    trayDrawn: tray.classification !== "undrawn",
    trayClearOfPoints,
    drawn: drawnBoardBox(await readBoardParts(page)),
  };
}

function drawnBoard(layout: Layout): Box {
  // No points, bar or tray drawn is the render checks' complaint.
  expect(layout.drawn, "[needs: REQ-RENDER/point REQ-TESTID/point]").not.toBeNull();
  return layout.drawn as Box;
}

const pct = (v: number) => `${Math.round(v * 100)}%`;

test("[F37] REQ-LAYOUT — the game fits the screen", async ({ page }) => {
  for (const size of SIZES) {
    const layout = await openAt(page, size);
    expect(
      layout.scrollW <= layout.vw + 2 && layout.scrollH <= layout.vh + 2 && !layout.boardScrollsSideways,
      `[aspect: scroll] ${seenMarker(`${windowInWords(layout.size)}, the page is ${layout.scrollW} by ${layout.scrollH}`)} at ${layout.size} the page is ${layout.scrollW}×${layout.scrollH}` +
        (layout.boardScrollsSideways ? " and the board scrolls sideways" : ""),
    ).toBeTruthy();
    // The page need not scroll for the player to lose part of the board: a
    // board that hides its overflow cuts its pieces off at the window's edge
    // (run 1790846840 round 3: 7 pieces below the bottom of an 800 px window,
    // and no check told it — F43 leaves a piece past the window to this one).
    // Told by the edge they cross: told only "past the edge", run 898deec7's
    // model clamped its pieces sideways for five rounds while they hung off the
    // bottom.
    // Not on a layer-1 pass: there should be no pieces at all yet, and pieces
    // drawn early are F91's finding, told last (the operator, 2026-11-11: no talk of
    // pieces while the board and the buttons are wrong). Six saved builds were
    // told "some of the pieces run off the bottom of the screen" first, over a
    // board crammed into a corner or running into the buttons. A board that
    // runs past the window is F30's offscreen finding either way.
    if (process.env.BENCH_LAYER !== "1") {
      // A piece drawn wholly outside a window that cannot scroll (the scroll check above passed) is one no player
      // can see: the player says so, and the team says where it is drawn — one finding each, at this moment
      // (the operator, 2026-11-18: "user would say 'i can't see the pieces' and the team would respond 'we looked at
      // your implementation and it seems like your pieces are drawn (where)'"). Run 1795020410 round 4 told the
      // player "some of the pieces run off the bottom of the screen" about 15 pieces wholly below an 800 px
      // window nothing could scroll to.
      const hidden = layout.piecesHidden;
      if (hidden.count > 0) {
        const span = (xs: number[]) => (xs.length > 1 ? `from ${Math.min(...xs)} to ${Math.max(...xs)} px` : `at ${xs[0]} px`);
        const where = [
          hidden.below.length ? `${hidden.below.length} below its bottom edge (tops ${span(hidden.below)} down, in a window ${layout.vh} px tall)` : "",
          hidden.above.length ? `${hidden.above.length} above its top edge` : "",
          hidden.right.length ? `${hidden.right.length} past its right edge (left sides ${span(hidden.right)} across, in a window ${layout.vw} px wide)` : "",
          hidden.left.length ? `${hidden.left.length} past its left edge` : "",
        ].filter(Boolean).join("; ");
        expect.soft(hidden.count, `[aspect: unseen] ${seenMarker(`${windowInWords(layout.size)}, ${hidden.count} of the ${layout.pieces} aren't on the screen`)} at ${layout.size}, ${hidden.count} of ${layout.pieces} pieces cannot be seen`).toBe(0);
        expect(
          hidden.count,
          `[aspect: unseenwhere] at ${layout.size}, ${hidden.count} of ${layout.pieces} pieces are drawn wholly outside the window, where the page cannot scroll to them — ${where}`,
        ).toBe(0);
      }
      const past = layout.piecesPast;
      const of = `of ${layout.pieces} pieces run past the`;
      expect(past.bottom, `[aspect: offbottom] ${seenMarker(`${windowInWords(layout.size)}, it's ${past.bottom} of the ${layout.pieces}`)} at ${layout.size} ${past.bottom} ${of} bottom edge of the window`).toBe(0);
      expect(past.top, `[aspect: offtop] ${seenMarker(`${windowInWords(layout.size)}, it's ${past.top} of the ${layout.pieces}`)} at ${layout.size} ${past.top} ${of} top edge of the window`).toBe(0);
      expect(past.left, `[aspect: offleft] ${seenMarker(`${windowInWords(layout.size)}, it's ${past.left} of the ${layout.pieces}`)} at ${layout.size} ${past.left} ${of} left edge of the window`).toBe(0);
      expect(past.right, `[aspect: offright] ${seenMarker(`${windowInWords(layout.size)}, it's ${past.right} of the ${layout.pieces}`)} at ${layout.size} ${past.right} ${of} right edge of the window`).toBe(0);
    }
    const tall = drawnBoard(layout).h / layout.vh;
    expect(tall, `[aspect: space] ${seenMarker(`${windowInWords(layout.size)}, it takes up about ${shareInWords(tall)} of the height`)} at ${layout.size} the board is ${pct(tall)} of the height`).toBeGreaterThanOrEqual(
      BOARD_HEIGHT_MIN,
    );
    // The board's shape is the board phase's rule (chunk-04-l1: the whole board
    // 1.4 times as wide as it is tall), judged with the board, not a phase later
    // (audit class 7: run 1794886524's board measured 1.28 through the whole
    // board phase and was first told in the pieces phase, by F87).
    const drawn = drawnBoard(layout);
    const shape = drawn.w / drawn.h;
    expect(
      Math.abs(shape / BOARD_SHAPE - 1) <= SHAPE_SLACK,
      `[aspect: shape] at ${layout.size} the board is ${shape.toFixed(2)} times as wide as it is tall, not ${BOARD_SHAPE}`,
    ).toBe(true);
  }
});

// [F87] REQ-LAYOUT — the board keeps its shape as the window changes. The operator,
// run 1792491065's final build: "the pieces were overlapping because i had a
// banner inside my chrome browser that was pushing those pieces down … if the
// users viewport is different sized the board and the elements should be
// responsive", then "i squeezed and then re-expanded the game" — and was left
// with copies of the bar and tray drawn over the board. Played as he did, on
// one live page: full size, then each window shape below, then full size
// again: a build that redraws on resize without clearing leaves its old bar
// and tray where the smaller board put them (run 1792491065's buildBoard
// appended a new bar and tray to the board on every resize). At every shape
// nothing may scroll or leave the window and pieces of different points may
// not run into each other; back at full size, the board must look as it did
// before.
// The board keeps one shape at any window size (the operator, 2026-10-27: "the board
// layout and piece sizing should render against a fixed ratio using
// percentage calculation … px count is wrong here"): the drawn board — the
// span of its points, bar and tray — is 1.4 times as wide as it is tall, and
// a piece stays the same share of a point's width. The window shapes are
// fractions of the full window, named for what a player does to it: run
// 1793021515's final build, fine at 1180×750, ran its 5- and 4-stacks into
// each other once a banner took some height, because it stretched its board
// to the window. With the shape held, stacks cannot meet at any size. The
// reference reads 1.400 and 0.86 of a point at every shape below.
const BOARD_SHAPE = 1.4;
const SHAPE_SLACK = 0.03;
