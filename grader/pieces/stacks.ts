// How the checkers stand on the board: what pieces 7, 8 and 9 are measured against.

import type { CheckerSeen } from "./checkers.ts";
import { middle, pointsOf, type Point, type Points } from "./layout.ts";
import { EXACT_PX, RANGE_PX, FRAME_PX, LIMITS } from "./limits.ts";
import type { Rect } from "./look.ts";
import type { Shot } from "./sight.ts";

/** A checker that shows: its circle, its middle and how wide it is. */
export interface Piece extends CheckerSeen { at: Rect; x: number; y: number; d: number }

/** The checkers that show. A piece partly under the next one in its stack still has its whole circle in its own box. */
export function pieces(all: CheckerSeen[] | undefined): Piece[] {
  return (all ?? []).flatMap((c) => {
    const paint = c.drawn;
    if (!paint || paint.w < 3 || paint.h < 3) return [];
    // How wide it is, is its paint's to say: an outline may reach past its box. Where its middle is, is its box's.
    const near = (a: number, b: number) => Math.abs(a - b) <= 2 + 0.12 * b, d = paint.w;
    const whole = near(c.box.w, d) && near(c.box.h, d) && Math.abs(middle(c.box) - middle(paint)) <= 2;
    const at = whole ? { x: middle(c.box) - d / 2, y: c.box.y + (c.box.h - d) / 2, w: d, h: d } : paint;
    return [{ ...c, at, x: middle(at), y: at.y + at.h / 2, d }];
  });
}

export const median = (ns: number[]): number => [...ns].sort((a, b) => a - b)[Math.floor(ns.length / 2)] ?? 0;

/** The board's points with the checkers of one look at it. */
export interface Set extends Points { pieces: Piece[]; d: number; on: (n: number) => Piece[]; point: (n: number) => Point }

/** `checkers`: those of a game of ours, seen in the same window as the shot. */
export function stacksOf(shot: Shot, checkers = shot.checkers): Set {
  const board = pointsOf(shot), all = pieces(checkers);
  const point = (n: number) => board.by.get(n)!;
  return {
    ...board, pieces: all, d: median(all.filter((p) => p.loc !== "off").map((p) => p.d)), point,
    // From the board's edge inward.
    on: (n) => all.filter((p) => p.loc === String(n)).sort((a, b) => (point(n).top ? a.y - b.y : b.y - a.y)),
  };
}

/** A length in pieces, as a player would say it. */
export function inPieces(px: number, d: number): string {
  const q = Math.round((4 * px) / d) / 4;
  if (q < 0.25) return "a little";
  if (q < 1) return `about ${q === 0.25 ? "a quarter of a piece" : q === 0.5 ? "half a piece" : "three quarters of a piece"}`;
  if (q === 1) return "about a whole piece";
  const part = ["", " and a quarter", " and a half", " and three quarter"][Math.round(4 * (q % 1))];
  return `about ${Math.floor(q)}${part} pieces`;
}

/** How far in from the board's edge a stack's first piece starts, in px; below 0 it hangs over. */
const start = (p: Point, first: Piece): number => (p.top ? first.at.y - p.drawn.y : p.drawn.y + p.drawn.h - (first.at.y + first.at.h));

/**
 * WHICH ROW, WHICH WAY, HOW FAR. A stack fault that didn't name its row left the
 * model to guess, and it guessed the row that was right (R-0070: it reversed
 * itself 48 times; run 1798026479: "off the edge" → hidden → "cut off" → shown
 * again, when only the bottom row stood a piece too low). `wrong` picks the
 * stacks the line is about, by how far in they start; null when none is.
 */
export function atTheEdge(s: Set, wrong: (inFrom: number) => boolean): string | null {
  const rows = [true, false].flatMap((top) => {
    const all = Array.from({ length: 24 }, (_, i) => i + 1).filter((n) => s.point(n)?.top === top && s.on(n).length);
    const bad = all.filter((n) => wrong(start(s.point(n), s.on(n)[0])));
    return bad.length ? [{ where: top ? "along the top" : "along the bottom", all, bad }] : [];
  });
  if (!rows.length) return null;
  const where = rows.length === 2 ? "along the top and the bottom" : rows[0].where;
  const bad = rows.flatMap((r) => r.bad), which = rows.every((r) => r.bad.length === r.all.length) ? "every stack" : "some stacks";
  const starts = bad.map((n) => start(s.point(n), s.on(n)[0])), far = inPieces(Math.abs(median(starts)), s.d);
  if (median(starts) < 0) return `${where}, the first piece of ${which} is ${far} over the edge`;
  // Stacks of different heights that line up at their inner ends were built from the middle outward.
  const outward = rows.every(({ all }) => {
    const ends = (pick: (stack: Piece[]) => Piece) => { const ys = all.map((n) => pick(s.on(n)).y); return Math.max(...ys) - Math.min(...ys); };
    return ends((k) => k[k.length - 1]) < 0.15 * s.d && ends((k) => k[0]) > 0.5 * s.d;
  });
  if (outward) return `${where}, the stacks start in the middle of the board and run out toward the edge`;
  return `${where}, ${which} ${which === "every stack" ? "starts" : "start"} ${far} in from the edge`;
}

/** The points a line is about: "point 13's pieces", or "the pieces of points 13, 17 and 19". */
export function namedPoints(ns: number[]): string {
  if (ns.length === 1) return `point ${ns[0]}'s pieces`;
  return ns.length > 4 ? `the pieces of ${ns.length} points, ${ns.slice(0, 3).join(", ")} among them` : `the pieces of points ${ns.slice(0, -1).join(", ")} and ${ns[ns.length - 1]}`;
}

/**
 * How the stacks stand beside the middle of their points: how many, how far, which way.
 * (Tree 1798197867 drew every stack 15 px to the right and was about to hear of point 1.)
 */
export function aside(s: Set): string | null {
  const all = Array.from({ length: 24 }, (_, i) => i + 1).filter((n) => s.on(n).length);
  const by = (n: number) => s.on(n)[0].x - middle(s.point(n).drawn);
  const bad = all.filter((n) => Math.abs(by(n)) > Number(LIMITS["P703.side"].n));
  if (!bad.length) return null;
  const oneWay = bad.every((n) => by(n) > 0) || bad.every((n) => by(n) < 0), far = Math.round(Math.abs(median(bad.map(by))));
  const which = bad.length === all.length ? "every stack is" : bad.length === 1 ? `point ${bad[0]}'s stack is` : `${namedPoints(bad)} are`;
  return oneWay ? `${which} about ${far} px to the ${by(bad[0]) > 0 ? "right" : "left"} of the middle` : `${which} up to ${Math.round(Math.max(...bad.map((n) => Math.abs(by(n)))))} px off the middle, some to the left and some to the right`;
}

/** Stacks that start over the board's edge, and those that start short of it. */
export const overTheEdge = (s: Set): string | null => atTheEdge(s, (from) => from < -Number(LIMITS["P703.past"].n));
export const shortOfTheEdge = (s: Set): string | null => atTheEdge(s, (from) => from > Number(LIMITS["P703.rim"].n) + RANGE_PX);

/** What is wrong with where a point's checkers stand, as one of the lines' own names and what was seen. */
export function misplaced(s: Set, n: number): { aspect: string; seen: string } | null {
  const p = s.point(n), stack = s.on(n), inner = s.b.field, centre = inner.y + s.half;
  const outer = s.b.board.drawn;
  const over = (from: number) => from < -Number(LIMITS["P703.past"].n), short = (from: number) => from > Number(LIMITS["P703.rim"].n) + RANGE_PX;
  const others = (wrong: (c: Piece, q: ReturnType<Set["point"]>) => boolean) => namedPoints(Array.from({ length: 24 }, (_, i) => i + 1).filter((m) => s.on(m).some((c) => wrong(c, s.point(m)))));
  for (const c of stack) {
    if (c.at.x < outer.x - 0.25 * c.d || c.at.x + c.d > outer.x + outer.w + 0.25 * c.d || c.at.y < outer.y - 0.25 * c.d || c.at.y + c.at.h > outer.y + outer.h + 0.25 * c.d)
      return { aspect: "[aspect: offboard]", seen: atTheEdge(s, over) ?? `a piece of point ${n} is past it` };
    const off = Math.abs(c.x - middle(p.drawn));
    if (off > 0.6 * s.unit) return { aspect: "[aspect: place]", seen: `${others((a, q) => Math.abs(a.x - middle(q.drawn)) > 0.6 * s.unit)} stand nearer another point` };
    if (p.top && c.y > centre) return { aspect: "[aspect: down]", seen: `${others((a, q) => q.top && a.y > centre)} reach below the middle` };
    if (!p.top && c.y < centre) return { aspect: "[aspect: up]", seen: `${others((a, q) => !q.top && a.y < centre)} reach above the middle` };
    // The first piece, at the edge, says where the stack stands. One that leans after it is P706's cascade, not a side.
    if (c === stack[0] && off > Number(LIMITS["P703.side"].n)) return { aspect: "[aspect: side]", seen: aside(s)! };
  }
  if (!stack.length) return null;
  const from = start(p, stack[0]);
  if (over(from)) return { aspect: "[aspect: past]", seen: atTheEdge(s, over)! };
  if (short(from)) return { aspect: "[aspect: rim]", seen: atTheEdge(s, short)! };
  return null;
}

/** The steps between a stack's pieces, in pieces. */
export const steps = (stack: Piece[], d: number): number[] => stack.slice(1).map((c, i) => Math.abs(c.y - stack[i].y) / d);
export const mean = (ns: number[]): number => ns.reduce((a, b) => a + b, 0) / Math.max(1, ns.length);

/** What is wrong with how a stack of two to five stands, or a taller one but for its steps, or null. */
export function crooked(s: Set, n: number): { aspect: string; text: string } | null {
  const stack = s.on(n), by = steps(stack, s.d), top = s.point(n).top, step = mean(by);
  if (stack.length < 2) return null;
  const lean = Math.max(...stack.map((c) => c.x)) - Math.min(...stack.map((c) => c.x));
  if (lean > Number(LIMITS["P706.cascade"].n)) return { aspect: "[aspect: cascade]", text: `point ${n}'s checkers drift ${Math.round(lean)} px to the side` };
  if (stack.length > 5) return null;
  const say = `point ${n}'s ${stack.length} checkers stand`;
  if ((Math.max(...by) - Math.min(...by)) * s.d > Number(LIMITS["P706.uneven"].n)) return { aspect: "[aspect: uneven]", text: `${say} ${by.map((b) => Math.round(b * s.d)).join(", ")} px apart` };
  const told = `${say} ${Math.round(step * s.d)} px apart and are ${Math.round(s.d)} px wide`;
  if (step * s.d < Number((LIMITS["P706.crowded"].n as number[])[0]) * s.d - RANGE_PX) return { aspect: top ? "[aspect: crowdedtop]" : "[aspect: crowdedbottom]", text: told };
  if (step * s.d > Number((LIMITS["P706.spread"].n as number[])[1]) * s.d + RANGE_PX) return { aspect: top ? "[aspect: spreadtop]" : "[aspect: spreadbottom]", text: told };
  return null;
}
