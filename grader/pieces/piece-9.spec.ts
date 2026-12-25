// Piece 9: the checkers on the bar, and the ones borne off.
// What each check is for, and where its lines lie: checks.json. They are looked at in a game of ours (games.ts).

import { OFF_AND_BAR } from "./games.ts";
import { EXACT_PX, RANGE_PX, FRAME_PX, LIMITS } from "./limits.ts";
import { fail, type Rect } from "./look.ts";
import { right } from "./layout.ts";
import { SCREENS, size, test, type Sight } from "./sight.ts";
import { inPieces, pieces, stacksOf, type Piece, type Set } from "./stacks.ts";

interface Away { s: Set; tagged: (loc: "bar" | "off", color: string) => Rect[]; of: (loc: "bar" | "off", color: string) => Piece[]; holds: (loc: "bar" | "off", color: string) => number }
function away(sight: Sight): Away {
  const game = sight.games[OFF_AND_BAR];
  if (sight.still) fail("[needs: P112] the board never held still");
  else if (!game) fail("[needs: P611] no game was looked at");
  else if (game.doubt) fail("[needs: P611] " + game.doubt);
  const s = stacksOf(sight.screens[size(SCREENS[0])], game.checkers);
  return { s, tagged: (loc, color) => (game.checkers ?? []).filter((c) => c.loc === loc && c.color === color).map((c) => c.box), of: (loc, color) => pieces(game.checkers).filter((c) => c.loc === loc && c.color === color && c.stands >= 0.05), holds: (loc, color) => game.api[loc][color] };
}
/** The piece as it is drawn: one that lies on its side isn't a circle. */
const drawn = (c: Piece): Rect => c.drawn!;
/** Two of them lie on one spot: the one underneath doesn't show. */
const oneSpot = (all: Rect[], apart: number): boolean => all.some((a, i) => all.slice(i + 1).some((b) => a.w > 2 && Math.hypot(a.x + a.w / 2 - b.x - b.w / 2, a.y + a.h / 2 - b.y - b.h / 2) < apart));
const within = (a: Rect, b: Rect, slack: number): boolean => a.x >= b.x - slack && right(a) <= right(b) + slack && a.y >= b.y - slack && a.y + a.h <= b.y + b.h + slack;

test("[P901] REQ-BAR — a checker that was hit shows on the bar", ({ sight }) => {
  const { s, of, holds } = away(sight), W = "[needs: P202 P701 P702 P902]";
  for (const color of ["white", "black"]) {
    const on = of("bar", color), want = holds("bar", color);
    if (!on.length) fail(color === "white" ? `[aspect: mine] ${W} [seen: I have ${want} there and count none] white has ${want} on the bar and none shows` : `[aspect: theirs] ${W} [seen: the computer has ${want} there and I count none] black has ${want} on the bar and none shows`);
    if (on.length !== want) fail(`[aspect: count] ${W} ${color} has ${want} on the bar and ${on.length} show there`);
    const off = on.find((c) => c.x < s.b.bar.x || c.x > right(s.b.bar) || c.y < s.b.bar.y || c.y > s.b.bar.y + s.b.bar.h);
    const where = off && `it's drawn ${Math.round(Math.abs(off.x - s.b.bar.x - s.b.bar.w / 2))} px from the middle of the bar`;
    if (off) fail(color === "white" ? `[aspect: mineoff] ${W} [seen: ${where}] ${where}` : `[aspect: theirsoff] ${W} [seen: ${where}] ${where}`);
  }
  // In a line down its middle and inside it (Jerry, 12-24): run 1798026479 hung its second piece 20 px over the board and passed.
  const on = [...of("bar", "white"), ...of("bar", "black")], bar = s.b.bar, aside = (c: Piece) => c.x - bar.x - bar.w / 2;
  const worst = on.reduce<Piece | null>((a, c) => (!a || Math.abs(aside(c)) > Math.abs(aside(a)) ? c : a), null);
  if (worst && Math.abs(aside(worst)) > Number(LIMITS["P901.line"].n)) fail(`[aspect: line] ${W} [seen: one of ${worst.color === "white" ? "mine" : "the computer's"} is ${inPieces(Math.abs(aside(worst)), s.d)} to the ${aside(worst) > 0 ? "right" : "left"}] a ${worst.color} checker on the bar is ${Math.round(Math.abs(aside(worst)))} px off its middle`);
  const past = on.find((c) => c.at.y < bar.y - Number(LIMITS["P901.end"].n) || c.at.y + c.at.h > bar.y + bar.h + Number(LIMITS["P901.end"].n));
  if (past) fail(`[aspect: end] ${W} [seen: one of ${past.color === "white" ? "mine" : "the computer's"} reaches past the ${past.y < bar.y + bar.h / 2 ? "top" : "bottom"}] a ${past.color} checker reaches past the ${past.y < bar.y + bar.h / 2 ? "top" : "bottom"} end of the bar`);
});

test("[P902] REQ-BARPIECE — a checker on the bar looks like the others, each on its own spot", ({ sight }) => {
  const { s, of, tagged } = away(sight), on = [...of("bar", "white"), ...of("bar", "black")];
  if (oneSpot([...tagged("bar", "white"), ...tagged("bar", "black")], s.d * Number(LIMITS["P902.stacked"].n) - RANGE_PX)) fail("[aspect: stacked] [needs: P701 P702] [seen: the bar shows fewer than are on it] two checkers on the bar are drawn on one spot");
  for (const c of on) {
    if (Math.abs(c.d - s.d) > Number(LIMITS["P902.size"].n)) fail(`[aspect: size] [needs: P701 P702 P705] a ${c.color} checker on the bar is ${Math.round(c.d)} px across, and one on a point ${Math.round(s.d)} px`);
  }
});

test("[P903] REQ-OFF — a checker that was borne off shows in the tray", ({ sight }) => {
  const { s, of, holds } = away(sight), W = "[needs: P203 P701 P702 P906]";
  for (const color of ["white", "black"]) {
    const all = of("off", color), want = holds("off", color);
    if (all.length < want) fail(`[aspect: off] ${W} [seen: ${color === "white" ? "I've" : "the computer has"} taken off ${want} and I count ${all.length}] ${color} has borne off ${want} and ${all.length} show`);
    if (all.length > want) fail(`[aspect: count] ${W} ${color} has borne off ${want} and ${all.length} show`);
    const out = all.find((c) => !within(drawn(c), s.b.tray, Number(LIMITS["P903.outside"].n)));
    const t = s.b.tray, o = out && drawn(out);
    const over = o ? ([["left", t.x - o.x], ["right", right(o) - right(t)], ["top", t.y - o.y], ["bottom", o.y + o.h - t.y - t.h]] as [string, number][]).sort((a, b) => b[1] - a[1])[0] : null;
    if (over) fail(`[aspect: outside] ${W} [seen: one of ${color === "white" ? "mine" : "the computer's"} reaches ${Math.round(over[1])} px past its ${over[0]} edge] a ${color} checker that was borne off reaches past the off tray`);
  }
});

test("[P904] REQ-LYING — a checker in the tray doesn't stand on its edge", ({ sight }) => {
  const { of } = away(sight);
  for (const c of [...of("off", "white"), ...of("off", "black")]) {
    const box = Math.abs(c.box.w - drawn(c).w) <= 2 ? c.box : drawn(c);
    // Seen from above it is a circle, and that is fine too: only one standing on its edge is wrong.
    if (box.h > box.w + Number(LIMITS["P904.lying"].n)) fail(`[aspect: lying] [needs: P701 P702 P903] [seen: one of ${c.color === "white" ? "mine" : "the computer's"} is ${Math.round(box.w)} px wide and ${Math.round(box.h)} px tall] a ${c.color} checker in the off tray is ${Math.round(box.w)} px wide and ${Math.round(box.h)} px tall`);
  }
});

test("[P905] REQ-END — the player's checkers lie at their own end of the tray", ({ sight }) => {
  const { s, of } = away(sight), centre = s.b.tray.y + s.b.tray.h / 2, W = "[needs: P303 P701 P702 P903]";
  const slack = Number(LIMITS["P905.trayend"].n);
  // White bears off past point 1, at the bottom; black's at the top.
  const white = of("off", "white").filter((c) => c.y < centre - slack);
  if (white.length) fail(`[aspect: trayend] ${W} [seen: ${white.length} of mine ${white.length === 1 ? "is" : "are"} at the top end] ${white.length} of white's checkers borne off lie at the computer's end`);
  const black = of("off", "black").filter((c) => c.y > centre + slack);
  if (black.length) fail(`[aspect: trayend] ${W} [seen: ${black.length} of the computer's ${black.length === 1 ? "is" : "are"} at the bottom end] ${black.length} of black's checkers borne off lie at the player's end`);
});

test("[P906] REQ-OWNSPOT — the checkers in the tray can be told apart", ({ sight }) => {
  const { tagged } = away(sight);
  for (const color of ["white", "black"]) {
    if (oneSpot(tagged("off", color), Number(LIMITS["P906.stacked"].n) - RANGE_PX)) fail(`[aspect: stacked] [needs: P701 P702] [seen: the off tray shows fewer than are in it] two ${color} checkers in the off tray are drawn on one spot`);
  }
});
