// How the board is laid out once the bar and the off tray are on it: what every later piece is placed against.

import { LIMITS } from "./limits.ts";
import { fail, type Look, type Rect } from "./look.ts";
import type { PointSeen } from "./points.ts";
import { nothing, seen } from "./rules.ts";
import type { Shot } from "./sight.ts";

export const right = (r: Rect): number => r.x + r.w;

/** The two parts on the board, and the board inside its frame or with it, whichever makes the halves even. */
export interface Laid { board: Look; bar: Rect; tray: Rect; field: Rect; left: number; right: number; point: number }

/** How the board is laid out. A part that doesn't show is P202's or P203's to tell; the rest wait on it. */
export function laid(shot: Shot): Laid {
  const board = seen(shot, "board"), bar = seen(shot, "bar"), tray = seen(shot, "off-tray");
  if (!board) fail(`[aspect: none] [needs: P103] ${nothing("board")}`);
  if (!bar) fail(`[aspect: none] [needs: P202] ${nothing("bar")}`);
  if (!tray) fail(`[aspect: none] [needs: P203] ${nothing("off-tray")}`);
  // The felt (the board inside its frame). The bar splits the felt, not the board-plus-frame, so a symmetric frame
  // never hides an uneven split. Read from the frame's own measured sides: an outline found inside the board can be
  // the edge of what is drawn on it (12-21: points drawn as stripes, 7.5 px in from the frame, read as the felt's
  // edge and told the halves were 421 and 429 px when both are 428.5). Without a frame, the innermost outline.
  const s = board.frame !== null ? board.frameSides : null, d = board.drawn;
  const inset = s && { x: d.x + s.left, y: d.y + s.top, w: d.w - s.left - s.right, h: d.h - s.top - s.bottom };
  const field = inset && inset.w > 0.5 * d.w && inset.h > 0.5 * d.h ? inset
    : [...board.outlines].reverse().find((o) => o.w * o.h >= 0.4 * d.w * d.h) ?? d;
  const l = bar.drawn.x - field.x, r = tray.drawn.x - right(bar.drawn);
  const b: Laid = { board, bar: bar.drawn, tray: tray.drawn, field, left: l, right: r, point: ((l + r) / 2) * Number(LIMITS["P207.point"].n) };
  // An off tray may be no more than a clear edge on the side that faces the points. What lies past that edge is
  // the tray, if it is no more than a tray's worth of board.
  const past = right(field) - tray.drawn.x;
  if (tray.drawn.w < 0.3 * b.point && past <= 2.5 * b.point) b.tray = { ...b.tray, w: past };
  return b;
}

export const middle = (r: Rect): number => r.x + r.w / 2;
const list = (ns: number[]): string => ns.length > 4 ? `${ns.slice(0, 4).join(", ")} and ${ns.length - 4} more` : ns.join(ns.length === 2 ? " and " : ", ");
export const points = (ns: number[]): string => `${ns.length === 1 ? "point" : "points"} ${list(ns)}`;

export interface Point extends PointSeen { n: number; drawn: Rect; top: boolean }
/** The board with its points on it: where each belongs, and how wide a point is there. */
export interface Points { b: Laid; all: Point[]; by: Map<number, Point>; half: number; place: (n: number) => number; unit: number }

/** The 24 points of a page that has them. One that is missing or doesn't show is P301's or P302's to tell. */
export function pointsOf(shot: Shot): Points {
  const b = laid(shot), centre = b.field.y + b.field.h / 2;
  const all = (shot.points ?? []).map((p) => ({ ...p, n: Number(p.number) })).filter((p) => p.n >= 1 && p.n <= 24);
  if (all.length !== 24 || new Set(all.map((p) => p.n)).size !== 24) fail("[aspect: count] [needs: P301] the 24 points aren't all there");
  const empty = all.filter((p) => !p.drawn || p.stands < 0.05).map((p) => p.n);
  if (empty.length) fail(`[aspect: none] [needs: P302] hiding ${points(empty)} changed nothing`);
  const shown = all.map((p) => ({ ...p, drawn: p.drawn!, top: p.drawn!.y + p.drawn!.h / 2 < centre }));
  const l = b.bar.x - b.field.x, r = b.tray.x - right(b.bar), unit = ((l + r) / 2) * Number(LIMITS["P207.point"].n);
  // 13 to 24 along the top, 12 down to 1 along the bottom, six each side of the bar.
  const place = (n: number) => {
    const i = n > 12 ? n - 13 : 12 - n;
    return i < 6 ? b.field.x + (i + 0.5) * (l * Number(LIMITS["P207.point"].n)) : right(b.bar) + (i - 5.5) * (r * Number(LIMITS["P207.point"].n));
  };
  return { b, all: shown, by: new Map(shown.map((p) => [p.n, p])), half: b.field.h / 2, place, unit };
}
