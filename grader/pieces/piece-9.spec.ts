// Piece 9: the checkers on the bar, and the ones borne off.
// What each check is for, and where its lines lie: checks.json. They are looked at in a game of ours (games.ts).

import { OFF_AND_BAR } from "./games.ts";
import { EXACT_PX, RANGE_PX, FRAME_PX, LIMITS } from "./limits.ts";
import { fail, type Rect } from "./look.ts";
import { right } from "./layout.ts";
import { SCREENS, note, size, test, type Sight } from "./sight.ts";
import { inPieces, pieces, stacksOf, type Piece, type Set } from "./stacks.ts";

interface Away { s: Set; covered: (loc: "bar" | "off", color: string) => number; tagged: (loc: "bar" | "off", color: string) => Rect[]; of: (loc: "bar" | "off", color: string) => Piece[]; holds: (loc: "bar" | "off", color: string) => number }
function away(sight: Sight): Away {
  const game = sight.games[OFF_AND_BAR];
  if (sight.still) fail("[needs: P112] the board never held still");
  else if (!game) fail("[needs: P611] no game was looked at");
  else if (game.doubt) fail("[needs: P611] " + game.doubt);
  const s = stacksOf(sight.screens[size(SCREENS[0])], game.checkers);
  const all = game.checkers ?? [], shows = pieces(all).filter((c) => c.stands >= 0.05);
  // How many are there with something other than a piece drawn over them. Run 1798317116 drew its
  // hit pieces behind the bar, and was told they lay on one spot.
  const near = (a: Rect, x: number, y: number) => Math.hypot(x - a.x - a.w / 2, y - a.y - a.h / 2) < a.w / 2;
  const unseen = all.filter((c) => c.meant && !shows.some((o) => near(c.box, o.x, o.y)));
  const over = unseen.filter((c) => c.covered > 0.5 && c.stands < 0.05);
  // One right under a covered one has no paint of its own to go by: it is covered with it.
  const under = unseen.filter((c) => over.includes(c) || (!c.paint && over.some((o) => near(c.box, o.box.x + o.box.w / 2, o.box.y + o.box.h / 2))));
  const covered = (loc: "bar" | "off", color: string) => under.filter((c) => c.loc === loc && c.color === color).length;
  return { s, covered, tagged: (loc, color) => (game.checkers ?? []).filter((c) => c.loc === loc && c.color === color).map((c) => c.box), of: (loc, color) => pieces(game.checkers).filter((c) => c.loc === loc && c.color === color && c.stands >= 0.05), holds: (loc, color) => game.api[loc][color] };
}
/** The piece as it is drawn: one that lies on its side isn't a circle. */
const drawn = (c: Piece): Rect => c.drawn!;
/** Two of them lie on one spot: the one underneath doesn't show. */
const oneSpot = (all: Rect[], apart: number): boolean => all.some((a, i) => all.slice(i + 1).some((b) => a.w > 2 && Math.hypot(a.x + a.w / 2 - b.x - b.w / 2, a.y + a.h / 2 - b.y - b.h / 2) < apart));
const OVER = "something else on the page is drawn over";
const within = (a: Rect, b: Rect, slack: number): boolean => a.x >= b.x - slack && right(a) <= right(b) + slack && a.y >= b.y - slack && a.y + a.h <= b.y + b.h + slack;

/** What is wrong, all of it that shows in one look: each told, the check ending on the last. */
function tell(all: (string | false | null | undefined)[]): void {
  const said = all.filter((m): m is string => Boolean(m));
  said.slice(0, -1).forEach(note);
  if (said.length) fail(said[said.length - 1]);
}

test("[P901] REQ-BAR — a checker that was hit shows on the bar", ({ sight }) => {
  const { s, of, holds, tagged, covered } = away(sight), bar = s.b.bar;
  const W = "[needs: P202 P701 P702 P902]";
  // Where they stand is seen whether or not they lie on one another: tree 1798204931 piled
  // three on one spot, a quarter of a piece to the right, and only the pile was told.
  const place = "[needs: P202 P701 P702]";
  const boxes = (["white", "black"] as const).flatMap((color) => tagged("bar", color).map((box) => ({ color, box })));
  const by = (b: Rect) => b.x + b.w / 2 - bar.x - bar.w / 2;
  // In a line down its middle and inside it (Jerry, 12-24): run 1798026479 hung its second piece 20 px over the board and passed.
  const far = boxes.filter(({ box }) => Math.abs(by(box)) > Number(LIMITS["P901.line"].n));
  const gone = boxes.some(({ box }) => box.x + box.w / 2 < bar.x || box.x + box.w / 2 > right(bar));
  const most = Math.max(0, ...far.map(({ box }) => Math.abs(by(box)))), oneWay = far.every(({ box }) => by(box) > 0) ? "right" : far.every(({ box }) => by(box) < 0) ? "left" : null;
  const who = far.length === 1 ? `one of ${far[0].color === "white" ? "mine" : "the computer's"} is` : far.length === boxes.length ? `all ${far.length} are` : `${far.length} of the ${boxes.length} are`;
  const line = far.length && !gone && `[aspect: line] ${place} [seen: ${who} ${inPieces(most, s.d)} ${oneWay ? `to the ${oneWay}` : "off to the sides"}] ${far.length} of the ${boxes.length} checkers on the bar are up to ${Math.round(most)} px off its middle`;
  const over = boxes.find(({ box }) => box.y < bar.y - Number(LIMITS["P901.end"].n) || box.y + box.h > bar.y + bar.h + Number(LIMITS["P901.end"].n));
  const where = over && (over.box.y < bar.y + bar.h / 2 - over.box.h / 2 ? "top" : "bottom");
  const end = over && `[aspect: end] ${place} [seen: one of ${over.color === "white" ? "mine" : "the computer's"} reaches past the ${where}] a ${over.color} checker reaches past the ${where} end of the bar`;
  const shown = (["white", "black"] as const).map((color) => {
    const on = of("bar", color), want = holds("bar", color), under = covered("bar", color);
    // Covered ones are told as covered, whether or not they also lie on one another.
    if (!on.length && under >= want) {
      const why = `${want} there and count none, ${OVER} ${want === 1 ? "it" : "them"}`;
      return color === "white" ? `[aspect: mine] ${place} [seen: I have ${why}] white has ${why}` : `[aspect: theirs] ${place} [seen: the computer has ${want} there and I count none, ${OVER} ${want === 1 ? "it" : "them"}] black has ${why}`;
    }
    if (!on.length) return color === "white" ? `[aspect: mine] ${W} [seen: I have ${want} there and count none] white has ${want} on the bar and none shows` : `[aspect: theirs] ${W} [seen: the computer has ${want} there and I count none] black has ${want} on the bar and none shows`;
    if (on.length !== want) return `[aspect: count] ${under ? place : W} ${color} has ${want} on the bar and ${on.length} show there${under ? `; ${OVER} ${under === 1 ? "one" : under} of them` : ""}`;
    const off = on.find((c) => c.x < bar.x || c.x > right(bar) || c.y < bar.y || c.y > bar.y + bar.h);
    if (!off) return null;
    const at = `it's drawn ${Math.round(Math.abs(off.x - bar.x - bar.w / 2))} px from the middle of the bar`;
    return color === "white" ? `[aspect: mineoff] ${W} [seen: ${at}] ${at}` : `[aspect: theirsoff] ${W} [seen: ${at}] ${at}`;
  });
  tell([...shown, line, end]);
});

test("[P902] REQ-BARPIECE — a checker on the bar looks like the others, each on its own spot", ({ sight }) => {
  const { s, of, tagged, covered } = away(sight), on = [...of("bar", "white"), ...of("bar", "black")];
  const all = [...tagged("bar", "white"), ...tagged("bar", "black")];
  const under = covered("bar", "white") + covered("bar", "black");
  const seen = on.length < all.length && !under ? `there are ${all.length} on it and I count ${on.length}` : `two of the ${all.length} on it lie almost on top of each other`;
  if (oneSpot(all, s.d * Number(LIMITS["P902.stacked"].n) - RANGE_PX)) fail(`[aspect: stacked] [needs: P701 P702] [seen: ${seen}] two checkers on the bar are drawn on one spot`);
  for (const c of on) {
    if (Math.abs(c.d - s.d) > Number(LIMITS["P902.size"].n)) fail(`[aspect: size] [needs: P701 P702 P705] a ${c.color} checker on the bar is ${Math.round(c.d)} px across, and one on a point ${Math.round(s.d)} px`);
  }
});

test("[P903] REQ-OFF — a checker that was borne off shows in the tray", ({ sight }) => {
  const { s, of, holds, tagged, covered } = away(sight), W = "[needs: P203 P701 P702 P906]";
  for (const color of ["white", "black"]) {
    const all = of("off", color), want = holds("off", color);
    if (all.length < want) {
      // Why they don't show, when the other side's lie on them (tree 1798208433 spread both
      // colours over the whole tray).
      const other = tagged("off", color === "white" ? "black" : "white");
      const under = tagged("off", color).filter((a) => other.some((b) => Math.hypot(a.x - b.x, a.y - b.y) < a.w / 2)).length;
      const missing = want - all.length, others = color === "white" ? "the computer's" : "mine";
      const over = covered("off", color);
      const why = over >= missing ? `, ${OVER} ${all.length ? "the rest" : "them"}` : under >= missing ? `, and ${others} are drawn on top of the ${missing === 1 ? "other one" : `other ${missing}`}` : "";
      fail(`[aspect: off] ${over >= missing ? W.replace(" P906", "") : W} [seen: ${color === "white" ? "I've" : "the computer has"} taken off ${want} and I count ${all.length}${why}] ${color} has borne off ${want} and ${all.length} show`);
    }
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
  // Where each is drawn, whether or not another lies on it: what runs into the other
  // side's end is seen in the same look as what it covers.
  const { s, tagged } = away(sight), tray = s.b.tray, W = "[needs: P303 P701 P702]";
  const slack = Number(LIMITS["P905.trayend"].n) + s.d / 4;
  const by = (b: Rect) => b.y + b.h / 2 - tray.y - tray.h / 2;
  // White bears off past point 1, at the bottom; black's at the top. Pieces that start at
  // their own end and run into the other are told as that: "1 of mine is at the top end" read
  // like one stray piece, and the model left the tray as it was (tree 1798210262).
  const ends = (color: "white" | "black") => {
    const mine = color === "white", all = tagged("off", color), wrong = all.filter((b) => (mine ? -by(b) : by(b)) > slack).length;
    if (!wrong) return null;
    const own = mine ? "bottom" : "top", far = mine ? "top" : "bottom", whose = mine ? "mine" : "the computer's";
    return wrong < all.length ? `${whose} run from the ${own} end of the tray right past the middle to the ${far}` : `all ${wrong} of ${whose} are at the ${far} end`;
  };
  const seen = [ends("white"), ends("black")].filter(Boolean).join(", and ");
  if (seen) fail(`[aspect: trayend] ${W} [seen: ${seen}] ${seen}`);
});

test("[P906] REQ-OWNSPOT — the checkers in the tray can be told apart", ({ sight }) => {
  const { tagged, of, covered } = away(sight);
  for (const color of ["white", "black"]) {
    if (oneSpot(tagged("off", color), Number(LIMITS["P906.stacked"].n) - RANGE_PX)) {
      const all = tagged("off", color).length, shown = of("off", color).length, whose = color === "white" ? "mine" : "the computer's";
      const seen = shown < all && !covered("off", color) ? `${all} of ${whose} are in it and I count ${shown}` : `two of ${whose} lie almost on top of each other`;
      fail(`[aspect: stacked] [needs: P701 P702] [seen: ${seen}] two ${color} checkers in the off tray are drawn on one spot`);
    }
  }
});
