// Piece 7: the checkers on their points.
// What each check is for, and where its lines lie: checks.json. How they are told apart: each.ts; how they stand: stacks.ts.

import type { CheckerSeen } from "./checkers.ts";
import { fail } from "./look.ts";
import { EXACT_PX, RANGE_PX, FRAME_PX, LIMITS } from "./limits.ts";
import { sameColour, wrongColour } from "./rules.ts";
import { CHANGED, SCREENS, note, onEachScreen, size, test, type Shot, type Sight } from "./sight.ts";
import { aside, crooked, median, misplaced, namedPoints, overTheEdge, pieces, shortOfTheEdge, stacksOf } from "./stacks.ts";

const COLOUR: Record<string, string> = { white: "#F4EBD9", black: "#1C1C1E" };
const ALL = Array.from({ length: 24 }, (_, i) => i + 1);
/** How many the API has on a point, and whose; a point draws six at most. */
const held = (points: number[], n: number): { color: string; count: number } => ({ color: points[n] > 0 ? "white" : "black", count: Math.min(6, Math.abs(points[n])) });

test("[P701] REQ-NAMES — each checker has its tag, its colour and its place", ({ sight }) => {
  const all = sight.screens[size(SCREENS[0])].checkers ?? [], of = (color: string) => all.filter((c) => c.color === color).length;
  if (!sight.start) fail("[needs: P611] the server didn't say how the game starts");
  if (all.length !== 30 || of("white") !== 15) fail(`[aspect: count] at the start of a game it found ${all.length} elements tagged "checker", ${of("white")} of them white and ${of("black")} black`);
  for (const n of ALL) {
    const { color, count } = held(sight.start.points, n), found = all.filter((c) => c.loc === String(n) && c.color === color).length;
    if (found !== count) fail(`[aspect: count] with ${count} ${color} checkers on point ${n}, it found ${found} with the \`data-loc\` ${n}`);
  }
});

/**
 * The pieces cut off because they stand past the board's end of their point, in a
 * player's words; null when any of them is cut for another reason. Told only "cut
 * off", a model un-hid the overhang and was back to "off the edge" (run 1798026479).
 */
function cutByTheEdge(shot: Shot, cuts: CheckerSeen[]): string | null {
  const rows = new Set<string>();
  for (const c of cuts) {
    const p = (shot.points ?? []).find((q) => String(q.number) === c.loc)?.drawn, top = Number(c.loc) > 12;
    if (!p || (top ? c.box.y >= p.y - EXACT_PX : c.box.y + c.box.h <= p.y + p.h + EXACT_PX)) return null;
    rows.add(top ? "along the top" : "along the bottom");
  }
  return `${rows.size === 2 ? "along the top and the bottom" : [...rows][0]}, the first piece of a stack hangs over the edge of the board`;
}

test("[P702] REQ-SHOWS — every checker shows, whole", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const all = shot.checkers ?? [], W = "[needs: P701]";
    if (!all.length) fail(`[aspect: hidden] ${W} [seen: I count none] no element is tagged "checker"`);
    for (const [i, a] of all.entries()) for (const b of all.slice(i + 1)) {
      const apart = Math.hypot(a.box.x + a.box.w / 2 - b.box.x - b.box.w / 2, a.box.y + a.box.h / 2 - b.box.y - b.box.h / 2);
      if (a.loc === b.loc && a.box.w > 3 && apart < a.box.w / 3) fail(`[aspect: stacked] ${W} [seen: point ${a.loc}'s stack shows as fewer pieces] at ${at} two checkers of point ${a.loc} are drawn on one spot`);
    }
    const none = all.filter((c) => !c.drawn || c.stands < 0.05 || c.covered > Number(LIMITS["P702.covered"].n));
    // Where the setup check of drawn checkers runs (the gameplay phases), a checker not drawn is its to tell.
    // Said with what is in the way: tree 1798193022 drew the two rows' pieces on the same
    // spots, and "some are hidden or cut off" didn't tell it so.
    const mid = (c: CheckerSeen) => [c.box.x + c.box.w / 2, c.box.y + c.box.h / 2];
    const same = none.flatMap((c) => all.filter((b) => b.loc !== c.loc && Math.hypot(mid(b)[0] - mid(c)[0], mid(b)[1] - mid(c)[1]) < c.box.w / 2).map((b) => [c.loc, b.loc]))[0];
    const onPoints = same && same.every((l) => /^\d+$/.test(String(l)));
    const saw = `I count ${all.length - none.length} of the ${all.length}${onPoints ? `, and point ${same[0]}'s pieces are drawn on the same spot as point ${same[1]}'s` : ""}`;
    if (none.length) fail(`[aspect: hidden] [needs: P701 REQ-RENDER/checker] [seen: ${saw}] at ${at} ${none.length} of the checkers don't show, or only partly; the first is on point ${none[0].loc}`);
    // One partly under another isn't cut off: how they stand and how big they are is P705's and P706's to tell.
    const under = (c: CheckerSeen) => all.some((b) => b !== c && Math.abs(b.box.x - c.box.x) < 0.97 * c.box.w && Math.abs(b.box.y - c.box.y) < 0.97 * c.box.h);
    const cuts = all.filter((c) => Math.abs(c.box.w / c.box.h - 1) < 0.05 && c.drawn && (c.drawn.w < 0.88 * c.box.w - 1 || (c.drawn.h < 0.88 * c.box.h - 1 && !under(c))) && c.fill > 0.7);
    const cut = cuts[0];
    if (cut) fail(`[aspect: clipped] ${W} [seen: ${cutByTheEdge(shot, cuts) ?? `one on point ${cut.loc} is`}] at ${at} a checker on point ${cut.loc} shows ${Math.round(cut.drawn!.w)}×${Math.round(cut.drawn!.h)} px of its ${Math.round(cut.box.w)}×${Math.round(cut.box.h)}`);
  });
});

test("[P703] REQ-PLACE — every checker stands on its own point", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const s = stacksOf(shot), W = "[needs: P303 P307 P701 P702]";
    const wrongs = ALL.map((n) => misplaced(s, n)).filter((w) => w !== null);
    const lost = wrongs.find((w) => /place|down|up/.test(w.aspect));
    if (lost) fail(`${lost.aspect} ${W} [seen: ${lost.seen}] ${lost.seen}`);
    // Everything a player sees in the same look is told together: to one side of the
    // point, over the edge in one row (or right off the board), short of it in the other.
    const off = wrongs.find((w) => w.aspect.includes("offboard"));
    const over = off ? (["offboard", off.seen] as const) : (["past", overTheEdge(s)] as const);
    const all = [["side", aside(s)] as const, over, ["rim", shortOfTheEdge(s)] as const].filter(([, seen]) => seen);
    all.forEach(([aspect, seen], i) => {
      const said = `[aspect: ${aspect}] ${W} [seen: ${seen}] ${seen}`;
      if (i < all.length - 1) note(said);
      else fail(said);
    });
  });
});

/** The piece of each stack that nothing lies over: the one that shows the most. */
function tops(shot: Shot) {
  const s = stacksOf(shot);
  return { s, tops: ALL.flatMap((n) => { const stack = s.on(n); return stack.length ? [stack.reduce((a, b) => (b.paint > a.paint ? b : a))] : []; }) };
}

test("[P704] REQ-ROUND — the checkers are circles", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const not = tops(shot).tops.find((c) => c.drawn && (Math.abs(c.drawn.w - c.drawn.h) > Number(LIMITS["P704.round"].n) || c.fill < 0.72 || c.fill > 0.845));
    if (not) fail(`[aspect: round] [needs: P701 P702 P703] [seen: one on point ${not.loc} isn't] at ${at} a checker on point ${not.loc} is ${Math.round(not.drawn!.w)}×${Math.round(not.drawn!.h)} px and fills ${Math.round(100 * not.fill)}% of that`);
  });
});

test("[P705] REQ-SIZE — a checker is about 80% of a point's width", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const s = stacksOf(shot), W = "[needs: P303 P305 P307 P701 P702 P704]";
    // A point is its column; a page that counts the triangle's own wide end isn't wrong.
    const base = median(s.all.map((p) => p.drawn.w)), say = (of: number) => `at ${at} a checker is ${Math.round(s.d)} px across, ${Math.round((100 * s.d) / of)}% of a point's ${Math.round(of)} px`;
    if (s.d > Number((LIMITS["P705.big"].n as number[])[1]) * Math.max(base, s.unit) + RANGE_PX) fail(`[aspect: big] ${W} ${say(s.unit)}`);
    if (s.d < Number((LIMITS["P705.small"].n as number[])[0]) * Math.min(base, s.unit) - RANGE_PX) fail(`[aspect: small] ${W} ${say(s.unit)}`);
    const by = s.pieces.map((p) => p.d).sort((a, b) => a - b);
    if (by[by.length - 1] - by[0] > Number(LIMITS["P705.mixed"].n)) fail(`[aspect: mixed] ${W} at ${at} one checker is ${Math.round(by[by.length - 1])} px across and another ${Math.round(by[0])} px`);
  });
});

test("[P706] REQ-STACK — a stack stands straight, each piece right against the last", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const s = stacksOf(shot);
    for (const n of ALL) {
      const wrong = crooked(s, n);
      if (wrong) fail(`${wrong.aspect} [needs: P701 P702 P703 P704 P705] at ${at} ${wrong.text}`);
    }
  });
});

test("[P707] REQ-COLOUR — white's and black's checkers are the spec's colours", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    for (const color of ["white", "black"]) {
      // The piece of each stack that nothing lies over.
      for (const c of tops(shot).tops.filter((p) => p.color === color)) {
        const right = c.colours.filter((k) => sameColour(k.hex, COLOUR[color])).reduce((sum, k) => sum + k.share, 0);
        // The spec: more than half of the checker is its own colour, so half or less fails.
        if (right <= Number(LIMITS["P707.colour"].n)) fail(`[aspect: colour] [needs: P701 P702 P703 P705] ${wrongColour(`a ${color} checker`, c, COLOUR[color])}`);
      }
    }
  });
});

test("[P708] REQ-WINDOW — the checkers stay on their points as the window changes", ({ sight }) => {
  if (sight.still) fail("[needs: P112] the board never held still");
  const W = "[needs: P309 P702 P703 P705 P706]", first = size(SCREENS[SCREENS.length - 1]);
  const was = stacksOf(sight.screens[first]);
  for (const now of CHANGED) {
    const at = `with the window at ${size(now)}`, shot = sight.changed[size(now)];
    const there = pieces(shot.checkers).filter((c) => c.stands >= 0.05).length, gone = there < was.pieces.length;
    const count = `I count ${there} of the ${was.pieces.length}`;
    // Pieces that stay behind while the board moves are away from their points first; that
    // some of them are off the screen too is part of it (tree 1798202859: "some of my
    // pieces disappear" of pieces that hadn't moved with the board).
    const is = stacksOf(shot), wrong = ALL.filter((n) => misplaced(is, n)), off = wrong.length ? misplaced(is, wrong[0]) : null;
    const lost = wrong.filter((n) => /place|offboard|down|up/.test(misplaced(is, n)!.aspect));
    const how = lost.length ? `${namedPoints(lost)} are away from ${lost.length === 1 ? "it" : "them"}` : off?.seen;
    if (off) fail(`[aspect: place] ${W} [seen: ${at} ${how}${gone ? `, and ${count}` : ""}] ${at} ${how}`);
    if (gone) fail(`[aspect: missing] ${W} [seen: ${at} ${count}] ${at} ${there} of the ${was.pieces.length} checkers show`);
    const a = was.d / was.unit, b = is.d / is.unit;
    if (Math.abs(b - a) > 0.1 * a + 1.5 / is.unit) fail(`[aspect: uneven] ${W} ${at} a checker is ${Math.round(100 * b)}% of a point's width, and it was ${Math.round(100 * a)}% at ${first}`);
  }
});

/** Where the checkers of our own games stand, the stacks on one point at a time. */
export function inGames(sight: Sight, which: number[], judge: (points: number[], n: number, found: number, color: string, want: number) => void): void {
  if (sight.still) fail("[needs: P112] the board never held still");
  for (const i of which) {
    const game = sight.games[i];
    if (!game) fail("[needs: P611] no game was looked at");
    else if (game.doubt) fail("[needs: P611] " + game.doubt);
    const shown = pieces(game.checkers);
    for (const n of ALL) {
      const { color, count } = held(game.api.points, n);
      judge(game.api.points, n, shown.filter((c) => c.loc === String(n) && c.color === color).length, color, count);
    }
  }
}

test("[P709] REQ-STATE — the checkers stand where the game has them", ({ sight }) => {
  inGames(sight, [0, 1, 2], (_, n, found, color, want) => {
    // A stack of six or more is piece 8's.
    if (want < 6 && found !== want) fail(`[aspect: game] [needs: P701 P702 P703] with ${want} ${color} checkers on point ${n}, ${found} show there`);
  });
  for (const game of sight.games.slice(0, 3)) {
    const s = stacksOf(sight.screens[size(SCREENS[0])], game.checkers), off = ALL.filter((n) => Math.abs(game.api.points[n]) < 6).map((n) => misplaced(s, n)).find((m) => m);
    if (off) fail(`[aspect: game] [needs: P701 P702 P703 P705] with a game of theirs on the board, ${off.seen}`);
  }
});
