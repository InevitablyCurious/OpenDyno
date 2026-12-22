// Piece 3: the 24 points.
// What each check is for, and where its lines lie: checks.json. How the points are told apart: points.ts.

import { fail, percent } from "./look.ts";
import { EXACT_PX, RANGE_PX, FRAME_PX, LIMITS } from "./limits.ts";
import { middle, points, pointsOf, right, type Point, type Points } from "./layout.ts";
import { sameColour, wrongColour } from "./rules.ts";
import { CHANGED, SCREENS, onEachScreen, size, test } from "./sight.ts";

/** Its widths from the board's edge inward, whichever row it is in. */
const inward = (p: Point): number[] => (p.top ? p.widths : [...p.widths].reverse());
const one = (ns: number[], is: string, are: string): string => `${points(ns)} ${ns.length === 1 ? is : are}`;
const tagged = (ns: number[]): string => `element${ns.length === 1 ? "" : "s"} tagged as ${one(ns, "was", "were")}`;
const row = (top: boolean): string => (top ? "top" : "bottom");

test("[P301] REQ-NAMES — 24 points, numbered 1 to 24", ({ sight }) => {
  const shot = sight.screens[size(SCREENS[0])];
  if (shot.doubt) fail(`[needs: P112] the board never held still at ${size(SCREENS[0])}: ${shot.doubt}`);
  const found = shot.points ?? [], numbers = found.map((p) => p.number);
  const missing = Array.from({ length: 24 }, (_, i) => i + 1).filter((n) => !numbers.includes(String(n)));
  const twice = [...new Set(numbers.filter((n, i) => numbers.indexOf(n) !== i))];
  const odd = numbers.filter((n) => !/^([1-9]|1\d|2[0-4])$/.test(n));
  if (!found.length) fail('[aspect: count] it found 0 elements tagged "point"');
  if (missing.length) fail(`[aspect: count] it found ${found.length} elements tagged "point", and none for ${points(missing)}`);
  if (twice.length) fail(`[aspect: count] it found ${found.length} elements tagged "point", and more than one numbered ${twice.slice(0, 4).join(", ")}`);
  if (odd.length) fail(`[aspect: count] it found ${found.length} elements tagged "point", and one is numbered "${odd[0]}"`);
});

test("[P302] REQ-SHOWS — every point shows", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const all = (shot.points ?? []).map((p) => ({ ...p, n: Number(p.number) }));
    if (!all.length) fail("[aspect: none] [needs: P301] no element is tagged \"point\"");
    const none = all.filter((p) => !p.drawn).map((p) => p.n);
    if (none.length) fail(`[aspect: none] nothing on the page changed when the ${tagged(none)} hidden`);
    const lost = all.filter((p) => p.stands < 0.05).map((p) => p.n);
    if (lost.length) fail(`[aspect: none] nothing on the page changed when the ${tagged(lost)} hidden`);
    const over = all.filter((p) => p.covered > Number(LIMITS["P302.covered"].n));
    if (over.length) fail(`[aspect: covered] [needs: P502 P602 P702] something else lies over ${points(over.map((p) => p.n))}`);
  });
});

test("[P303] REQ-ORDER — the points stand in the board's order", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const s = pointsOf(shot);
    const reads = (top: boolean) => s.all.filter((p) => p.top === top).sort((a, b) => middle(a.drawn) - middle(b.drawn)).map((p) => p.n);
    const wrong = s.all.filter((p) => p.top !== p.n > 12 || Math.abs(middle(p.drawn) - s.place(p.n)) > 0.6 * s.unit);
    if (!wrong.length) return;
    const top = reads(true), bottom = reads(false);
    const inOrder = top.every((n, i) => n === 13 + i) && bottom.every((n, i) => n === 12 - i) && top.length === 12;
    // In the right order but not where they belong: that is how they fill the board, P307's to tell.
    const away = one(wrong.map((p) => p.n), "stands away from its place", "stand away from their place");
    if (inOrder) fail(`[aspect: order] [needs: P307] [seen: ${away}] ${away}`);
    fail(`[aspect: order] [needs: P204 P205] [seen: the top row reads ${top.join(" ")} and the bottom row ${bottom.join(" ")}] the rows are out of order`);
  });
});

test("[P304] REQ-TRIANGLE — each point is a triangle with its wide end on the board's edge", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const s = pointsOf(shot);
    const W = "[needs: P302 P303]";
    const bad = (test: (p: Point, w: number[]) => boolean) => s.all.filter((p) => test(p, inward(p)));
    const most = (w: number[]) => Math.max(...w);
    // Wide at its inner end, narrow at the edge. One as wide all along (a stripe) is told below.
    const out = bad((_, w) => w[9] > 1.5 * w[0]);
    const tops = out.filter((p) => p.top), bottoms = out.filter((p) => !p.top);
    if (tops.length === 12 && !bottoms.length) fail(`[aspect: outwardtop] ${W} [seen: the wide ends are on the inside] the top row's points are widest toward the middle`);
    if (bottoms.length === 12 && !tops.length) fail(`[aspect: outwardbottom] ${W} [seen: the wide ends are on the inside] the bottom row's points are widest toward the middle`);
    const stripe = bad((_, w) => w[9] > 0.6 * w[0] && w[9] <= 1.5 * w[0] && w[5] > 0.6 * w[0]);
    if (stripe.length === 24) fail(`[aspect: stripe] ${W} at ${at} every point is as wide near the middle as at the edge`);
    const edge = (p: Point) => p.top ? p.drawn.y - s.b.field.y : s.b.field.y + s.b.field.h - (p.drawn.y + p.drawn.h);
    const off = s.all.filter((p) => edge(p) > Number(LIMITS["P304.float"].n));
    if (off.length) fail(`[aspect: float] ${W} [needs: P111] [seen: ${one(off.map((p) => p.n), "starts", "start")} away from the edge] at ${at} ${one(off.map((p) => p.n), "starts", "start")} away from the edge`);
    const not = bad((_, w) => !(w[0] >= 0.8 * most(w) && w[5] > 0.2 * w[0] && w[5] < 0.75 * w[0] && w[9] < 0.35 * w[0]));
    if (not.length) {
      const p = not[0], w = inward(p);
      fail(`[aspect: shape] ${W} at ${at} ${one(not.map((q) => q.n), "doesn't", "don't")} narrow from the edge to a tip: point ${p.n} is ${Math.round(w[0])} px wide at the board's edge, ${Math.round(w[5])} half way and ${Math.round(w[9])} at its end`);
    }
  });
});

test("[P305] REQ-SIZE — all 24 points are the same size", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const s = pointsOf(shot), W = "[needs: P302 P303 P304]";
    for (const [aspect, word, of] of [["width", "wide", (p: Point) => p.drawn.w], ["length", "long", (p: Point) => p.drawn.h]] as const) {
      const by = [...s.all].sort((a, b) => of(a) - of(b)), small = by[0], big = by[23];
      const text = `at ${at} point ${big.n} is ${Math.round(of(big))} px ${word} and point ${small.n} ${Math.round(of(small))} px`;
      if (of(big) - of(small) > Number(LIMITS[`P305.${aspect}`].n)) fail(aspect === "width" ? `[aspect: width] ${W} ${text}` : `[aspect: length] ${W} ${text}`);
    }
  });
});

test("[P306] REQ-GAP — the tips leave about a quarter of half the board's height", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const s = pointsOf(shot), W = "[needs: P302 P303 P304 P305]";
    const raw = Array.from({ length: 12 }, (_, i) => {
      const a = s.by.get(13 + i)!.drawn, b = s.by.get(12 - i)!.drawn;
      return b.y - (a.y + a.h);
    });
    // "Half the board's height" may be read with the frame (the drawn board) or without it (the felt):
    // take the reading kinder to the page — the smaller half for the lower end, the larger for the upper.
    const feltHalf = s.half, boardHalf = s.b.board.drawn.h / 2;
    const [lo, hi] = LIMITS["P306.gap"].n as [number, number];
    const near = Math.min(...raw), far = Math.max(...raw);
    if (near / feltHalf <= 0.01) fail(`[aspect: touching] ${W} [seen: at least one pair of tips meets] at ${at} they touch`);
    if (near < lo * feltHalf - RANGE_PX) fail(`[aspect: tooclose] ${W} at ${at} the gap between the tips is ${percent(near / feltHalf)} of half the board's height`);
    if (far > hi * boardHalf + RANGE_PX) fail(`[aspect: toowide] ${W} at ${at} the gap between the tips is ${percent(far / boardHalf)} of half the board's height`);
  });
});

test("[P307] REQ-FILL — six points fill each half from side to side", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    // Room left beside a bar or a tray of the wrong width is their mistake, not the points'.
    const s = pointsOf(shot), W = "[needs: P204 P205 P207 P208 P302 P305]", { field, bar, tray } = s.b;
    const per = Number(LIMITS["P307.column"].n), [narrowest, widest] = LIMITS["P307.wide"].n as [number, number];
    const middleOff = Number(LIMITS["P307.middle"].n);
    for (const top of [true, false]) {
      const inRow = s.all.filter((p) => p.top === top);
      for (const [name, from, to] of [["left", field.x, bar.x], ["right", right(bar), tray.x]] as const) {
        const six = inRow.filter((p) => middle(p.drawn) > from - 2 && middle(p.drawn) < to + 2).sort((a, b) => a.drawn.x - b.drawn.x);
        const where = `the ${row(top)} row's ${name} half`;
        if (six.length !== 6) fail(`[aspect: six] ${W} [needs: P303] at ${at} ${where} holds ${six.length} points`);
        // A point's column is the geometric half split into six, from the frame to the bar or tray — never its tagged box.
        const colW = (to - from) * per;
        six.forEach((p, k) => {
          const off = middle(p.drawn) - (from + (k + 0.5) * colW), text = `point ${p.n} is ${Math.round(p.drawn.w)} px wide and its column ${Math.round(colW)} px`;
          if (p.drawn.w < narrowest * colW - RANGE_PX) fail(`[aspect: empty] ${W} at ${at} ${text} in ${where}`);
          if (p.drawn.w > widest * colW + RANGE_PX) fail(`[aspect: overlap] ${W} at ${at} ${text} in ${where}`);
          if (Math.abs(off) > middleOff) fail(`[aspect: empty] ${W} at ${at} point ${p.n} is ${Math.round(Math.abs(off))} px off the middle of its column in ${where}`);
        });
      }
    }
  });
});

test("[P308] REQ-CLEAN — nothing is written on a point", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const on = (shot.points ?? []).filter((p) => p.written);
    if (on.length) fail(`[aspect: text] [needs: P301] "${on[0].written}" on point ${on[0].number}${on.length > 1 ? `, and text on ${on.length - 1} more` : ""}`);
  });
});

test("[P309] REQ-WINDOW — the points keep their place and their share as the window changes", ({ sight }) => {
  if (sight.still) fail("[needs: P112] the board never held still");
  const W = "[needs: P108 P209 P302 P303 P304 P305 P306 P307]";
  const first = size(SCREENS[SCREENS.length - 1]), was = pointsOf(sight.screens[first]);
  for (const now of CHANGED) {
    const at = `with the window at ${size(now)}`, shot = sight.changed[size(now)];
    const there = (shot.points ?? []).filter((p) => p.drawn && p.stands >= 0.05).length;
    if (there !== 24) fail(`[aspect: gone] ${W} ${at} only ${there} of the 24 points show`);
    const is = pointsOf(shot), px = 1.5 / is.b.field.w;
    const share = (s: Points, p: Point) => ({ x: (middle(p.drawn) - s.b.field.x) / s.b.field.w, w: p.drawn.w / s.b.field.w, h: p.drawn.h / s.b.field.h });
    for (const p of was.all) {
      const a = share(was, p), q = is.by.get(p.n)!, b = share(is, q);
      if (q.top !== p.top || Math.abs(b.x - a.x) > 0.02 + px) fail(`[aspect: moved] ${W} ${at} point ${p.n} is ${percent(b.x)} of the way across the board, and it was ${percent(a.x)} at ${first}`);
      if (Math.abs(b.w - a.w) > 0.12 * a.w + 2 * px) fail(`[aspect: share] ${W} ${at} point ${p.n} is ${(100 * b.w).toFixed(1)}% of the board's width, and it was ${(100 * a.w).toFixed(1)}% at ${first}`);
      if (Math.abs(b.h - a.h) > 0.1 * a.h + 2 * px) fail(`[aspect: share] ${W} ${at} point ${p.n} is ${(100 * b.h).toFixed(1)}% of the board's height, and it was ${(100 * a.h).toFixed(1)}% at ${first}`);
    }
  }
});

test("[P310] REQ-COLUMN — each point's tag is on its column", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const s = pointsOf(shot), W = "[needs: P302 P303 P304 P305 P307]";
    for (const p of s.all) {
      const slack = Number(LIMITS["P310.column"].n);
      const inside = p.drawn.x >= p.box.x - slack && right(p.drawn) <= right(p.box) + slack && p.drawn.y >= p.box.y - slack && p.drawn.y + p.drawn.h <= p.box.y + p.box.h + slack;
      if (!inside) fail(`[aspect: column] ${W} at ${at} the element tagged as point ${p.n} doesn't hold all of its triangle`);
      if (p.box.w > 1.3 * s.unit) fail(`[aspect: column] ${W} at ${at} the element tagged as point ${p.n} is ${Math.round(p.box.w)} px wide and a point there ${Math.round(s.unit)} px`);
      if (p.box.h > 1.25 * s.half) fail(`[aspect: column] ${W} at ${at} the element tagged as point ${p.n} is ${Math.round(p.box.h)} px tall and half the board ${Math.round(s.half)} px`);
    }
  });
});

const LIGHT = String(LIMITS["P311.colour"].n), DARK = "#8A4B2A";

/** The one of the two colours that more of the point is (as P401 judges it). */
function nearer(p: Point): string {
  const share = (hex: string) => p.colours.filter((c) => sameColour(c.hex, hex)).reduce((sum, c) => sum + c.share, 0);
  return share(LIGHT) >= share(DARK) ? LIGHT : DARK;
}

test("[P311] REQ-POINT-COLOUR — the points are the one colour for now", ({ sight }) => {
  // From piece 4 on, P401 owns the point colours; BENCH_PIECE is the highest piece in scope.
  if (Number(process.env.BENCH_PIECE ?? "9") >= 4) return;
  onEachScreen(sight, (shot) => {
    const wrong = pointsOf(shot).all.flatMap((p) => {
      return wrongColour(`point ${p.n}`, p, nearer(p)) ?? [];
    }), rest = wrong.length - 1;
    if (!wrong.length) return;
    fail(`[aspect: colour] [needs: P302] ${wrong[0]}${rest ? `, and ${rest} more ${rest === 1 ? "point is" : "points are"} wrong too` : ""}`);
  });
});
