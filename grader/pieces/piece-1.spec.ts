// Piece 1: the board on the left, the right shape, with room for the panel and nothing to scroll.
// What each check is for, and where its lines lie: checks.json. How the page is seen: look.ts and sight.ts.

import { EXACT_PX, FRAME_PX, LIMITS, RANGE_PX } from "./limits.ts";
import { fail, percent, shape, unmeasured, type Look } from "./look.ts";
import { namedOnce, nothing, sameColour, seen, wrongColour } from "./rules.ts";
import { CHANGED, SCREENS, STARTER, onEachScreen, size, test, type Shot, type Sight } from "./sight.ts";
import { timedOut } from "./games.ts";

/** One mistake, one complaint: what the changed windows show waits on the first two screens being right. */
const WAITS = "[needs: P103 P105 P106 P107]";

/** The board on each screen. A board that doesn't show is P103's to tell; the rest wait on it. */
function boardOnEachScreen(sight: Sight, judge: (board: Look, at: string, shot: Shot) => void): void {
  onEachScreen(sight, (shot, at) => {
    const board = seen(shot, "board");
    if (!board) fail(`[aspect: none] [needs: P103] ${nothing("board")}`);
    judge(board, at, shot);
  });
}

/** The outline nearest the right shape: with its frame or without, whichever is closer (px off the shape's width). */
function nearestShape(board: Look, ratio: number): { off: number; text: string } {
  const off = Math.min(...board.outlines.map((o) => Math.abs(o.w - ratio * o.h)));
  return { off, text: `${shape(board.drawn).toFixed(2)} times as wide as it is tall` };
}

test("[P101] REQ-OPENS — the page opens without an error", ({ sight }) => {
  if (sight.errors.length) fail(sight.errors[0]);
});

test("[P102] REQ-NAMES — the fixed hidden names are there once", ({ sight }) => {
  namedOnce(sight, STARTER, true);
});

test("[P103] REQ-SHOWS — the board shows", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const board = seen(shot, "board");
    // Without its tag there is nothing to hide: that is P102's to tell.
    if (!board) fail(sight.names.board.tags ? `[aspect: none] ${nothing("board")}` : `[aspect: none] [needs: P102] ${nothing("board")}`);
    if (board.covered > (LIMITS["P103.covered"].n as number)) fail(`[aspect: covered] something else lies over ${percent(board.covered)} of the board`);
  });
});

test("[P109] REQ-COLOUR — the board is the spec's colour", ({ sight }) => {
  boardOnEachScreen(sight, (board) => {
    const wrong = wrongColour("the board", board, "#1E6B4A");
    // A part that isn't drawn by the element with its name can't be told from the board.
    if (wrong) fail(`[aspect: colour] [needs: P103 P202 P203 P302] ${wrong}`);
  });
});

test("[P110] REQ-AROUND — the page and the frame are the spec's colours", ({ sight }) => {
  boardOnEachScreen(sight, (board, _, shot) => {
    const share = (all: { hex: string; share: number }[], hex: string) => all.filter((c) => sameColour(c.hex, hex)).reduce((sum, c) => sum + c.share, 0);
    // At the window's edge the panel and the frame (on a wrapper round the board) may show beside the page.
    const around = (shot.page ?? []).filter((c) => !["#1B2735", "#6B4423"].some((hex) => sameColour(c.hex, hex)));
    const most = around[0];
    if (most && !sameColour(most.hex, "#0F1720")) fail(`[aspect: page] [needs: P103] ${most.share >= 0.2 ? `the page is ${most.hex}` : "the page is many colours"}`);
    // A line drawn on the board itself isn't a frame.
    if (board.frame && share(board.frame, "#6B4423") < 0.85 && share(board.frame, "#1E6B4A") < 0.5)
      fail(`[aspect: frame] [needs: P103 P107 P109] ${wrongColour("the board's frame", { colours: board.frame, through: 0 }, "#6B4423")}`);
  });
});

test("[P111] REQ-FRAME — the board's frame goes all the way round, at the right width and even", ({ sight }) => {
  boardOnEachScreen(sight, (board, at) => {
    if (board.frame === null || board.frameSides === null)
      fail(`[aspect: presence] [needs: P103 P107 P211 P311 P401] at ${at} the board has no frame all the way around it`);
    const sides = board.frameSides;
    const width = board.drawn.w;
    const pct = (n: number) => `${(n * 100).toFixed(1)}%`;
    const [thin, thick] = LIMITS["P111.thickness"].n as number[];
    const across: [string, number][] = [["left", sides.left], ["right", sides.right], ["top", sides.top], ["bottom", sides.bottom]];
    for (const [side, px] of across) {
      if (px < thin * width - FRAME_PX || px > thick * width + FRAME_PX)
        fail(`[aspect: thickness] [needs: P103 P107 P109 P110 P211 P311 P401] at ${at} the frame is ${pct(px / width)} of the board's width on the ${side}`);
    }
    const px = across.map(([, p]) => p);
    const lo = Math.min(...px), hi = Math.max(...px);
    if (hi - lo > (LIMITS["P111.even"].n as number))
      fail(`[aspect: even] [needs: P103 P107 P109 P110 P211 P311 P401] at ${at} the frame is ${pct(hi / width)} of the board's width on one side and ${pct(lo / width)} on another`);
  });
});

test("[P112] REQ-STILL — the board holds still until somebody plays", ({ sight }) => {
  for (const screen of SCREENS) {
    const shot = sight.screens[size(screen)];
    // Out of time is this machine, never the page: the harness grades again and never tells it.
    if (shot.doubt) unmeasured("P112", timedOut(shot.doubt) ? "time" : "still", `${shot.doubt} at ${size(screen)}`);
  }
  for (const now of CHANGED) {
    const shot = sight.changed[size(now)];
    if (shot?.doubt) unmeasured("P112", timedOut(shot.doubt) ? "time" : "still", `${shot.doubt} at ${size(now)}`);
  }
});

test("[P104] REQ-PLACE — the board is on the left, with room on its right", ({ sight }) => {
  boardOnEachScreen(sight, (board, at) => {
    const w = board.window.w, x = board.drawn.x, right = x + board.drawn.w;
    const start = LIMITS["P104.leftedge"].n as number, end = LIMITS["P104.rightedge"].n as number;
    if (x > start * w + RANGE_PX) fail(`[aspect: leftedge] [needs: P103] at ${at} the board starts ${percent(x / w)} of the way across the window`);
    if (right > end * w + RANGE_PX) fail(`[aspect: rightedge] [needs: P103 P107] at ${at} the board runs to ${percent(right / w)} of the way across the window`);
  });
});

test("[P105] REQ-WIDTH — the board takes about 80% of the width", ({ sight }) => {
  boardOnEachScreen(sight, (board, at) => {
    const share = board.drawn.w / board.window.w;
    const [narrow] = LIMITS["P105.narrow"].n as number[];
    if (board.drawn.w < narrow * board.window.w - RANGE_PX) fail(`[aspect: narrow] [needs: P103 P106 P107] at ${at} the board is ${percent(share)} of the window's width`);
  });
});

test("[P106] REQ-SHAPE — the board is 1.4 times as wide as it is tall", ({ sight }) => {
  boardOnEachScreen(sight, (board, at) => {
    const ratio = LIMITS["P106.shape"].n as number;
    const { off, text } = nearestShape(board, ratio);
    if (off > EXACT_PX * ratio) fail(`[aspect: shape] [needs: P103 P107 P211] at ${at} the board is ${text}`);
  });
});

test("[P107] REQ-FITS — nothing to scroll, no edge cut off", ({ sight }) => {
  boardOnEachScreen(sight, (board, at, shot) => {
    if (shot.scrolls.length) fail(`[aspect: scroll] [needs: P103] [seen: the page scrolls ${shot.scrolls.join(" and ")}] at ${at}`);
    if (board.cut.length) fail(`[aspect: clip] [needs: P103] at ${at} the board is cut off at the ${board.cut.join(" and the ")}`);
  });
});

test("[P108] REQ-WINDOW — the board keeps up as the window changes", ({ sight }) => {
  const first = size(SCREENS[SCREENS.length - 1]);
  const before = seen(sight.screens[first], "board");
  if (!before) fail(`[aspect: none] [needs: P103] ${nothing("board")}`);
  for (const now of CHANGED) {
    if (sight.still) fail("[needs: P112] the board never held still");
    const at = `with the window at ${size(now)}`, shot = sight.changed[size(now)];
    const board = seen(shot, "board");
    if (!board) fail(`[aspect: gone] ${WAITS} ${at} nothing of the board shows`);
    if (board.cut.length || shot.scrolls.length) fail(`[aspect: fit] ${WAITS} [seen: it doesn't fit ${at}] ${at} the board doesn't fit`);
    const ratio = LIMITS["P108.shape"].n as number;
    const { off, text } = nearestShape(board, ratio);
    if (off > EXACT_PX * ratio) fail(`[aspect: shape] ${WAITS} ${at} the board is ${text}`);
    // A range: the board may fall short of the stated share by the 2 px a painted edge can cost.
    const fills = Math.max((board.drawn.w + RANGE_PX) / now.width, (board.drawn.h + RANGE_PX) / now.height);
    if (fills < (LIMITS["P108.fill"].n as number)) fail(`[aspect: fill] ${WAITS} ${at} the board is ${percent(board.drawn.w / now.width)} of its width and ${percent(board.drawn.h / now.height)} of its height`);
  }
  const after = seen(sight.back, "board");
  if (Math.abs((after?.drawn.w ?? 0) - before.drawn.w) > EXACT_PX) {
    fail(`[aspect: changed] ${WAITS} back at ${first} the board is ${percent(after ? after.drawn.w / before.drawn.w : 0)} as wide as it was there before`);
  } else if (sight.differs > (LIMITS["P108.changed"].n as number)) {
    fail(`[aspect: changed] ${WAITS} back at ${first}, ${percent(sight.differs)} of the board looks different from before`);
  }
});
