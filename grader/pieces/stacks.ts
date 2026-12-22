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

/** What is wrong with where a point's checkers stand, as one of the lines' own names and what was seen. */
export function misplaced(s: Set, n: number): { aspect: string; seen: string } | null {
  const p = s.point(n), stack = s.on(n), inner = s.b.field, centre = inner.y + s.half;
  const outer = s.b.board.drawn;
  for (const c of stack) {
    if (c.at.x < outer.x - 0.25 * c.d || c.at.x + c.d > outer.x + outer.w + 0.25 * c.d || c.at.y < outer.y - 0.25 * c.d || c.at.y + c.at.h > outer.y + outer.h + 0.25 * c.d)
      return { aspect: "[aspect: offboard]", seen: `a piece of point ${n} is past it` };
    const off = Math.abs(c.x - middle(p.drawn));
    if (off > 0.6 * s.unit) return { aspect: "[aspect: place]", seen: `a piece of point ${n} is nearer another point` };
    if (p.top && c.y > centre) return { aspect: "[aspect: down]", seen: `a piece of point ${n} is below the middle` };
    if (!p.top && c.y < centre) return { aspect: "[aspect: up]", seen: `a piece of point ${n} is above the middle` };
    // The first piece, at the edge, says where the stack stands. One that leans after it is P706's cascade, not a side.
    if (c === stack[0] && off > Number(LIMITS["P703.side"].n)) return { aspect: "[aspect: side]", seen: `point ${n}'s are ${Math.round(off)} px off its middle` };
  }
  if (!stack.length) return null;
  const gap = p.top ? stack[0].at.y - p.drawn.y : p.drawn.y + p.drawn.h - (stack[0].at.y + stack[0].at.h);
  if (gap < -Number(LIMITS["P703.past"].n)) return { aspect: "[aspect: past]", seen: `point ${n}'s first piece is ${Math.round(-gap)} px past its end` };
  if (gap > Number(LIMITS["P703.rim"].n) * s.d + RANGE_PX) return { aspect: "[aspect: rim]", seen: `point ${n}'s start ${Math.round(gap)} px in from it` };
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
