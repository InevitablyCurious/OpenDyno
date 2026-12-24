// Piece 2: the bar down the middle and the off tray at the right-hand end.
// What each check is for, and where its lines lie: checks.json. How the page is seen: look.ts and sight.ts.

import { listInWords, timesInWords } from "../frontend/player-words.ts";
import { fail, percent, type Rect } from "./look.ts";
import { EXACT_PX, RANGE_PX, FRAME_PX, LIMITS } from "./limits.ts";
import { laid, overTheRim, right, type Laid } from "./layout.ts";
import { namedOnce, nothing, seen, wrongColour } from "./rules.ts";
import { CHANGED, SCREENS, onEachScreen, size, test, type Sight } from "./sight.ts";

const middle = (r: Rect): number => r.x + r.w / 2;

/** The one number a limit states. */
function number(key: string): number {
  const n = LIMITS[key].n;
  if (typeof n !== "number") throw new Error(`[limit] ${key} is not one number`);
  return n;
}

/** The two ends of a range limit. */
function range(key: string): [number, number] {
  const n = LIMITS[key].n;
  if (!Array.isArray(n)) throw new Error(`[limit] ${key} is not a range`);
  return [n[0], n[1]];
}

test("[P201] REQ-NAMES — the bar and the off tray each have their hidden name", ({ sight }) => {
  namedOnce(sight, ["bar", "off-tray"], false);
});

/** A part shows, and nothing lies over it. Without its tag there is nothing to hide: that is P201's to tell. */
function shows(sight: Sight, tag: string, name: string, key: string): void {
  onEachScreen(sight, (shot) => {
    const part = seen(shot, tag);
    // A name on two elements is P201's to tell: what the second does to the first is no fault of its own.
    if (!part) fail(`[aspect: none] [needs: P201] ${nothing(tag)}`);
    if (part.covered > number(key)) fail(`[aspect: covered] [needs: P201 P502 P602] something else lies over ${percent(part.covered)} of the ${name}`);
  });
}

test("[P202] REQ-SHOWS — the bar shows and stands out", ({ sight }) => {
  shows(sight, "bar", "bar", "P202.covered");
});

test("[P203] REQ-SHOWS — the off tray shows and stands out", ({ sight }) => {
  shows(sight, "off-tray", "off tray", "P203.covered");
});

test("[P210] REQ-COLOUR — the bar and the off tray are the spec's colours", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const b = seen(shot, "bar"), t = seen(shot, "off-tray");
    const bar = b && wrongColour("the bar", b, "#4A2C17"), tray = t && wrongColour("the off tray", t, "#9C7A54");
    if (bar || tray) fail(`[aspect: colour] [needs: P202 P203] ${[bar, tray].filter(Boolean).join(", and ")}`);
  });
});

test("[P204] REQ-PLACE — the bar splits the board into two equal halves", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const b = laid(shot);
    const text = `at ${at} the half left of the bar is ${Math.round(b.left)} px wide and the half right of it ${Math.round(b.right)} px`;
    // A bar or a tray of the wrong width moves the halves' edges: its width is the one mistake, told first.
    if (Math.abs(b.left - b.right) > Number(LIMITS["P204.halves"].n)) fail(`[aspect: halves] [needs: P111 P202 P203 P205 P207 P208] ${text}`);
  });
});

test("[P205] REQ-PLACE — the off tray is at the right-hand end of the board", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const b = laid(shot), end = right(b.board.drawn);
    const past = right(b.field) - right(b.tray);
    if (b.tray.x < b.bar.x - Number(LIMITS["P205.side"].n)) fail(`[aspect: side] [needs: P202 P203] [seen: it's left of the bar] at ${at} it's left of the bar`);
    if (b.tray.x > end + Number(LIMITS["P205.offboard"].n)) {
      fail(`[aspect: offboard] [needs: P203] [seen: there's a gap between it and the board] at ${at} it starts ${Math.round(b.tray.x - end)} px past the board`);
    }
    if (past > Number(LIMITS["P205.side"].n)) fail(`[aspect: side] [needs: P111 P203] [seen: there's a strip of board between it and the rim, ${timesInWords(past / b.tray.w, "wide as the tray")}] at ${at} there are ${Math.round(past)} px of board past it`);
  });
});

test("[P211] REQ-RIM — the bar and the off tray leave the board's rim showing", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const board = seen(shot, "board"), tray = seen(shot, "off-tray"), bar = seen(shot, "bar"), W = "[needs: P103 P202 P203]";
    const trayOver = listInWords((board && tray && overTheRim(board, tray.drawn)) || []), barOver = listInWords((board && bar && overTheRim(board, bar.drawn)) || []);
    if (trayOver) fail(`[aspect: tray] ${W} [seen: ${trayOver}] at ${at} the off tray lies over the board's rim at ${trayOver}`);
    if (barOver) fail(`[aspect: bar] ${W} [seen: ${barOver}] at ${at} the bar lies over the board's rim at ${barOver}`);
  });
});
test("[P206] REQ-HEIGHT — the bar and the off tray run the full height of the board", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const b = laid(shot);
    const tall = (r: Rect): number => r.h / b.field.h;
    // Which end stops short of the frame, and by how much.
    const top = (r: Rect): number => Math.max(0, r.y - b.field.y), bottom = (r: Rect): number => Math.max(0, b.field.y + b.field.h - r.y - r.h);
    const short = (r: Rect): number => top(r) + bottom(r);
    const ends = (r: Rect): string => listInWords([...(top(r) > EXACT_PX / 2 ? ["the top"] : []), ...(bottom(r) > EXACT_PX / 2 ? ["the bottom"] : [])]);
    const bar = short(b.bar), tray = short(b.tray);
    if (bar > Number(LIMITS["P206.bar"].n)) fail(`[aspect: bar] [needs: P111 P202 P204] [seen: it stops short of the rim at ${ends(b.bar) || "one end"}] at ${at} the bar covers ${percent(tall(b.bar))} of it and stops ${Math.round(bar)} px short of the frame`);
    if (tray > Number(LIMITS["P206.tray"].n)) fail(`[aspect: tray] [needs: P111 P203 P205] [seen: it stops short of the rim at ${ends(b.tray) || "one end"}] at ${at} the off tray covers ${percent(tall(b.tray))} of it and stops ${Math.round(tray)} px short of the frame`);
  });
});

/** A piece is 80% of a point, so each width is said beside the piece it has to hold. */
const beside = (r: Rect, point: number) => `${Math.round(r.w)} px wide; a piece here is about ${Math.round(0.8 * point)} px`;

test("[P207] REQ-WIDTH — the bar is as wide as a piece and a little more", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const b = laid(shot), wide = b.bar.w / b.point, text = `at ${at} the bar is ${beside(b.bar, b.point)}`;
    const [lo, hi] = range("P207.wide"), e = RANGE_PX / b.point;
    if (wide < lo - e) fail(`[aspect: narrow] [needs: P111 P202 P205] ${text}`);
    if (wide > hi + e) fail(`[aspect: wide] [needs: P111 P202 P205] ${text}`);
  });
});

test("[P208] REQ-WIDTH — the off tray is one piece to one and a half points wide", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const b = laid(shot), wide = b.tray.w / b.point, text = `at ${at} the off tray is ${beside(b.tray, b.point)}`;
    const [lo, hi] = range("P208.wide"), e = RANGE_PX / b.point;
    if (wide < lo - e) fail(`[aspect: narrow] [needs: P111 P203 P205] ${text}`);
    if (wide > hi + e) fail(`[aspect: wide] [needs: P111 P203 P205] ${text}`);
  });
});

test("[P209] REQ-WINDOW — the bar and the off tray keep their place as the window changes", ({ sight }) => {
  const WAITS = "[needs: P108 P202 P203 P204 P205 P206 P207 P208]";
  const first = size(SCREENS[SCREENS.length - 1]), was = laid(sight.screens[first]);
  /** A part's width and its middle, as shares of the board. */
  const share = (b: Laid, r: Rect) => ({ wide: r.w / b.board.drawn.w, at: (middle(r) - b.board.drawn.x) / b.board.drawn.w });
  for (const now of CHANGED) {
    const at = `with the window at ${size(now)}`, shot = sight.changed[size(now)];
    if (sight.still) fail("[needs: P112] the board never held still");
    if (!seen(shot, "board")) fail(`[aspect: gone] ${WAITS} ${at} nothing of the board shows`);
    if (!seen(shot, "bar")) fail(`[aspect: gone] ${WAITS} ${at} nothing of the bar shows`);
    if (!seen(shot, "off-tray")) fail(`[aspect: gone] ${WAITS} ${at} nothing of the off tray shows`);
    const is = laid(shot), one = 1 / is.board.drawn.w;
    for (const [name, a, b] of [["bar", share(was, was.bar), share(is, is.bar)], ["off tray", share(was, was.tray), share(is, is.tray)]] as const) {
      if (Math.abs(b.wide - a.wide) > 0.12 * a.wide + 2 * one) {
        fail(`[aspect: share] ${WAITS} ${at} the ${name} is ${(b.wide * 100).toFixed(1)}% of the board's width, and it was ${(a.wide * 100).toFixed(1)}% at ${first}`);
      }
      if (Math.abs(b.at - a.at) > 0.02 + 2 * one) {
        fail(`[aspect: moved] ${WAITS} ${at} the middle of the ${name} is ${percent(b.at)} of the way across the board, and it was ${percent(a.at)} at ${first}`);
      }
    }
  }
});
