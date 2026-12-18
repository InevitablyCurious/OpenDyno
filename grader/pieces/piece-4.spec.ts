// Piece 4: the points' colours.
// What each check is for, and where its lines lie: checks.json.

import { fail } from "./look.ts";
import { points, pointsOf, type Point } from "./layout.ts";
import { sameColour, wrongColour } from "./rules.ts";
import { onEachScreen, test, type Shot } from "./sight.ts";

const LIGHT = "#D9A066", DARK = "#8A4B2A";

/** The one of the two colours that more of the point is. */
function nearer(p: Point): string {
  const share = (hex: string) => p.colours.filter((c) => sameColour(c.hex, hex)).reduce((sum, c) => sum + c.share, 0);
  return share(LIGHT) >= share(DARK) ? LIGHT : DARK;
}
const coloursOf = (shot: Shot): Map<number, string> => new Map(pointsOf(shot).all.map((p) => [p.n, nearer(p)]));

test("[P401] REQ-COLOUR — every point is one of the two colours", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const wrong = pointsOf(shot).all.flatMap((p) => wrongColour(`point ${p.n}`, p, nearer(p)) ?? []), rest = wrong.length - 1;
    if (!wrong.length) return;
    fail(`[aspect: colour] ${wrong[0]}${rest ? `, and ${rest} more ${rest === 1 ? "point is" : "points are"} wrong too` : ""}`);
  });
});

test("[P402] REQ-ALTERNATE — neighbouring points are different colours", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const is = coloursOf(shot), W = "[needs: P303 P401]";
    if (new Set(is.values()).size === 1) fail(`[aspect: onecolour] ${W} all 24 points are ${is.get(1)}`);
    // Within each quarter: the bar stands between 6 and 7, and between 18 and 19.
    const pair = Array.from({ length: 23 }, (_, i) => i + 1).find((n) => n % 6 && is.get(n) === is.get(n + 1));
    if (pair) fail(`[aspect: alike] ${W} [seen: ${points([pair, pair + 1])} match] ${points([pair, pair + 1])} are both ${is.get(pair)}`);
  });
});

test("[P403] REQ-FACING — facing points are different colours", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const is = coloursOf(shot);
    const n = Array.from({ length: 12 }, (_, i) => i + 13).find((k) => is.get(k) === is.get(25 - k));
    if (n) fail(`[aspect: alike] [needs: P303 P401 P402] point ${n} and point ${25 - n}, straight across from it, are both ${is.get(n)}`);
  });
});
