// ─────────────────────────────────────────────────────────────────────────────
// BOARD GEOMETRY MEASUREMENT — the drawn box of every board element.
//
// The REQ-RENDER family counts elements (a board with 24 points and 30
// checkers passes); it cannot see WHERE anything is drawn. These helpers read
// the real rendered geometry through getBoundingClientRect(), so checks built
// on them judge the board a player actually looks at: points in board order,
// the bar between the halves, checkers over their own points, the off tray on
// screen. Pure measurement — every assertion lives in the spec.
// ─────────────────────────────────────────────────────────────────────────────

import { type Locator, type Page } from "@playwright/test";
import { BOARD_RESTLESS } from "../lib/harness.ts";
import { colourDeltaE, STANDS_OUT_FROM, findCheckerBlobs, measureDrawnBoard, type DrawnBoard, type DrawnPart, type DrawnChecker, type CheckerDeclaration, type CheckerBadge } from "./board-reader.ts";

export { colourDeltaE, STANDS_OUT_FROM, FAINT_FROM, measureDrawnBoard, findCheckerBlobs, compareCheckerInk } from "./board-reader.ts";
export type {
  BoardReaderInput,
  CheckerBadge,
  CheckerCompareArgs,
  CheckerCompareVerdict,
  CheckerDeclaration,
  CheckerInkInput,
  CheckerRegion,
  DrawnBoard,
  DrawnChecker,
  DrawnPart,
  DrawnPoint,
  PartClassification,
  ReaderPoint,
  ReaderRect,
  TagBoxMatch,
} from "./board-reader.ts";

export interface PointBox {
  num: number;
  x: number;
  y: number;
  width: number;
  height: number;
  centerX: number;
  centerY: number;
}

export interface CheckerBox {
  loc: string;
  centerX: number;
  centerY: number;
}

export interface OffTrayState {
  exists: boolean;
  visible: boolean;
  // Drawn so a player can see it: the tray or something inside it has a fill,
  // an outline, a shadow or a label. An empty see-through box is not a tray.
  painted: boolean;
  x: number;
  y: number;
  width: number;
  height: number;
}

/** The drawn box of every `[data-testid="point"]`, keyed by its `data-point` number. */
export async function readPointBoxes(page: Page): Promise<PointBox[]> {
  return page.locator('[data-testid="point"]').evaluateAll((elements) =>
    elements.map((element) => {
      const rect = element.getBoundingClientRect();
      return {
        num: Number((element as HTMLElement).dataset.point),
        x: rect.x,
        y: rect.y,
        width: rect.width,
        height: rect.height,
        centerX: rect.x + rect.width / 2,
        centerY: rect.y + rect.height / 2,
      };
    }),
  );
}

/**
 * The column of a point: the full edge-to-middle rectangle the point's triangle
 * stands in (the `[data-testid="point"]` box itself — the prompt puts the tag
 * on the column, and the pre-gate's point-column check holds it to that). Null
 * when no point carries that number.
 */
export async function readColumnBox(page: Page, num: number): Promise<PointBox | null> {
  const boxes = await readPointBoxes(page);
  return boxes.find((box) => box.num === num) ?? null;
}

/**
 * The drawn center of every checker that sits on a numbered point. Checkers
 * parked off-board ("bar", "off") or never placed (no `data-loc`) carry no
 * point relationship to judge, so they are skipped.
 */
export async function readCheckerBoxes(page: Page): Promise<CheckerBox[]> {
  return page.locator('[data-testid="checker"]').evaluateAll((elements) =>
    elements.flatMap((element) => {
      const loc = (element as HTMLElement).dataset.loc;
      if (loc === undefined || !/^\d+$/.test(loc)) return [];
      const rect = element.getBoundingClientRect();
      return [{ loc, centerX: rect.x + rect.width / 2, centerY: rect.y + rect.height / 2 }];
    }),
  );
}

export interface CheckerShape {
  loc: string;
  width: number;
  height: number;
  round: boolean;
}

/**
 * Each checker on a point as it is drawn: the box of the element, or of the
 * painted descendant that fills it (a disc inside a wrapper, a circle inside an
 * svg), and whether that shape is drawn round — a border radius of at least 45%
 * of its size on every corner, a circle or ellipse clip, or an SVG circle or
 * ellipse. Colours are never read: a black checker on a dark point looks the
 * same to a pixel test whatever its shape (the F30 colour trap).
 */
export async function readCheckerShapes(page: Page): Promise<CheckerShape[]> {
  return page.locator('[data-testid="checker"]').evaluateAll((elements) =>
    elements.flatMap((element) => {
      const loc = (element as HTMLElement).dataset.loc;
      if (loc === undefined || !/^\d+$/.test(loc)) return [];
      const isRound = (el: Element): boolean => {
        const tag = el.tagName.toLowerCase();
        if (tag === "circle" || tag === "ellipse") return true;
        const cs = getComputedStyle(el);
        if (/^(circle|ellipse)\(/.test(cs.clipPath)) return true;
        const box = el.getBoundingClientRect();
        const size = Math.min(box.width, box.height);
        if (size <= 0) return false;
        const radius = (value: string) => {
          const first = value.split(" ")[0];
          return first.endsWith("%") ? (parseFloat(first) / 100) * size : parseFloat(first);
        };
        return [cs.borderTopLeftRadius, cs.borderTopRightRadius, cs.borderBottomLeftRadius, cs.borderBottomRightRadius].every(
          (value) => radius(value) >= 0.45 * size,
        );
      };
      const own = element.getBoundingClientRect();
      const shape = isRound(element)
        ? element
        : ([...element.querySelectorAll("*")].find((inner) => {
            const box = inner.getBoundingClientRect();
            return box.width * box.height >= 0.6 * own.width * own.height && isRound(inner);
          }) ?? element);
      const box = shape.getBoundingClientRect();
      return [{ loc, width: box.width, height: box.height, round: isRound(shape) }];
    }),
  );
}

export interface CheckerVisibility {
  loc: string;
  centerX: number;
  centerY: number;
  width: number;
  /** Share of the piece's circle a player can see. */
  seen: number;
  /** Share of it inside the window. */
  onScreen: number;
}

/**
 * How much of each checker on a point shows, read from the PICTURE: a grid of
 * spots inside its circle, each compared between a screenshot of the page and
 * one with every checker hidden. Where the two differ, the piece shows; where
 * they match, something is painted over it or it is clipped away.
 *
 * It used to hit-test each spot (`elementFromPoint`) and count the piece seen
 * only when it was the topmost element. A transparent box laid over the pieces
 * paints nothing and still wins a hit test: run 1794469703's point boxes sat on
 * top of every piece, and whole, plainly visible pieces were told "some of the
 * pieces are cut off" (2026-11-12). Another piece drawn over a piece shows
 * there too, so a stack drawn overlapping still shows every piece.
 */
export async function readCheckerVisibility(page: Page): Promise<CheckerVisibility[]> {
  const shown = (await page.screenshot({ type: "png" })).toString("base64");
  const hideStyle = await page.addStyleTag({
    content: '[data-testid="checker"], [data-testid="checker"] * { visibility: hidden !important; }',
  });
  let hidden: string;
  try {
    hidden = (await page.screenshot({ type: "png" })).toString("base64");
  } finally {
    await hideStyle.evaluate((element) => (element as Element).remove());
  }
  return page.evaluate(
    async ({ shown, hidden, floor }) => {
      const decode = async (b64: string) => {
        const img = new Image();
        await new Promise<void>((resolve, reject) => {
          img.onload = () => resolve();
          img.onerror = () => reject(new Error("screenshot PNG failed to decode in-browser"));
          img.src = "data:image/png;base64," + b64;
        });
        const canvas = document.createElement("canvas");
        canvas.width = img.naturalWidth;
        canvas.height = img.naturalHeight;
        const ctx = canvas.getContext("2d");
        if (!ctx) throw new Error("canvas 2d context unavailable");
        ctx.drawImage(img, 0, 0);
        return { ctx, dpr: img.naturalWidth / window.innerWidth };
      };
      const a = await decode(shown);
      const b = await decode(hidden);
      const px = (pic: typeof a, x: number, y: number) =>
        pic.ctx.getImageData(Math.round(x * pic.dpr), Math.round(y * pic.dpr), 1, 1).data;
      const differs = (x: number, y: number) => {
        const p = px(a, x, y);
        const q = px(b, x, y);
        return Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]) > floor;
      };
      return [...document.querySelectorAll('[data-testid="checker"]')].flatMap((element) => {
        const loc = (element as HTMLElement).dataset.loc;
        if (loc === undefined || !/^\d+$/.test(loc)) return [];
        // The drawn disc: the element, or its largest descendant when the
        // element itself has no size (a zero-size anchor around a disc).
        let box = element.getBoundingClientRect();
        if (box.width * box.height < 16) {
          const inner = [...element.querySelectorAll("*")]
            .map((el) => el.getBoundingClientRect())
            .sort((p, q) => q.width * q.height - p.width * p.height)[0];
          if (inner) box = inner;
        }
        const cx = box.x + box.width / 2;
        const cy = box.y + box.height / 2;
        const r = (0.9 * Math.min(box.width, box.height)) / 2;
        let inside = 0;
        let seen = 0;
        let onScreen = 0;
        for (let i = 0; i < 9; i++) {
          for (let j = 0; j < 9; j++) {
            const dx = ((i + 0.5) / 9) * 2 - 1;
            const dy = ((j + 0.5) / 9) * 2 - 1;
            if (dx * dx + dy * dy > 1) continue;
            inside += 1;
            const x = cx + dx * r;
            const y = cy + dy * r;
            if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
            onScreen += 1;
            if (differs(x, y)) seen += 1;
          }
        }
        if (inside === 0) return [];
        return [
          {
            loc,
            centerX: cx,
            centerY: cy,
            width: Math.min(box.width, box.height),
            seen: seen / inside,
            onScreen: onScreen / inside,
          },
        ];
      });
    },
    { shown, hidden, floor: 12 },
  );
}

/** The middle checker width of a set of shapes (the one most checkers share). */
export function typicalWidth(shapes: CheckerShape[]): number {
  const widths = shapes.map((s) => s.width).sort((a, b) => a - b);
  return widths[Math.floor(widths.length / 2)];
}

/** The horizontal midline of the board, from the points themselves. */
/**
 * The points split into the two rows a player sees: the 12 drawn highest and
 * the 12 drawn lowest. `separated` says whether they really are two rows, one
 * above the other: the lowest top-row centre at least half a point's height
 * above the highest bottom-row centre. Run 1790407044 put the top row beside
 * the bottom row, every point the full height of the board; sorting by height
 * then split them by page order, and the order check passed.
 */
export function splitRows(points: PointBox[]): { top: PointBox[]; bottom: PointBox[]; gap: number; separated: boolean } {
  const byHeight = [...points].sort((a, b) => a.centerY - b.centerY);
  const top = byHeight.slice(0, 12);
  const bottom = byHeight.slice(12);
  const height = points.reduce((sum, p) => sum + p.height, 0) / points.length;
  const gap = Math.min(...bottom.map((p) => p.centerY)) - Math.max(...top.map((p) => p.centerY));
  return { top, bottom, gap, separated: bottom.length === 12 && gap >= 0.5 * height };
}

export function boardMidY(points: PointBox[]): number {
  return points.reduce((sum, p) => sum + p.centerY, 0) / points.length;
}

/**
 * Whether two drawn boxes overlap by more than a sliver: at least 4 px each way.
 * A pixel or two where shapes meet is not one drawn over the other to a player
 * (run 1790345941: a bar touching two points by 1–2 px was told "The bar cuts
 * across some of the points").
 */
/**
 * The points something else is drawn over — the bar or the off tray, when drawn — by number. A check that
 * reads a point's own drawing (its triangle's shape, tip or colour) skips these: what it would read there is
 * the bar or the tray, and the cover is told by its own check (the bar's and the tray's overlap findings, at
 * the same moment). One rule for every such check: the tip check once lacked it and told a tray drawn over a
 * point as "the triangles touch" (run 1794996436 round 1).
 */
/** A box on the page: left edge, top edge, width, height. */
export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

// The box of a button's label text versus the button's own box, gathered in the
// browser and adjudicated here on the node side. A button's name is "cut off"
// ONLY when the words themselves run past the button as drawn — never when
// padding makes the element's scroll box taller than its client box.
export interface BoxRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export interface ButtonLabelFit {
  button: BoxRect;
  label: BoxRect | null;
  scrollClip: boolean;
}

// Gathers, per button testid, the button's border box, its label's own text box
// (a Range over the button's text nodes, so inline children are included — null
// when there is no text to measure), and the old scroll-box clip flag. Only
// visible <button> elements are measured (a <select> reports its option list,
// not its face). The callback is self-contained (only DOM globals) so
// page.evaluate can serialize it.
export async function readButtonLabelFit(
  page: Page,
  ids: string[],
): Promise<Record<string, ButtonLabelFit | null>> {
  return page.evaluate(
    ({ ids }) => {
      const box = (r: DOMRect) => ({ left: r.left, top: r.top, right: r.right, bottom: r.bottom });
      const labelBox = (el: HTMLElement) => {
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        const first = walker.nextNode();
        if (!first) return null;
        let last: Node = first;
        for (let n = walker.nextNode(); n !== null; n = walker.nextNode()) last = n;
        const range = document.createRange();
        range.setStart(first, 0);
        range.setEnd(last, last.textContent ? last.textContent.length : 0);
        const rects = range.getClientRects();
        if (!rects.length) return null;
        let left = Infinity;
        let top = Infinity;
        let right = -Infinity;
        let bottom = -Infinity;
        for (let i = 0; i < rects.length; i++) {
          const r = rects[i];
          if (r.left < left) left = r.left;
          if (r.top < top) top = r.top;
          if (r.right > right) right = r.right;
          if (r.bottom > bottom) bottom = r.bottom;
        }
        return { left, top, right, bottom };
      };
      const out: Record<string, ButtonLabelFit | null> = {};
      for (const id of ids) {
        const el = document.querySelector<HTMLElement>(`[data-testid="${id}"]`);
        if (!el || el.tagName !== "BUTTON" || !el.checkVisibility()) {
          out[id] = null;
          continue;
        }
        out[id] = {
          button: box(el.getBoundingClientRect()),
          label: labelBox(el),
          scrollClip: el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1,
        };
      }
      return out;
    },
    { ids },
  );
}

// A button's name is cut off only when its label text box overflows the button's
// border box by MORE THAN 2 px on any side. 2 px (not 0) absorbs
// getClientRects/getBoundingClientRect rounding and a one-pixel line-box
// baseline hanging past the button — a real run showed the label's line box
// 1 px below the button while every letter stayed inside. When the label cannot
// be measured (label === null), fall back to the old scroll-box measure
// (scrollClip) rather than inventing a cut-off.
export function buttonLabelCutOff(fit: ButtonLabelFit): boolean {
  if (fit.label === null) return fit.scrollClip;
  const over = Math.max(
    fit.button.left - fit.label.left,
    fit.button.top - fit.label.top,
    fit.label.right - fit.button.right,
    fit.label.bottom - fit.button.bottom,
  );
  return over > 2;
}

/**
 * Whether the off tray belongs to the drawn board — ONE rule for every check that judges or measures
 * the board: F32 tells a tray standing off the board, F37 and F87 measure the board's shape with it.
 * On the board: its centre inside the board element's box, or drawn flush against the end points
 * (1 and 24), level with the points' top and bottom. Three rules once disagreed: the history build
 * sel-4b00580cfef448c5 (corpus sweep 2026-11-19) drew its tray flush beside its board element — F32
 * passed it, F87 counted it (1.40) and F37 left it out and told the player "the board is 1.30 times as
 * wide as it is tall", on a picture that measures 1.40.
 */
export function trayOnBoard(tray: Rect, frame: Rect | null, points: { num: number; x: number; y: number; width: number; height: number }[]): boolean {
  const midX = tray.x + tray.width / 2;
  const midY = tray.y + tray.height / 2;
  if (frame && midX >= frame.x && midX <= frame.x + frame.width && midY >= frame.y && midY <= frame.y + frame.height) {
    return true;
  }
  const ends = points.filter((p) => p.num === 1 || p.num === 24);
  if (ends.length !== 2) return false;
  const endWidth = ends[0].width;
  const gapToEnd = Math.min(...ends.map((p) => Math.max(tray.x - (p.x + p.width), p.x - (tray.x + tray.width), 0)));
  const top = Math.min(...points.map((p) => p.y));
  const bottom = Math.max(...points.map((p) => p.y + p.height));
  return (
    gapToEnd <= endWidth / 4 &&
    Math.abs(tray.y - top) <= endWidth / 2 &&
    Math.abs(tray.y + tray.height - bottom) <= endWidth / 2
  );
}

/** What the drawn board is made of, read once from the page. */
export interface BoardParts {
  points: { num: number; x: number; y: number; width: number; height: number }[];
  bars: Rect[];
  trays: Rect[];
  frame: Rect | null;
}

export async function readBoardParts(page: Page): Promise<BoardParts> {
  return page.evaluate(() => {
    const shown = (sel: string) =>
      [...document.querySelectorAll<HTMLElement>(sel)]
        .filter((el) => el.checkVisibility())
        .map((el) => ({ el, r: el.getBoundingClientRect() }))
        .filter(({ r }) => r.width > 0 && r.height > 0);
    const rect = (r: DOMRect) => ({ x: r.left, y: r.top, width: r.width, height: r.height });
    const frame = document.querySelector<HTMLElement>('[data-testid="board"]')?.getBoundingClientRect();
    return {
      points: shown('[data-testid="point"]').map(({ el, r }) => ({ num: Number(el.dataset.point), ...rect(r) })),
      bars: shown('[data-testid="bar"]').map(({ r }) => rect(r)),
      trays: shown('[data-testid="off-tray"]').map(({ r }) => rect(r)),
      frame: frame ? rect(frame) : null,
    };
  });
}

/**
 * The drawn board's box: its points and bar, and the off tray when trayOnBoard holds it on the board.
 * A board whose 24 points are not all drawn has no drawn extent to measure, so its own element's box —
 * the area a player sees as the board — is part of it. Run 1795196230 (a1) drew a board-coloured
 * rectangle from x=10 with no triangle and no bar: the box shrank to the off tray at x=950, and the
 * player-facing stages were told "the board starts at x=950", "0.09 times as wide as it is tall" and
 * "5% of the width" of a board in its place. The missing triangles are the drawing's own finding.
 */
export function drawnBoardBox(parts: BoardParts): { x: number; y: number; w: number; h: number } | null {
  const rects: Rect[] = [
    ...parts.points,
    ...parts.bars,
    ...parts.trays.filter((t) => trayOnBoard(t, parts.frame, parts.points)),
  ];
  if (parts.frame && parts.frame.width > 0 && parts.frame.height > 0 && new Set(parts.points.map((p) => p.num)).size < 24) {
    rects.push(parts.frame);
  }
  if (!rects.length) return null;
  const x0 = Math.min(...rects.map((r) => r.x));
  const x1 = Math.max(...rects.map((r) => r.x + r.width));
  const y0 = Math.min(...rects.map((r) => r.y));
  const y1 = Math.max(...rects.map((r) => r.y + r.height));
  return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
}

export async function coveredPoints(page: Page, points: PointBox[]): Promise<Set<number>> {
  const drawn = await readDrawnBoard(page);
  const covers = (part: DrawnPart, p: PointBox): boolean =>
    part.classification === "drawn" &&
    Math.min(part.x + part.width, p.x + p.width) - Math.max(part.x, p.x) > 3;
  return new Set(points.filter((p) => covers(drawn.bar, p) || covers(drawn.tray, p)).map((p) => p.num));
}

export function overlaps(
  a: { x: number; y: number; width: number; height: number },
  b: { x: number; y: number; width: number; height: number },
): boolean {
  const w = Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x);
  const h = Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y);
  return w > 3 && h > 3;
}

/**
 * The drawn width of a point — the unit horizontal tolerances are stated in:
 * the middle of the widths of the points that have any. A point collapsed to
 * nothing is the triangle check's complaint, and averaging it in shrank "a
 * point" — run 1790448423's right half was twelve points of width 0, and its
 * pieces, 80% of the drawn points, were told "too big for their points".
 */
export function pointWidth(points: PointBox[]): number {
  const widths = points
    .map((p) => p.width)
    .filter((w) => w > 0)
    .sort((a, b) => a - b);
  return widths.length ? widths[Math.floor(widths.length / 2)] : 0;
}

/**
 * The widest strip of empty board the points leave beside the bar or the off
 * tray: on either side of the bar, the bar's edge to the nearest point; at the
 * tray, the end of points 1 and 24 to the tray. While such a strip is wider than
 * a quarter of a point the points are squeezed, and a size judged against "a
 * point" (the bar's and tray's width) measures the squeeze, not the bar or tray
 * (run 1794311852: 34 px points packed against the outer edge left 207 px of
 * board by the bar; a 80 px bar and a 100 px tray were told "far too wide",
 * both within bounds once the points fill their half).
 */
export function emptyStripBesideBarOrTray(
  points: PointBox[],
  bar: { x: number; width: number; present?: boolean } | null,
  tray: { exists: boolean; x: number } | null,
): number {
  let widest = 0;
  if (bar && bar.present !== false) {
    const mid = bar.x + bar.width / 2;
    const left = points.filter((p) => p.x + p.width / 2 < mid);
    const right = points.filter((p) => p.x + p.width / 2 >= mid);
    if (left.length) widest = Math.max(widest, bar.x - Math.max(...left.map((p) => p.x + p.width)));
    if (right.length) widest = Math.max(widest, Math.min(...right.map((p) => p.x)) - (bar.x + bar.width));
  }
  const ends = points.filter((p) => p.num === 1 || p.num === 24);
  if (tray?.exists && ends.length) {
    widest = Math.max(widest, tray.x - Math.max(...ends.map((p) => p.x + p.width)));
  }
  return widest;
}

/** The drawn box of `[data-testid="bar"]`, or null when the board has none. */
export async function readBarBox(
  page: Page,
): Promise<{ x: number; y: number; width: number; height: number; centerX: number; centerY: number } | null> {
  // The bar as a player sees it: every element tagged "bar", taken together.
  // Run 1793897465 drew its bar as two tagged halves that met in the middle;
  // reading only the first was told "The bar doesn't run the full height of the
  // board" about a bar that ran top to bottom on screen.
  const bar = page.locator('[data-testid="bar"]');
  if ((await bar.count()) === 0) return null;
  return page.evaluate(() => {
    const rects = [...document.querySelectorAll('[data-testid="bar"]')]
      .map((element) => element.getBoundingClientRect())
      .filter((rect) => rect.width > 0 && rect.height > 0);
    if (rects.length === 0) return null;
    const x0 = Math.min(...rects.map((r) => r.left));
    const y0 = Math.min(...rects.map((r) => r.top));
    const x1 = Math.max(...rects.map((r) => r.right));
    const y1 = Math.max(...rects.map((r) => r.bottom));
    return {
      x: x0,
      y: y0,
      width: x1 - x0,
      height: y1 - y0,
      centerX: (x0 + x1) / 2,
      centerY: (y0 + y1) / 2,
    };
  });
}

/**
 * Whether the off tray is on the board AND on screen. An element can exist in
 * the DOM yet be detached or styled away, so existence and visibility are
 * reported separately: `visible` requires a non-empty box and no
 * display:none / visibility:hidden.
 */
export async function readOffTray(page: Page): Promise<OffTrayState> {
  const tray = page.locator('[data-testid="off-tray"]');
  if ((await tray.count()) === 0) {
    return { exists: false, visible: false, painted: false, x: 0, y: 0, width: 0, height: 0 };
  }
  const boxes = await tray.evaluateAll((elements) =>
    elements.map((element) => {
      const rect = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      return {
        visible:
          rect.width > 0 &&
          rect.height > 0 &&
          style.display !== "none" &&
          style.visibility !== "hidden" &&
          Number(style.opacity) > 0.05,
        x: rect.x,
        y: rect.y,
        width: rect.width,
        height: rect.height,
      };
    }),
  );
  // THE TRAY A PLAYER SEES (run 1795547274 L1 a1, 2026-11-24). A build may draw
  // the tray as pieces stacked at one end — one per row, each tagged off-tray —
  // that a player sees as one strip; read as its first piece alone, it was told
  // "The off tray doesn't run the full height of the board" (320 of 640 px).
  // The first piece takes in every other shown piece standing in its column
  // (x-ranges overlapping by half the narrower) with no real gap between them
  // (at most a tenth of the taller). A tagged piece at the board's other end
  // (run 1790459992) is no part of it.
  const merged = { ...boxes[0] };
  const parts = [0];
  if (merged.visible) {
    let grew = true;
    while (grew) {
      grew = false;
      boxes.forEach((b, i) => {
        if (parts.includes(i) || !b.visible) return;
        const overlapX = Math.min(merged.x + merged.width, b.x + b.width) - Math.max(merged.x, b.x);
        const gapY = Math.max(b.y - (merged.y + merged.height), merged.y - (b.y + b.height));
        if (overlapX < 0.5 * Math.min(merged.width, b.width) || gapY > 0.1 * Math.max(merged.height, b.height)) return;
        const right = Math.max(merged.x + merged.width, b.x + b.width);
        const bottom = Math.max(merged.y + merged.height, b.y + b.height);
        merged.x = Math.min(merged.x, b.x);
        merged.y = Math.min(merged.y, b.y);
        merged.width = right - merged.x;
        merged.height = bottom - merged.y;
        parts.push(i);
        grew = true;
      });
    }
  }
  let painted = false;
  for (const i of parts) painted = painted || (await isPainted(tray.nth(i)));
  return { exists: true, ...merged, painted };
}

/**
 * Whether an element shows a player anything: it or something inside it has a
 * fill, an image or gradient, an outline or a shadow, is an SVG shape filled or
 * stroked or an image, or it carries text — and is not hidden or faded out.
 * One with none of these is an empty see-through box, however big: run
 * 1790661859's bar piece was 30 px, tagged, and drawn with nothing.
 */
export async function isPainted(target: Locator): Promise<boolean> {
  return target.evaluate((element) => {
    const alpha = (colour: string): number => {
      const parts = colour.match(/[\d.]+/g)?.map(Number) ?? [];
      return parts.length === 4 ? parts[3] : parts.length === 3 ? 1 : 0;
    };
    const paints = (el: Element): boolean => {
      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity) <= 0.05) return false;
      if (el instanceof SVGGeometryElement) {
        return (cs.fill !== "none" && alpha(cs.fill) > 0.05) || (cs.stroke !== "none" && alpha(cs.stroke) > 0.05);
      }
      if (el instanceof HTMLImageElement) return true;
      const outlined = ["Top", "Right", "Bottom", "Left"].some(
        (side) =>
          parseFloat(cs.getPropertyValue(`border-${side.toLowerCase()}-width`)) > 0 &&
          !["none", "hidden"].includes(cs.getPropertyValue(`border-${side.toLowerCase()}-style`)) &&
          alpha(cs.getPropertyValue(`border-${side.toLowerCase()}-color`)) > 0.05,
      );
      return alpha(cs.backgroundColor) > 0.05 || cs.backgroundImage !== "none" || cs.boxShadow !== "none" || outlined;
    };
    return (
      [element, ...element.querySelectorAll("*")].some(paints) ||
      ((element as HTMLElement).innerText ?? "").trim().length > 0
    );
  });
}

/**
 * Wait until the board stops moving, by measurement rather than by a fixed
 * sleep: the board animates checkers into place on load (a CSS transform
 * transition), and a rect read mid-flight measures where a checker WAS.
 *
 * Samples getBoundingClientRect() of EVERY placed checker and EVERY point —
 * the exact set the geometry checks measure — once per animation frame, and
 * returns only after the full snapshot has held IDENTICAL for a continuous
 * window of at least SETTLE_MS milliseconds. Frame-to-frame equality alone is
 * not enough: the transition is compositor-driven, so getBoundingClientRect()
 * can report the same stale in-flight rect across consecutive frames while a
 * checker is still visually moving — the minimum-duration window waits the
 * transition out to its final position. The element set is re-queried each
 * frame, so a re-render or replacement restarts the window instead of
 * settling on stale elements. It first waits for a checker with a NUMERIC
 * `data-loc` to exist: an unplaced checker parked off-board is trivially
 * motionless, and settling on it (or on bare points) would measure the board
 * before it was drawn. Throws when the board never settles.
 *
 * A PIECES-ABSENT pass (layer 1: `BENCH_LAYER=1`) is dealt no pieces at all,
 * so there is no placed checker to anchor on and the board's own structure is
 * what has to hold still: it waits for a point to exist and settles on the
 * points alone. Every other pass — full grading (no `BENCH_LAYER`), layer 2,
 * layer 3 — keeps the checker-anchored settle unchanged.
 */
export async function waitForBoardSettled(page: Page): Promise<void> {
  // Read on the NODE side: the callback below runs in the browser, which has no
  // `process`. report.mjs sets BENCH_LAYER only when a layer was selected, so
  // an absent value (full grading) means pieces are dealt.
  const piecesAbsent = process.env.BENCH_LAYER === "1";
  const settled = await page.evaluate(async (piecesAbsent) => {
    const TIMEOUT_MS = 5000;
    // Must exceed the checker's 340ms transform transition (golden
    // style.css:134 `transition: transform .34s cubic-bezier(.34,.9,.4,1)`,
    // measured to settle in ~334-362ms), with margin for frame drops: a
    // compositor-driven transform can report an identical stale rect across
    // consecutive frames while still in flight, so stability only counts
    // after an uninterrupted window at least this long.
    const SETTLE_MS = 700;
    const deadline = performance.now() + TIMEOUT_MS;
    const frame = () => new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
    const placedCheckers = (): HTMLElement[] =>
      Array.from(document.querySelectorAll<HTMLElement>('[data-testid="checker"]')).filter(
        (element) => {
          const loc = element.dataset.loc;
          return loc !== undefined && /^\d+$/.test(loc);
        },
      );
    // The board's own structure: every point in document order.
    const points = (): HTMLElement[] =>
      Array.from(document.querySelectorAll<HTMLElement>('[data-testid="point"]'));
    // One string of 2-decimal rects for the full measured set, or null while the
    // set it anchors on is empty (a board with nothing to settle on) — the
    // placed checkers, or on a pieces-absent pass the points themselves.
    const snapshot = (): string | null => {
      const anchor = piecesAbsent ? points() : placedCheckers();
      if (anchor.length === 0) return null;
      const elements = piecesAbsent ? anchor : [...anchor, ...points()];
      return elements
        .map((element) => {
          const rect = element.getBoundingClientRect();
          return [rect.x, rect.y, rect.width, rect.height].map((v) => v.toFixed(2)).join(",");
        })
        .join("|");
    };

    while ((piecesAbsent ? points().length : placedCheckers().length) === 0) {
      if (performance.now() > deadline) {
        throw new Error(
          piecesAbsent
            ? `board never settled: no [data-testid="point"] appeared within ${TIMEOUT_MS}ms`
            : `board never settled: no [data-testid="checker"] with a numeric data-loc appeared within ${TIMEOUT_MS}ms`,
        );
      }
      await frame();
    }

    let previous: string | null = null;
    let unchangedSince: number | null = null;
    while (performance.now() <= deadline) {
      await frame();
      const now = performance.now();
      const current = snapshot();
      if (current === null) {
        // The page re-rendered and dropped what the settle anchors on — the
        // placed checkers, or a pieces-absent board's points — so restart the
        // stability window against the fresh element set.
        previous = null;
        unchangedSince = null;
        continue;
      }
      if (current !== previous) {
        // The snapshot last changed on this frame — (re)start the window.
        previous = current;
        unchangedSince = now;
        continue;
      }
      if (unchangedSince !== null && now - unchangedSince >= SETTLE_MS) return true;
    }
    // Never identical to the hundredth of a pixel. A player only sees whole
    // pixels: one more second at that grain decides whether anything moves.
    const coarse = () =>
      (piecesAbsent ? points() : [...placedCheckers(), ...points()])
        .map((element) => {
          const rect = element.getBoundingClientRect();
          return [rect.x, rect.y, rect.width, rect.height].map((v) => Math.round(v)).join(",");
        })
        .join("|");
    const first = coarse();
    const until = performance.now() + 1000;
    while (performance.now() < until) {
      await frame();
      if (coarse() !== first) return false;
    }
    return true;
  }, piecesAbsent);
  if (!settled) {
    throw new Error(
      piecesAbsent
        ? `${BOARD_RESTLESS}: board never settled: the board kept moving on screen for more than 5 s`
        : `${BOARD_RESTLESS}: board never settled: the pieces and points kept moving on screen for more than 5 s`,
    );
  }
}

/**
 * What the dice look like RIGHT NOW, read as a PICTURE: the drawn box of every
 * visible `[data-testid="die"]` (each rounded `x,y,width,height`, joined with
 * `|`) and the PNG of the patch those dice occupy — padded by 4 px and clamped
 * to the viewport. The grader judges the picture a player sees, so "is it still
 * moving?" is answered by comparing photographs, never by asking the DOM which
 * animations it thinks are running: a build may fade or shake a die with no
 * running animation listed at all, and one with a declared-but-finished
 * animation is perfectly still.
 *
 * `animations: "allow"` is stated rather than left to the default so the
 * capture photographs live motion — disabling animations here would make every
 * die look settled. `boxes` is empty and `pixels` null when no die is visible:
 * there is nothing on screen to settle on or to photograph.
 */
export async function diceAppearance(page: Page): Promise<{ boxes: string; pixels: Buffer | null }> {
  const { boxes, clip } = await page.evaluate((): {
    boxes: string;
    clip: { x: number; y: number; width: number; height: number } | null;
  } => {
    const dice = Array.from(document.querySelectorAll<HTMLElement>('[data-testid="die"]'))
      .filter((element) => element.checkVisibility())
      .map((element) => element.getBoundingClientRect())
      .filter((rect) => rect.width > 2 && rect.height > 2);
    if (dice.length === 0) return { boxes: "", clip: null };
    const pad = 4;
    const x = Math.max(0, Math.min(...dice.map((rect) => rect.x)) - pad);
    const y = Math.max(0, Math.min(...dice.map((rect) => rect.y)) - pad);
    const right = Math.min(innerWidth, Math.max(...dice.map((rect) => rect.right)) + pad);
    const bottom = Math.min(innerHeight, Math.max(...dice.map((rect) => rect.bottom)) + pad);
    const boxes = dice
      .map((rect) => `${Math.round(rect.x)},${Math.round(rect.y)},${Math.round(rect.width)},${Math.round(rect.height)}`)
      .join("|");
    return {
      boxes,
      clip: { x, y, width: Math.max(1, right - x), height: Math.max(1, bottom - y) },
    };
  });
  const pixels = clip ? await page.screenshot({ clip, animations: "allow" }).catch(() => null) : null;
  return { boxes, pixels };
}

/**
 * Wait until the dice STOP MOVING, judged on the picture alone. A build may
 * draw a roll with a fade-in (a `die rolling` class that starts the dice
 * see-through for ~0.6 s, or the golden's `.die.rolling` shake), and a
 * computed-style read mid-flight samples a die at an opacity it will never
 * hold. F61 and F97 judge a die's colour and its "played" state (computed
 * opacity below 0.9), so a die caught mid-fade-in reads as already played and
 * raises the "looked too late" setup alarm about dice that were never played.
 *
 * `diceAppearance` is sampled ten times a second — 100 ms apart, by default —
 * and the dice count as settled only when two consecutive samples have BOTH the
 * same drawn boxes AND byte-identical pixels. Both halves matter: a re-render
 * that moves the dice restarts the window even when the old patch happens to
 * match, and a die fading or shaking inside an unchanged box is caught by the
 * pixels. Nothing asks the DOM about animations, transitions or their names, so
 * a build that animates without saying so is still held to the wait, and a
 * build that declares an animation it never runs is not.
 *
 * Gives up after `timeoutMs` (default 3000 — comfortably past a 0.6 s roll
 * animation) and returns false, as it does when the dice leave the screen
 * between samples or anything at all is thrown. It NEVER throws: dice that
 * never settle are F93's finding, not this helper's, and the caller withholds
 * on the false.
 */
export async function waitForDiceSettled(
  page: Page,
  opts?: { timeoutMs?: number; intervalMs?: number },
): Promise<boolean> {
  const timeoutMs = opts?.timeoutMs ?? 3000;
  const intervalMs = opts?.intervalMs ?? 100;
  try {
    let previous = await diceAppearance(page);
    if (previous.pixels === null) return false;
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      await page.waitForTimeout(intervalMs);
      const current = await diceAppearance(page);
      // The dice went away between samples: there is nothing left to settle on.
      if (current.pixels === null) return false;
      if (current.boxes === previous.boxes && current.pixels.equals(previous.pixels)) return true;
      previous = current;
    }
    return false;
  } catch {
    return false;
  }
}

export interface TriangleSample {
  num: number;
  row: "top" | "bottom";
  // Share of the point's width painted at 5%, 10%, ... 95% of the way in from
  // its rim.
  profile: number[];
  // Where the triangle's wide (rim-side) end first shows paint, as a fraction
  // of the point's height measured in from the rim (5%-quantized: 0.05, 0.10,
  // … 0.95; null when nothing is painted).
  first: number | null;
  // How far in from the rim the paint reaches (0 when nothing is painted).
  reach: number;
  // What the paint is: nothing; a block or band (about as wide at both ends of
  // the painted stretch — no triangle to a player); a triangle wider at the rim
  // (pointing inward) or wider further in (pointing outward); or a stripe — a
  // solid bar of colour standing in for a point, where the point column is
  // filled edge-to-edge so no triangle and no felt beside it can be read.
  shape: "none" | "block" | "inward" | "outward" | "stripe";
  // The triangle's own colour: down its middle at its widest painted depth
  // (null when nothing is painted). Compared only with other points' colours.
  colour: number[] | null;
  // The triangle TIP's viewport-px Y: the innermost row (closest to the board
  // middle) along the point's vertical centreline where triangle paint is
  // still present, read from a 3-px strip around the apex pixel and a
  // local-noise-anchored threshold, accurate to ~1–2 px (null when nothing is
  // painted). `reach` is 5%-quantized at a 0.1 coverage threshold — far too
  // coarse to measure the tip-to-tip gap across the middle (F70), which lives
  // in a band a few percent wide.
  tipY: number | null;
  // How far the point's body gets from the felt beside it at its strongest (the
  // colour a quarter of its width reaches at some depth, RGB distance), that
  // colour, and the felt beside it there: the faint verdict (colourDeltaE) is
  // asked of these, on the node side.
  peak: number;
  peakColour: number[];
  felt: number[];
}

/**
 * Measure what is actually DRAWN inside each point's triangle, whatever its
 * colours: hide the checkers and hints, screenshot the page, decode the PNG
 * in-browser through a canvas, and learn the board's own felt — the commonest
 * colour on the line between the two rows, where no triangle reaches. A pixel
 * is triangle paint when it is at least half way from that felt to the point's
 * own strongest colour (capped at 45, never under the felt's noise). A triangle
 * pointing inward covers most of its point's width near the rim and little of
 * it near the inner end; pointing outward inverts both.
 *
 * The row is where the point is drawn, not what it is numbered: the order
 * check (F28) judges numbering, this one judges shape.
 *
 * The first version called a pixel triangle when it was brown (r > g) and
 * felt when green (g > r) — the reference's own paint — so the reference
 * repainted with tan felt and cream and red triangles, a standard board, read
 * as 24 points "pointing outward" (FIX-3 mutation M37). Measured on the
 * reference in both colourings (24/24 inward) and with its triangles flipped
 * (0/24).
 */
export async function sampleTriangleOrientation(
  page: Page,
  points: PointBox[],
): Promise<TriangleSample[]> {
  // The hide must not outlive the measurement: an injected style tag left
  // behind keeps every checker on the page invisible for the rest of the run.
  // Capture the handle and remove it in a finally — the pattern
  // readCheckerVisibility uses for its own injected style.
  const hideStyle = await page.addStyleTag({
    content: '[data-testid="checker"], [data-testid="hint"] { visibility: hidden !important; }',
  });
  try {
    const buf = await page.screenshot({ type: "png" });
    const dataUrl = "data:image/png;base64," + buf.toString("base64");

    return await page.evaluate(
      async ({ dataUrl, points, floor, stripeMargin }) => {
        const img = new Image();
        await new Promise<void>((resolve, reject) => {
          img.onload = () => resolve();
          img.onerror = () => reject(new Error("screenshot PNG failed to decode in-browser"));
          img.src = dataUrl;
        });

        const canvas = document.createElement("canvas");
        canvas.width = img.naturalWidth;
        canvas.height = img.naturalHeight;
        const ctx = canvas.getContext("2d");
        if (!ctx) throw new Error("canvas 2d context unavailable");
        ctx.drawImage(img, 0, 0);

        // Sampled coordinates are CSS/viewport px; the screenshot is device px.
        // The pixels are read once: every sample below indexes into them.
        const dpr = img.naturalWidth / window.innerWidth;
        const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
        const at = (x: number, y: number): number[] => {
          const px = Math.min(canvas.width - 1, Math.max(0, Math.round(x * dpr)));
          const py = Math.min(canvas.height - 1, Math.max(0, Math.round(y * dpr)));
          const o = (py * canvas.width + px) * 4;
          return [pixels[o], pixels[o + 1], pixels[o + 2]];
        };
        const dist = (a: number[], b: number[]) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);

        // The felt: the commonest colour (in 12-level bins) down the left and right
        // edges of every point's box, from a fifth to four fifths of the way in.
        // A triangle narrows away from those edges whichever way it points, so
        // they show the felt. The line between the rows does not: a board whose
        // triangles point outward puts their bases there, and the felt learned as
        // a triangle colour read half of them as blocks (FIX-19, M04b).
        const midY = points.reduce((sum, p) => sum + p.y + p.height / 2, 0) / points.length;
        const bin = (c: number[]) => c.map((v) => Math.round(v / 12)).join(",");
        const seen = new Map<string, { n: number; colour: number[] }>();
        for (const p of points) {
          for (const fy of [0.2, 0.35, 0.5, 0.65, 0.8]) {
            for (const fx of [0.03, 0.97]) {
              const colour = at(p.x + p.width * fx, p.y + p.height * fy);
              const entry = seen.get(bin(colour)) ?? { n: 0, colour };
              entry.n += 1;
              seen.set(bin(colour), entry);
            }
          }
        }
        const felt = [...seen.values()].sort((a, b) => b.n - a.n)[0].colour;
        // The felt beside a point at height y is what its own two edges show
        // there — a triangle narrows away from them — averaged over the edges
        // that are felt-like (within 45 of the board's commonest colour); the
        // commonest colour only when neither is. A board shaded top to bottom, or
        // darkened toward its rim and its ends, then cancels out: read against one
        // colour for the whole board, a plain shaded board (test set
        // X-blank-board) read as triangles, and its corner point, darker at one
        // edge than the other, as a block.
        const feltAt = (p: (typeof points)[number], y: number): number[] => {
          const edges = [at(p.x + 2, y), at(p.x + p.width - 3, y)].filter((c) => dist(c, felt) <= 45);
          if (edges.length === 0) return felt;
          return [0, 1, 2].map((k) => edges.reduce((sum, c) => sum + c[k], 0) / edges.length);
        };
        // Paint is read against the point's own contrast: a pixel counts when it
        // is at least half way from the felt to the point's strongest colour,
        // capped at 45 (a triangle 90 or more from the felt reads exactly as it
        // always has — the reference's weakest is 107) and never under the felt's
        // noise floor. A fixed 45 called a plainly visible tan triangle on a tan
        // board (28 away, ΔE 8.6 — standing out by the bar's own rule) "no
        // triangle", and the player was told so (run 1794918036 round 2).
        // The strongest colour is the body's: at each depth, the colour a quarter
        // of the point's width reaches — a point's number printed at its rim is a
        // few thin strokes and never sets it.
        const peakOf = (p: (typeof points)[number]) => {
          let best = 0;
          let colour = felt;
          let beside = felt;
          for (let i = 1; i < 20; i++) {
            const y = p.y + p.height * (i / 20);
            const f = feltAt(p, y);
            const row: { d: number; c: number[] }[] = [];
            for (let x = p.x + 1; x < p.x + p.width - 1; x += 1) {
              const c = at(x, y);
              row.push({ d: dist(c, f), c });
            }
            if (row.length === 0) continue;
            row.sort((a, b) => a.d - b.d);
            const q = row[Math.floor(0.75 * (row.length - 1))];
            if (q.d > best) {
              best = q.d;
              colour = q.c;
              beside = f;
            }
          }
          return { best, colour, beside };
        };
        const cutFor = (peak: number) => Math.min(45, Math.max(floor, peak / 2));

        // Share of a horizontal line across the point, `depth` of the way in
        // from its rim, that is painted.
        const coverage = (p: (typeof points)[number], top: boolean, depth: number, cut: number): number => {
          const y = top ? p.y + p.height * depth : p.y + p.height * (1 - depth);
          const f = feltAt(p, y);
          let hit = 0;
          let all = 0;
          for (let x = p.x + 1; x < p.x + p.width - 1; x += 1) {
            all += 1;
            if (dist(at(x, y), f) > cut) hit += 1;
          }
          return all ? hit / all : 0;
        };

        // The whole depth, every 5%: two fixed depths straddled a triangle drawn a
        // fifth of the way in and pointing outward, and passed it (run
        // 1790396722). Its shape is read over the stretch that is painted: which
        // end of it is wider.
        const depths = Array.from({ length: 19 }, (_, i) => 0.05 * (i + 1));
        const mean = (xs: number[]) => xs.reduce((sum, x) => sum + x, 0) / xs.length;
        // ---- BARE BOARD reading — what "the bare board" is, and why ----
        // The board's background is the colour shown in the strips BESIDE each
        // point where a triangle narrows away from the box's sides — the same
        // places sampleBoardColour reads (depths 0.55/0.65/0.75, fx 0.04/0.96).
        // A triangle leaves those strips as bare felt, so their median is the
        // felt. On a board whose point columns are filled edge-to-edge with
        // solid colour (run 1796345891 draws each point a full-bleed div),
        // those strips are themselves painted and no felt is visible anywhere;
        // the ONLY honest signal left is the points' own alternation — a board
        // whose adjacent points swap between two colours is a board of solid
        // stripes, while a blank board shows one colour everywhere. So a point
        // with no triangle is a STRIPE when its fill stands apart from this
        // background by more than the board's own shading (which runs <= ~21 RGB
        // end-to-end; `stripeMargin` = 45 is safely above it and is the same
        // "plainly visible" cap boardGeometryDrawn already uses for a block),
        // OR when the board's uniform points alternate.
        const boxColour = (p: (typeof points)[number]): number[] => {
          const top = p.y + p.height / 2 < midY;
          const cs = [0.3, 0.5, 0.7].map((d) =>
            at(p.x + p.width / 2, top ? p.y + p.height * d : p.y + p.height * (1 - d)),
          );
          return [0, 1, 2].map((k) => Math.round(cs.reduce((s, c) => s + c[k], 0) / cs.length));
        };
        const beside: number[][] = [];
        for (const p of points) {
          const top = p.y + p.height / 2 < midY;
          for (const depth of [0.55, 0.65, 0.75]) {
            const y = top ? p.y + p.height * depth : p.y + p.height * (1 - depth);
            beside.push(at(p.x + p.width * 0.04, y), at(p.x + p.width * 0.96, y));
          }
        }
        const medianOf = (samples: number[][], k: number) =>
          samples.map((c) => c[k]).sort((a, b) => a - b)[Math.floor(samples.length / 2)];
        const bareBoard = [0, 1, 2].map((k) => medianOf(beside, k));

        // One measurement pass, then a shape pass, so the alternation signal
        // can see every point before any shape is decided.
        const pre = points.map((p) => {
          const top = p.y + p.height / 2 < midY;
          const peak = peakOf(p);
          const cut = cutFor(peak.best);
          const profile = depths.map((d) => coverage(p, top, d, cut));
          const first = profile.findIndex((c) => c > 0.1);
          const last = profile.length - 1 - [...profile].reverse().findIndex((c) => c > 0.1);
          let triShape: "block" | "inward" | "outward" | null = null;
          if (first >= 0) {
            const span = profile.slice(first, last + 1);
            const third = Math.max(1, Math.round(span.length / 3));
            const rim = mean(span.slice(0, third));
            const inner = mean(span.slice(-third));
            const flat = Math.min(...span) >= 0.35 && Math.max(...span) - Math.min(...span) < 0.3;
            triShape = flat ? "block" : rim > inner + 0.15 ? "inward" : inner > rim + 0.15 ? "outward" : "block";
          }
          return { p, top, peak, cut, profile, first, last, box: boxColour(p), triShape };
        });

        // A real triangle on the board (inward or outward) — if any point is one,
        // the board is not a solid-stripe board.
        const hasTriangle = pre.some((q) => q.triShape === "inward" || q.triShape === "outward");
        // Alternation over ALL the points' fills, per row (top/bottom, sorted
        // left→right by x): a full-bleed striped board alternates A/B, a blank
        // board is one colour everywhere, and a proper board alternates too — but
        // its triangles are real, so the alternation signal is gated off below
        // and a blank point beside a triangle stays "none".
        let adjDiff = 0;
        let adjTotal = 0;
        for (const rowTop of [true, false]) {
          const row = pre.filter((q) => q.top === rowTop).sort((a, b) => a.p.x - b.p.x);
          for (let i = 0; i + 1 < row.length; i++) {
            adjTotal += 1;
            if (dist(row[i].box, row[i + 1].box) > stripeMargin) adjDiff += 1;
          }
        }
        const alternating = !hasTriangle && adjTotal > 0 && adjDiff / adjTotal >= 0.5;

        return pre.map(({ p, top, peak, cut, profile, first, last, box, triShape }) => {
          let shape: "none" | "block" | "inward" | "outward" | "stripe" = "none";
          let reach = 0;
          if (first >= 0) {
            reach = depths[last];
            shape = triShape!;
          } else if (dist(box, bareBoard) > stripeMargin || alternating) {
            shape = "stripe";
          }
          let colour: number[] | null = null;
          if (first >= 0) {
            const widest = profile.indexOf(Math.max(...profile));
            const y = top ? p.y + p.height * depths[widest] : p.y + p.height * (1 - depths[widest]);
            colour = at(p.x + p.width / 2, y);
          }
          // The TIP: the innermost row along the point's vertical centreline
          // where triangle paint is still present. A single-pixel walk at the
          // fixed dist>45 threshold misreads it by up to ~14 px: the apex
          // converges to a point, so where the sampled pixel crosses any fixed
          // threshold depends on the apex's sub-pixel position (a pixel that
          // merely borders the apex catches paint on half its width only) and
          // on the triangle's contrast against the felt — the golden's dark
          // left-column triangle, apex on a pixel border, read 14 px short and
          // inflated F70's gap to 0.31 of a point against the true 0.24. So:
          // take the max dist over a 3-device-px strip centred on the pixel
          // CONTAINING the apex (that pixel always carries the strongest
          // coverage), find the innermost strongly-painted row (past the point's own
          // cut, F30's threshold), then refine inward against a threshold anchored just
          // above the local felt noise: floor + 18% of (body − floor), both
          // measured beside the tip. Coverage rises linearly from zero at the
          // apex, so the 18% crossing lands within ~1–2 px of the true tip for
          // any colour or alignment. Bounded to the point's own box: paint
          // crossing the middle is read at the box edge, which makes the
          // across-the-middle gap come out ≤ 0 — the touching case F70 tells.
          let tipY: number | null = null;
          if (first >= 0) {
            const rowTop = Math.max(0, Math.round(p.y * dpr));
            const rowBot = Math.min(canvas.height - 1, Math.round((p.y + p.height) * dpr));
            const stripX = Math.max(0, Math.min(Math.floor((p.x + p.width / 2) * dpr) - 1, canvas.width - 3));
            if (rowBot > rowTop) {
              const strip = ctx.getImageData(stripX, rowTop, 3, rowBot - rowTop + 1);
              const feltOfRow = new Map<number, number[]>();
              const rowFelt = (row: number): number[] => {
                let f = feltOfRow.get(row);
                if (!f) {
                  f = feltAt(p, row / dpr);
                  feltOfRow.set(row, f);
                }
                return f;
              };
              const rowDist = (row: number): number => {
                let best = 0;
                for (let c = 0; c < 3; c++) {
                  const o = ((row - rowTop) * 3 + c) * 4;
                  const d = dist([strip.data[o], strip.data[o + 1], strip.data[o + 2]], rowFelt(row));
                  if (d > best) best = d;
                }
                return best;
              };
              const dir = top ? 1 : -1; // rim → inner edge, in device rows
              const step = Math.max(1, Math.round(dpr)); // ~1 CSS px per step
              let strong = -1;
              for (let row = rowTop; row <= rowBot; row++) {
                if (rowDist(row) > cut) strong = dir > 0 ? row : strong === -1 ? row : Math.min(strong, row);
              }
              if (strong >= 0) {
                const clamp = (r: number) => Math.max(rowTop, Math.min(rowBot, r));
                // The felt floor beside the tip (past it, toward the middle) and
                // the saturated body just inside it (rim side).
                const win: number[] = [];
                for (let o = 12 * step; o <= 20 * step; o += step) win.push(rowDist(clamp(strong + dir * o)));
                const floorD = [...win].sort((a, b) => a - b)[win.length >> 1];
                let sat = 0;
                for (let o = 0; o <= 20 * step; o += step) sat = Math.max(sat, rowDist(clamp(strong - dir * o)));
                const thresh = sat - floorD >= 10 ? floorD + 0.18 * (sat - floorD) : cut;
                let tipRow = strong;
                for (let o = -2 * step; o <= 10 * step; o++) {
                  const row = clamp(strong + dir * o);
                  if (rowDist(row) > thresh) tipRow = dir > 0 ? Math.max(tipRow, row) : Math.min(tipRow, row);
                }
                tipY = tipRow / dpr;
              }
            }
          }
          return {
            num: p.num,
            row: top ? ("top" as const) : ("bottom" as const),
            profile,
            first: first >= 0 ? depths[first] : null,
            reach,
            shape,
            colour,
            tipY,
            peak: peak.best,
            peakColour: peak.colour,
            felt: peak.beside,
          };
        });
      },
      { dataUrl, points, floor: FAINT_WEDGE_FLOOR, stripeMargin: STRIPE_MARGIN },
    );
  } finally {
    await hideStyle.evaluate((element) => (element as Element).remove());
  }
}

/**
 * Whether the board's GEOMETRY actually drew: at least one point renders a
 * visible triangle, or a solid stripe of colour standing in for one.
 * `waitForBoardSettled` only sees tagged elements holding still — a board whose
 * checkers place but whose points never paint sails past it and is judged by
 * every downstream geometry check. This is the pixel-side precondition: read
 * the point boxes, sample what is drawn inside them, and require one real
 * shape. No points at all is never "drawn".
 */
export async function boardGeometryDrawn(page: Page): Promise<boolean> {
  const points = await readPointBoxes(page);
  if (points.length === 0) return false;
  const samples = await sampleTriangleOrientation(page, points);
  // Drawn: a point that reads as a triangle, or a block painted in a colour that
  // stands out from the board (the bar's and tray's rule), or a stripe — a solid
  // bar of colour standing in for a point (a full-bleed striped board draws no
  // triangle and no felt, so its stripes are the drawing). A block the felt's own
  // shading makes — paint read against a point's own contrast reaches down to
  // the felt's noise — is not a board drawn (test set X-blank-board: a plain
  // shaded board was judged drawn and its "board comes up blank" never told).
  const standsOut = (s: TriangleSample) => s.peak > 45 || colourDeltaE(s.peakColour, s.felt) >= STANDS_OUT_FROM;
  if (samples.some((s) => s.shape === "inward" || s.shape === "outward" || s.shape === "stripe" || (s.shape === "block" && standsOut(s)))) return true;
  return (await faintWedgesShown(page, points)) >= FAINT_WEDGES_FOR_A_BOARD;
}

/**
 * A board drawn faint is still drawn. The test above once asked for paint 45 from
 * the felt, so triangles drawn plainly visible but faint (a see-through brown
 * wedge on green, 26 from the felt) failed it, the page was
 * judged never drawn, and the model was told "the board itself never draws —
 * there are no points or triangles" about a board a player could see (step-4
 * sweep, 30 saved builds). Faint triangles are F30's to tell, in its own stage.
 * It still reads them on a shaded felt, which one felt colour can't.
 *
 * Read against the point's OWN ROW, not one felt colour: at each depth the
 * point's middle is compared with the two edges of its box at the same height,
 * which show the felt beside a triangle that narrows away from them. A felt
 * that shades from top to bottom (the reference's runs 21 from end to end)
 * cancels out, so a blank board never reads as drawn — a single felt colour and
 * a lower threshold read that shading as paint (test set X-blank-board).
 * A point counts when some depths show a wedge and some don't: a triangle
 * narrows to nothing at its tip, a plain box shows nothing anywhere.
 */
async function faintWedgesShown(page: Page, points: PointBox[]): Promise<number> {
  const hideStyle = await page.addStyleTag({
    content: '[data-testid="checker"], [data-testid="hint"] { visibility: hidden !important; }',
  });
  try {
    const buf = await page.screenshot({ type: "png" });
    const dataUrl = "data:image/png;base64," + buf.toString("base64");
    return await page.evaluate(
      async ({ dataUrl, points, floor }) => {
        const img = new Image();
        await new Promise<void>((resolve, reject) => {
          img.onload = () => resolve();
          img.onerror = () => reject(new Error("screenshot PNG failed to decode in-browser"));
          img.src = dataUrl;
        });
        const canvas = document.createElement("canvas");
        canvas.width = img.naturalWidth;
        canvas.height = img.naturalHeight;
        const ctx = canvas.getContext("2d");
        if (!ctx) throw new Error("canvas 2d context unavailable");
        ctx.drawImage(img, 0, 0);
        const dpr = img.naturalWidth / window.innerWidth;
        const at = (x: number, y: number): number[] => {
          const d = ctx.getImageData(Math.round(x * dpr), Math.round(y * dpr), 1, 1).data;
          return [d[0], d[1], d[2]];
        };
        const dist = (a: number[], b: number[]) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
        const midY = points.reduce((sum, p) => sum + p.y + p.height / 2, 0) / points.length;
        let wedges = 0;
        for (const p of points) {
          if (p.width < 6 || p.height < 6) continue;
          const top = p.y + p.height / 2 < midY;
          let shown = 0;
          let bare = 0;
          for (const depth of [0.15, 0.3, 0.45, 0.6, 0.75, 0.9]) {
            const y = top ? p.y + p.height * depth : p.y + p.height * (1 - depth);
            const left = at(p.x + 2, y);
            const right = at(p.x + p.width - 3, y);
            if (dist(left, right) > floor) continue; // the edges don't show one felt here
            const felt = [0, 1, 2].map((i) => (left[i] + right[i]) / 2);
            if (dist(at(p.x + p.width / 2, y), felt) > floor) shown += 1;
            else bare += 1;
          }
          if (shown > 0 && bare > 0) wedges += 1;
        }
        return wedges;
      },
      { dataUrl, points, floor: FAINT_WEDGE_FLOOR },
    );
  } finally {
    await hideStyle.evaluate((element) => (element as Element).remove());
  }
}

/** A wedge 15 from the felt beside it is plainly visible; flat felt reads ~0. */
const FAINT_WEDGE_FLOOR = 15;
/** Three points, so a stray mark on one box (a label, a border) never reads as a board. */
const FAINT_WEDGES_FOR_A_BOARD = 3;
/** A solid bar the player sees is far more than 45 from the felt; the felt's own shading runs <= ~21. */
const STRIPE_MARGIN = 45;


/**
 * What colours show beside the triangles. The board is one plain colour and the
 * points are drawn on it, so the strips either side of every point's box (a half to
 * three quarters of the way in from its rim, where a triangle has narrowed away) are all the
 * board's colour. `share` is the part of those samples within 45 of the
 * commonest colour: the reference reads 100%, a board whose point columns are
 * painted in stripes behind black triangles (run 1791318365) reads 50%.
 */
export async function sampleBoardColour(
  page: Page,
  points: PointBox[],
  // The board's middle comes from ALL its points: a subset (a caller reading
  // only some of them) would move the average and put a row on the wrong side.
  allPoints: PointBox[] = points,
): Promise<{ share: number; colours: number[][] }> {
  const boardMidY = allPoints.reduce((sum, p) => sum + p.y + p.height / 2, 0) / allPoints.length;
  const hideStyle = await page.addStyleTag({
    content: '[data-testid="checker"], [data-testid="hint"] { visibility: hidden !important; }',
  });
  try {
    const buf = await page.screenshot({ type: "png" });
    const dataUrl = "data:image/png;base64," + buf.toString("base64");
    return await page.evaluate(
      async ({ dataUrl, points, midY }) => {
        const img = new Image();
        await new Promise<void>((resolve, reject) => {
          img.onload = () => resolve();
          img.onerror = () => reject(new Error("screenshot PNG failed to decode in-browser"));
          img.src = dataUrl;
        });
        const canvas = document.createElement("canvas");
        canvas.width = img.naturalWidth;
        canvas.height = img.naturalHeight;
        const ctx = canvas.getContext("2d");
        if (!ctx) throw new Error("canvas 2d context unavailable");
        ctx.drawImage(img, 0, 0);
        const dpr = img.naturalWidth / window.innerWidth;
        const at = (x: number, y: number): number[] => {
          const d = ctx.getImageData(Math.round(x * dpr), Math.round(y * dpr), 1, 1).data;
          return [d[0], d[1], d[2]];
        };
        // Where a triangle has narrowed away: a half to three quarters of the way in
        // from its rim, at the very sides of its box. Nearer the rim a wide triangle
        // fills the box and shows its own colour there.
        const samples: number[][] = [];
        for (const p of points) {
          const top = p.y + p.height / 2 < midY;
          for (const depth of [0.55, 0.65, 0.75]) {
            const y = top ? p.y + p.height * depth : p.y + p.height * (1 - depth);
            for (const fx of [0.04, 0.96]) samples.push(at(p.x + p.width * fx, y));
          }
        }
        const clusters: { c: number[]; n: number }[] = [];
        for (const c of samples) {
          const k = clusters.find((k) => Math.hypot(k.c[0] - c[0], k.c[1] - c[1], k.c[2] - c[2]) < 45);
          if (k) k.n += 1;
          else clusters.push({ c, n: 1 });
        }
        clusters.sort((a, b) => b.n - a.n);
        return { share: samples.length ? clusters[0].n / samples.length : 0, colours: clusters.slice(0, 3).map((k) => k.c) };
      },
      { dataUrl, points, midY: boardMidY },
    );
  } finally {
    await hideStyle.evaluate((el) => (el as HTMLElement).remove()).catch(() => undefined);
  }
}


/**
 * The colour a player sees in the middle of each box (a bar, an off tray), read
 * from a screenshot with the checkers and hints hidden: the mean of three samples
 * down the box's centre line, so a gradient reads as the colour it averages to.
 * null for a box that is not there.
 */
export async function sampleBoxColours(
  page: Page,
  boxes: ({ x: number; y: number; width: number; height: number } | null)[],
): Promise<(number[] | null)[]> {
  const hideStyle = await page.addStyleTag({
    content: '[data-testid="checker"], [data-testid="hint"] { visibility: hidden !important; }',
  });
  try {
    const buf = await page.screenshot({ type: "png" });
    const dataUrl = "data:image/png;base64," + buf.toString("base64");
    return await page.evaluate(
      async ({ dataUrl, boxes }) => {
        const img = new Image();
        await new Promise<void>((resolve, reject) => {
          img.onload = () => resolve();
          img.onerror = () => reject(new Error("screenshot PNG failed to decode in-browser"));
          img.src = dataUrl;
        });
        const canvas = document.createElement("canvas");
        canvas.width = img.naturalWidth;
        canvas.height = img.naturalHeight;
        const ctx = canvas.getContext("2d");
        if (!ctx) throw new Error("canvas 2d context unavailable");
        ctx.drawImage(img, 0, 0);
        const dpr = img.naturalWidth / window.innerWidth;
        const at = (x: number, y: number): number[] => {
          const d = ctx.getImageData(Math.round(x * dpr), Math.round(y * dpr), 1, 1).data;
          return [d[0], d[1], d[2]];
        };
        return boxes.map((b) => {
          if (!b) return null;
          const samples = [0.2, 0.5, 0.8].map((f) => at(b.x + b.width / 2, b.y + b.height * f));
          return [0, 1, 2].map((i) => Math.round(samples.reduce((sum, c) => sum + c[i], 0) / samples.length));
        });
      },
      { dataUrl, boxes },
    );
  } finally {
    await hideStyle.evaluate((el) => (el as HTMLElement).remove()).catch(() => undefined);
  }
}


/**
 * The board AREA read from the drawn element boxes: the union of the visible
 * `board`, `playfield`, `bar` and `off-tray` boxes — ONE union, shared by
 * readDrawnBoard and boardAreaPainted. `picture` names the whole-board element a
 * player would call the picture (the playfield first, else the board frame), or
 * "board elements" when neither is drawn. `onePicture` says whether that element
 * is a single canvas/svg/img — a picture by definition — which informs a
 * caller's wording but NEVER decides painted-ness: the pixels do that.
 */
async function boardAreaBox(page: Page): Promise<{
  box: { x: number; y: number; width: number; height: number } | null;
  picture: string;
  onePicture: boolean;
}> {
  return page.evaluate(() => {
    const shown = (sel: string) =>
      [...document.querySelectorAll<HTMLElement>(sel)]
        .map((el) => ({ el, r: el.getBoundingClientRect() }))
        .filter(({ r }) => r.width > 0 && r.height > 0);
    const drawn = [
      ...shown('[data-testid="board"]'),
      ...shown('[data-testid="playfield"]'),
      ...shown('[data-testid="bar"]'),
      ...shown('[data-testid="off-tray"]'),
    ];
    if (drawn.length === 0) return { box: null, picture: "no board element drawn", onePicture: false };
    const x = Math.min(...drawn.map(({ r }) => r.left));
    const y = Math.min(...drawn.map(({ r }) => r.top));
    const right = Math.max(...drawn.map(({ r }) => r.right));
    const bottom = Math.max(...drawn.map(({ r }) => r.bottom));
    // The element a player would call "the picture": the whole-board canvas
    // first, then the board frame itself.
    const whole = shown('[data-testid="playfield"]')[0] ?? shown('[data-testid="board"]')[0];
    const picture = whole
      ? `a <${whole.el.tagName.toLowerCase()} data-testid="${whole.el.dataset.testid}"> element`
      : "board elements";
    // `tagName` is uppercased for HTML elements but not for SVG ones, so
    // normalise before matching.
    const onePicture = whole ? ["CANVAS", "SVG", "IMG"].includes(whole.el.tagName.toUpperCase()) : false;
    return { box: { x, y, width: right - x, height: bottom - y }, picture, onePicture };
  });
}


/**
 * The drawn board, read once from the picture. One screenshot, checkers and
 * hints hidden (as the other picture helpers hide them); every answer below is
 * measured from that picture, with the tags used only to say WHERE to look.
 */
export async function readDrawnBoard(page: Page): Promise<DrawnBoard> {
  const hideStyle = await page.addStyleTag({
    content: '[data-testid="checker"], [data-testid="hint"] { visibility: hidden !important; }',
  });
  try {
    // ONE union for the board area, shared with boardAreaPainted. When no board
    // element is drawn there is no extent to read: return the same empty board
    // the no-picture path has always returned.
    const area = await boardAreaBox(page);
    if (area.box === null) {
      return {
        boardArea: { x: 0, y: 0, width: 0, height: 0 },
        points: [],
        middleLine: 0,
        middleBand: { x: 0, y: 0, width: 0, height: 0 },
        feltMedians: [],
        bar: { present: false, x: 0, width: 0, heightCoverage: 0, middleBandColour: null, hasEdge: false, classification: "undrawn", feltBeside: null, deltaE: null },
        tray: { present: false, x: 0, width: 0, heightCoverage: 0, middleBandColour: null, hasEdge: false, classification: "undrawn", feltBeside: null, deltaE: null },
        barMatch: null,
        trayMatch: null,
        pointMatch: null,
      };
    }
    const buf = await page.screenshot({ type: "png" });
    const dataUrl = "data:image/png;base64," + buf.toString("base64");
    const raw = await page.evaluate(async ({ dataUrl, boardArea }) => {
      const img = new Image();
      await new Promise<void>((resolve, reject) => {
        img.onload = () => resolve();
        img.onerror = () => reject(new Error("screenshot PNG failed to decode in-browser"));
        img.src = dataUrl;
      });
      const canvas = document.createElement("canvas");
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      const ctx = canvas.getContext("2d");
      if (!ctx) throw new Error("canvas 2d context unavailable");
      ctx.drawImage(img, 0, 0);
      const dpr = img.naturalWidth / window.innerWidth;
      const box = (el: Element) => {
        const r = el.getBoundingClientRect();
        return { x: r.left, y: r.top, width: r.width, height: r.height };
      };
      const boxes = (sel: string) => [...document.querySelectorAll<HTMLElement>(sel)].map(box);
      // A point is covered when two or more of five spots inside its box land on
      // an element that is neither the tagged element, inside it, nor one of its
      // ancestors (the checkers and hints are hidden for this read, so they never
      // count). Off-screen spots are never counted as covered.
      const covered = (el: Element): boolean => {
        const r = el.getBoundingClientRect();
        const spots = [[0.5, 0.5], [0.25, 0.25], [0.75, 0.25], [0.25, 0.75], [0.75, 0.75]];
        let hits = 0;
        for (const [fx, fy] of spots) {
          const hit = document.elementFromPoint(r.left + r.width * fx, r.top + r.height * fy);
          if (hit && hit !== el && !el.contains(hit) && !hit.contains(el)) hits += 1;
        }
        return hits >= 2;
      };
      const points = [...document.querySelectorAll<HTMLElement>('[data-testid="point"]')].map((el) => ({
        num: Number(el.dataset.point),
        ...box(el),
        covered: covered(el),
      }));
      const barTags = boxes('[data-testid="bar"]');
      const trayTags = boxes('[data-testid="off-tray"]');
      // The RGBA bytes as base64 (built in chunks so the call stack never overflows).
      const bytes = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
      let binary = "";
      const CHUNK = 0x8000;
      for (let i = 0; i < bytes.length; i += CHUNK) {
        binary += String.fromCharCode(...bytes.subarray(i, i + CHUNK));
      }
      return {
        width: canvas.width,
        height: canvas.height,
        data: btoa(binary),
        dpr,
        boardArea,
        points,
        barTags,
        trayTags,
      };
    }, { dataUrl, boardArea: area.box });

    const bytes = Buffer.from(raw.data, "base64");
    const data = new Uint8ClampedArray(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const toDevice = (r: { x: number; y: number; width: number; height: number }) => ({
      x: r.x * raw.dpr,
      y: r.y * raw.dpr,
      width: r.width * raw.dpr,
      height: r.height * raw.dpr,
    });
    const measured = measureDrawnBoard({
      width: raw.width,
      height: raw.height,
      data,
      boardArea: toDevice(raw.boardArea),
      points: raw.points.map((p) => ({ num: p.num, covered: p.covered, ...toDevice(p) })),
      barTags: raw.barTags.map(toDevice),
      trayTags: raw.trayTags.map(toDevice),
    });
    const toCss = (r: { x: number; y: number; width: number; height: number }) => ({
      x: r.x / raw.dpr,
      y: r.y / raw.dpr,
      width: r.width / raw.dpr,
      height: r.height / raw.dpr,
    });
    return {
      boardArea: toCss(measured.boardArea),
      points: measured.points.map((p) => ({
        num: p.num,
        row: p.row,
        column: toCss(p.column),
        region: toCss(p.region),
      })),
      middleLine: measured.middleLine / raw.dpr,
      middleBand: toCss(measured.middleBand),
      feltMedians: measured.feltMedians,
      bar: { ...measured.bar, x: measured.bar.x / raw.dpr, width: measured.bar.width / raw.dpr },
      tray: { ...measured.tray, x: measured.tray.x / raw.dpr, width: measured.tray.width / raw.dpr },
      barMatch: measured.barMatch,
      trayMatch: measured.trayMatch,
      pointMatch: measured.pointMatch,
    };
  } finally {
    await hideStyle.evaluate((el) => (el as HTMLElement).remove()).catch(() => undefined);
  }
}


/**
 * The 9 by 9 grid of RGB samples every box is read from: points inset 15% from
 * the box's sides, so a die's spots or a piece's rim — a minority of the grid —
 * never set its face. ONE read for every box measurement built on a box's
 * median (sampleBoxBrightness, sampleBoxMedianColour), so both look at exactly
 * the same spots. Read from a screenshot. null for a box that is not there.
 */
async function sampleBoxGrid(
  page: Page,
  boxes: ({ x: number; y: number; width: number; height: number } | null)[],
): Promise<(number[][] | null)[]> {
  const buf = await page.screenshot({ type: "png" });
  const dataUrl = "data:image/png;base64," + buf.toString("base64");
  return page.evaluate(
    async ({ dataUrl, boxes }) => {
      const img = new Image();
      await new Promise<void>((resolve, reject) => {
        img.onload = () => resolve();
        img.onerror = () => reject(new Error("screenshot PNG failed to decode in-browser"));
        img.src = dataUrl;
      });
      const canvas = document.createElement("canvas");
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      const ctx = canvas.getContext("2d");
      if (!ctx) throw new Error("canvas 2d context unavailable");
      ctx.drawImage(img, 0, 0);
      const dpr = img.naturalWidth / window.innerWidth;
      const at = (x: number, y: number): number[] => {
        const d = ctx.getImageData(Math.round(x * dpr), Math.round(y * dpr), 1, 1).data;
        return [d[0], d[1], d[2]];
      };
      return boxes.map((b) => {
        if (!b) return null;
        const samples: number[][] = [];
        for (let i = 0; i < 9; i++) {
          for (let j = 0; j < 9; j++) {
            samples.push(at(b.x + b.width * (0.15 + (0.7 * i) / 8), b.y + b.height * (0.15 + (0.7 * j) / 8)));
          }
        }
        return samples;
      });
    },
    { dataUrl, boxes },
  );
}

/** The median of one channel over a box's grid samples — the box's own face. */
function medianChannel(samples: number[][], channel: number): number {
  const values = samples.map((c) => c[channel]).sort((p, q) => p - q);
  return values[Math.floor(values.length / 2)];
}

/**
 * How light or dark each box looks to a player: the median brightness (0 black ..
 * 1 white) over its 9 by 9 grid of points. The median is the box's own face —
 * the spots of a die or the rim of a piece are a minority of the samples —
 * whether it is drawn as a fill, a gradient or an image. Read from a screenshot.
 * null for a box that is not there.
 */
export async function sampleBoxBrightness(
  page: Page,
  boxes: ({ x: number; y: number; width: number; height: number } | null)[],
): Promise<(number | null)[]> {
  const grid = await sampleBoxGrid(page, boxes);
  return grid.map((samples) => {
    if (samples === null) return null;
    const values = samples
      .map(([r, g, b]) => (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255)
      .sort((p, q) => p - q);
    return values[Math.floor(values.length / 2)];
  });
}

/**
 * The colour each box is painted, read from the SAME 9 by 9 grid: the
 * per-channel median RGB (0–255). It is what is DRAWN, never a stylesheet value
 * — a face that is an image or a gradient reads as the colour a player sees.
 * null for a box that is not there.
 */
export async function sampleBoxMedianColour(
  page: Page,
  boxes: ({ x: number; y: number; width: number; height: number } | null)[],
): Promise<(number[] | null)[]> {
  const grid = await sampleBoxGrid(page, boxes);
  return grid.map((samples) =>
    samples === null ? null : [medianChannel(samples, 0), medianChannel(samples, 1), medianChannel(samples, 2)],
  );
}

/**
 * Whether each die is DRAWN: a face filled in behind its number, only an outline,
 * or bare — the number alone on whatever lies behind it. Read from the picture,
 * against the strip just outside the die's own box, so a build's panel colour
 * never matters. Run 1798109227 showed a cream "5" and a black "3" on the panel;
 * the median of their boxes was panel seen between the strokes, and the build was
 * about to be told its dice were the wrong colours. Meant for dice that are not
 * faded: a faint face is close to what is behind it.
 */
export type DieBody = "drawn" | "outline" | "bare";
export async function dieBodies(
  page: Page,
  boxes: { x: number; y: number; width: number; height: number }[],
): Promise<{ body: DieBody; behind: number[] }[]> {
  const buf = await page.screenshot({ type: "png" });
  const dataUrl = "data:image/png;base64," + buf.toString("base64");
  return page.evaluate(
    async ({ dataUrl, boxes }) => {
      const img = new Image();
      await new Promise<void>((resolve, reject) => {
        img.onload = () => resolve();
        img.onerror = () => reject(new Error("screenshot PNG failed to decode in-browser"));
        img.src = dataUrl;
      });
      const canvas = document.createElement("canvas");
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      const ctx = canvas.getContext("2d");
      if (!ctx) throw new Error("canvas 2d context unavailable");
      ctx.drawImage(img, 0, 0);
      const dpr = img.naturalWidth / window.innerWidth;
      const at = (x: number, y: number): number[] => [...ctx.getImageData(Math.round(x * dpr), Math.round(y * dpr), 1, 1).data].slice(0, 3);
      const steps = Array.from({ length: 11 }, (_, i) => i / 10);
      const inAny = (x: number, y: number) => boxes.some((b) => x > b.x - 2 && x < b.x + b.width + 2 && y > b.y - 2 && y < b.y + b.height + 2);
      const near = (p: number[], q: number[]) => Math.max(...p.map((v, i) => Math.abs(v - q[i]))) <= 10;
      return boxes.map((b) => {
        // Just outside: four strips, 4 px away, never on the other die.
        const outside = steps.flatMap((t) => [[b.x + t * b.width, b.y - 4], [b.x + t * b.width, b.y + b.height + 4], [b.x - 4, b.y + t * b.height], [b.x + b.width + 4, b.y + t * b.height]]).filter(([x, y]) => !inAny(x, y)).map(([x, y]) => at(x, y));
        const mid = (c: number) => outside.map((p) => p[c]).sort((p, q) => p - q)[Math.floor(outside.length / 2)] ?? 0;
        const behind = [mid(0), mid(1), mid(2)];
        const face = steps.flatMap((i) => steps.map((j) => at(b.x + b.width * (0.1 + 0.8 * i), b.y + b.height * (0.1 + 0.8 * j))));
        const through = face.filter((p) => near(p, behind)).length / face.length;
        const rim = steps.slice(2, 9).flatMap((t) => [[b.x + t * b.width, b.y + 1], [b.x + t * b.width, b.y + b.height - 1.5], [b.x + 1, b.y + t * b.height], [b.x + b.width - 1.5, b.y + t * b.height]]).map(([x, y]) => at(x, y));
        const edged = rim.filter((p) => !near(p, behind)).length / rim.length;
        return { body: through < 0.45 ? ("drawn" as const) : edged > 0.7 ? ("outline" as const) : ("bare" as const), behind };
      });
    },
    { dataUrl, boxes },
  );
}

/**
 * What a player sees in place of dice, in a player's words; null when both are drawn.
 * An outlined die on a panel as dark as the black pieces is a dark die to look at.
 */
export function noDiceInWords(dice: { body: DieBody; behind: number[]; text: string }[], blackPiece: number[]): string | null {
  const dark = (c: number[]) => Math.max(...c.map((v, i) => Math.abs(v - blackPiece[i]))) <= 30;
  const missing = dice.filter((d) => d.body === "bare" || (d.body === "outline" && !dark(d.behind)));
  if (!missing.length) return null;
  const numbers = missing.map((d) => d.text).filter((t) => /^[1-6]$/.test(t));
  if (missing.some((d) => d.body === "outline")) return missing.length === 1 ? "one of them as an empty outline" : "two empty outlines";
  if (numbers.length !== missing.length) return missing.length === 1 ? "one of them as loose spots" : "loose spots";
  return numbers.length === 1 ? `a bare ${numbers[0]} for one of them` : `a bare ${numbers.join(" and a bare ")}`;
}

/** How light a colour is to a player: 0 black .. 1 white (Rec. 709 weights). */
export function luminance(rgb: number[]): number {
  return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255;
}

/**
 * A clear 10×10 patch of the dice panel's own backdrop: the panel behind the
 * dice and the cube, at least 10 px from either (their shadows fall just
 * outside their boxes). null when the dice or their panel are not on the page.
 */
export async function diceBackdropBox(
  page: Page,
): Promise<{ x: number; y: number; width: number; height: number } | null> {
  return page.evaluate(() => {
    const diceBox = document.querySelector('[data-testid="dice"]');
    if (!diceBox) return null;
    const obstacles = [...document.querySelectorAll('[data-testid="die"], [data-testid="cube"]')]
      .map((el) => el.getBoundingClientRect())
      .filter((r) => r.width > 0 && r.height > 0);
    const size = 10;
    const clear = (x: number, y: number) =>
      obstacles.every((r) => Math.max(r.left - (x + size), x - r.right, r.top - (y + size), y - r.bottom) >= 10);
    // The nearest box around the dice that has a clear patch: a tight one round the dice and the cube may have none
    // (the reference's own dice sat beside the cube in one, 12-18), and then the panel around it is what shows.
    for (let panel = diceBox.parentElement; panel && panel !== document.documentElement; panel = panel.parentElement) {
      const p = panel.getBoundingClientRect();
      for (let x = p.right - 14 - size; x >= p.left + 14; x -= 2) {
        for (let y = p.top + 14; y + size <= p.bottom - 14; y += 2) {
          if (clear(x, y)) return { x, y, width: size, height: size };
        }
      }
    }
    return null;
  });
}

/**
 * Each visible die's EFFECTIVE opacity — its own computed opacity multiplied by
 * every ancestor's computed opacity up to the document root. A die faded by a
 * CSS filter, a colour swap or an overlay leaves this at 1 (those never touch
 * the `opacity` property), so a recovered fill is only ever computed for an
 * opacity-based fade. Read from the page, in the same DOM order that
 * `page.locator('[data-testid="die"]')` yields after its `checkVisibility()`
 * filter.
 */
export async function effectiveDieOpacities(page: Page): Promise<number[]> {
  return page.evaluate(() => {
    const effective = (el: HTMLElement): number => {
      let alpha = 1;
      let node: HTMLElement | null = el;
      while (node) {
        const o = Number.parseFloat(getComputedStyle(node).opacity);
        if (Number.isFinite(o)) alpha *= o;
        node = node.parentElement;
      }
      return alpha;
    };
    return [...document.querySelectorAll('[data-testid="die"]')]
      .filter((el) => (el as HTMLElement).checkVisibility())
      .map((el) => effective(el as HTMLElement));
  });
}

/**
 * The fill a box would show at FULL opacity, given the colour it is DRAWN, the
 * colour of the backdrop behind it, and its EFFECTIVE opacity (own × ancestors).
 * A faded box composites toward the backdrop: drawn = (1−α)·backdrop + α·fill,
 * so fill = (drawn − (1−α)·backdrop) / α, clamped to the byte range. α is the
 * build's own computed value — never a fixed constant. At α ≥ 1 this returns
 * the drawn colour untouched, so a die faded by a filter or a colour swap
 * (which leave opacity at 1) is judged as drawn.
 */
export function recoverFill(observed: number[], backdrop: number[], alpha: number): number[] {
  if (alpha >= 1) return observed;
  return observed.map((v, i) =>
    Math.max(0, Math.min(255, Math.round((v - (1 - alpha) * backdrop[i]) / alpha))),
  );
}

// How much a box's drawing stands out from itself: the spread between its dark
// and light pixels (99th minus 1st percentile of brightness) on a 41x41 grid.
// A die dimmed or greyed out loses that spread — its face and pips draw closer
// together — whatever colour either is. The tails are that narrow because a
// die's number can cover well under a tenth of its face: a 10th percentile read
// a plain white face with a bold digit as 0.00, so no live die ever counted as
// bright (run 1793021515, round 4). null for a missing box.
export async function sampleBoxContrast(
  page: Page,
  boxes: ({ x: number; y: number; width: number; height: number } | null)[],
): Promise<(number | null)[]> {
  const buf = await page.screenshot({ type: "png" });
  const dataUrl = "data:image/png;base64," + buf.toString("base64");
  return page.evaluate(
    async ({ dataUrl, boxes }) => {
      const img = new Image();
      await new Promise<void>((resolve, reject) => {
        img.onload = () => resolve();
        img.onerror = () => reject(new Error("screenshot PNG failed to decode in-browser"));
        img.src = dataUrl;
      });
      const canvas = document.createElement("canvas");
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      const ctx = canvas.getContext("2d");
      if (!ctx) throw new Error("canvas 2d context unavailable");
      ctx.drawImage(img, 0, 0);
      const dpr = img.naturalWidth / window.innerWidth;
      const brightness = (x: number, y: number): number => {
        const d = ctx.getImageData(Math.round(x * dpr), Math.round(y * dpr), 1, 1).data;
        return (0.2126 * d[0] + 0.7152 * d[1] + 0.0722 * d[2]) / 255;
      };
      return boxes.map((b) => {
        if (!b) return null;
        const values: number[] = [];
        for (let i = 0; i < 41; i++) {
          for (let j = 0; j < 41; j++) {
            values.push(brightness(b.x + b.width * (0.1 + (0.8 * i) / 40), b.y + b.height * (0.1 + (0.8 * j) / 40)));
          }
        }
        values.sort((p, q) => p - q);
        return values[Math.floor(values.length * 0.99)] - values[Math.floor(values.length * 0.01)];
      });
    },
    { dataUrl, boxes },
  );
}

/**
 * How much each box stands out from what is behind it: the absolute difference
 * between the box's median brightness and the backdrop's median brightness
 * (Rec.709 luma, 0..1), both read from one screenshot on the same 9x9 grid.
 * A die that fades (opacity down) composites toward what is behind it, so its
 * median draws toward the backdrop's and this difference shrinks — the
 * "stands out less from what is behind it" measure of a fade, paired with
 * sampleBoxContrast's face-vs-number spread. null when a box or the backdrop
 * is missing.
 */
export async function sampleBoxStandout(
  page: Page,
  boxes: ({ x: number; y: number; width: number; height: number } | null)[],
  backdrop: { x: number; y: number; width: number; height: number } | null,
): Promise<(number | null)[]> {
  const grid = await sampleBoxGrid(page, [...boxes, backdrop]);
  const lumas = grid.map((samples) => {
    if (samples === null) return null;
    const values = samples
      .map(([r, g, b]) => (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255)
      .sort((p, q) => p - q);
    return values[Math.floor(values.length / 2)];
  });
  const backdropLuma = lumas[lumas.length - 1];
  return lumas.slice(0, boxes.length).map((l) =>
    l === null || backdropLuma === null ? null : Math.abs(l - backdropLuma),
  );
}

/**
 * Whether the board AREA shows a drawn board — judged from the PIXELS, not from
 * the point tags. `boardGeometryDrawn` and `readDrawnBoard` anchor on
 * `[data-testid="point"]`: a build that draws the whole board inside one
 * `<canvas data-testid="playfield">`, with no tagged points, bar or tray, has no
 * anchor and reads "not drawn" even when a complete board is on screen. This
 * helper asks the other question — is there a picture in the board area, or is
 * that area blank? — by sampling the union of the visible `board`, `playfield`,
 * `bar` and `off-tray` boxes (checkers and hints hidden, as the other picture
 * readers hide them).
 *
 * Painted-ness is judged from the PIXEL spread alone: the union box is read
 * through the shared `sampleBoxContrast` (the 99th-minus-1st-percentile
 * luminance spread — a drawn board reads wide, a blank area flat) and a spread
 * above 0.15 counts as painted. The tag SHAPE never decides it — a
 * correctly-sized but empty `<canvas>` is blank, whatever element draws it — it
 * only informs the `picture` wording and the `onePicture` flag a caller may use
 * to say what it saw.
 *
 * `picture` names the element that was sampled (or says no element was drawn /
 * the area was blank) so a caller can tell the player what it saw.
 */
export async function boardAreaPainted(
  page: Page,
): Promise<{ painted: boolean; picture: string; onePicture: boolean }> {
  // The hide must not outlive the read: an injected style tag left behind keeps
  // every checker on the page invisible for the rest of the run — the same
  // try/finally readDrawnBoard uses.
  const hideStyle = await page.addStyleTag({
    content: '[data-testid="checker"], [data-testid="hint"] { visibility: hidden !important; }',
  });
  try {
    const area = await boardAreaBox(page);
    if (area.box === null) return { painted: false, picture: area.picture, onePicture: false };
    // PIXELS decide painted-ness: the union box through the shared contrast
    // reader. A drawn board reads wide (light triangles against dark felt), a
    // blank area flat (felt/wood gradients only); the tag shape only informs the
    // wording below.
    const [spread] = await sampleBoxContrast(page, [area.box]);
    const painted = (spread ?? 0) > 0.15;
    return { painted, picture: painted ? area.picture : "a blank board area", onePicture: area.onePicture };
  } finally {
    await hideStyle.evaluate((el) => (el as HTMLElement).remove()).catch(() => undefined);
  }
}

/**
 * Find every drawn checker in the picture, with no help from the DOM
 * declarations: one screenshot, decoded in-browser, then `findCheckerBlobs`
 * (the pure ink finder) given the point, bar and tray boxes as the search
 * regions. Checkers are left VISIBLE on purpose — the finder reads their ink —
 * and hints are excluded by colour inside the pure finder, so a build that
 * never tags its hints is still read correctly.
 *
 * The caller settles the board first (e.g. `waitForBoardSettled`): this is a
 * photograph, so a piece caught mid-slide would be measured where it was.
 * The returned centres and radii are CSS px, like every other box this file
 * returns; the pure finder works in device px and the conversion happens here.
 */
export async function findDrawnCheckers(page: Page): Promise<DrawnChecker[]> {
  const points = await readPointBoxes(page);
  const bar = await readBarBox(page);
  const tray = await readOffTray(page);
  const buf = await page.screenshot({ type: "png" });
  const dataUrl = "data:image/png;base64," + buf.toString("base64");
  const raw = await page.evaluate(async ({ dataUrl }) => {
    const img = new Image();
    await new Promise<void>((resolve, reject) => {
      img.onload = () => resolve();
      img.onerror = () => reject(new Error("screenshot PNG failed to decode in-browser"));
      img.src = dataUrl;
    });
    const canvas = document.createElement("canvas");
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("canvas 2d context unavailable");
    ctx.drawImage(img, 0, 0);
    // Sampled coordinates are CSS/viewport px; the screenshot is device px.
    const dpr = img.naturalWidth / window.innerWidth;
    // The RGBA bytes as base64 (built in chunks so the call stack never overflows).
    const bytes = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    let binary = "";
    const CHUNK = 0x8000;
    for (let i = 0; i < bytes.length; i += CHUNK) {
      binary += String.fromCharCode(...bytes.subarray(i, i + CHUNK));
    }
    return { width: canvas.width, height: canvas.height, data: btoa(binary), dpr };
  }, { dataUrl });

  const bytes = Buffer.from(raw.data, "base64");
  const data = new Uint8ClampedArray(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const toDevice = (r: { x: number; y: number; width: number; height: number }) => ({
    x: r.x * raw.dpr,
    y: r.y * raw.dpr,
    width: r.width * raw.dpr,
    height: r.height * raw.dpr,
  });
  const found = findCheckerBlobs({
    width: raw.width,
    height: raw.height,
    data,
    points: points.map((p) => ({ num: p.num, ...toDevice(p) })),
    bar: bar ? toDevice(bar) : null,
    tray: tray && tray.visible ? toDevice(tray) : null,
  });
  // The finder answers in buffer px; scale the centres and radii back to CSS px.
  return found.map((c) => ({
    ...c,
    centerX: c.centerX / raw.dpr,
    centerY: c.centerY / raw.dpr,
    radius: c.radius / raw.dpr,
  }));
}

/**
 * Every checker the DOM declares, including the ones parked off the numbered
 * points: `data-loc` may be a point number, "bar" or "off". This is the FULL
 * declaration set — unlike `readCheckerBoxes`, which filters to numeric points
 * only — so a declared bar checker can be told from one that was never placed.
 * Centres are CSS px.
 */
export async function readCheckerDeclarations(page: Page): Promise<CheckerDeclaration[]> {
  return page.locator('[data-testid="checker"]').evaluateAll((elements) =>
    elements.flatMap((element) => {
      const el = element as HTMLElement;
      const loc = el.dataset.loc;
      if (loc === undefined || loc === "") return [];
      const color = el.dataset.color;
      if (color !== "white" && color !== "black") return [];
      const rect = element.getBoundingClientRect();
      return [{ loc, color, centerX: rect.x + rect.width / 2, centerY: rect.y + rect.height / 2 }];
    }),
  );
}

/**
 * The overflow badges a board draws on a stack of more than six pieces: each
 * `[data-testid="checkerCount"]`'s text and the `data-loc` of the checker it
 * sits on (the badge's parent). An unplaced badge reports a null parentLoc.
 */
export async function readCheckerBadges(page: Page): Promise<CheckerBadge[]> {
  return page.locator('[data-testid="checkerCount"]').evaluateAll((elements) =>
    elements.map((el) => ({
      parentLoc: (el.parentElement as HTMLElement)?.dataset?.loc ?? null,
      text: (el.textContent ?? "").trim(),
    })),
  );
}

/** How a number is drawn on its marker: how tall, how far its middle is from the marker's, and how much it
 * stands out from what is behind it. Read from the picture, by taking the number away: what changes is the
 * number, whatever draws it. Null when nothing changed (no words on it). */
export interface NumberSeen { height: number; dx: number; dy: number; contrast: number }
export async function numbersOnMarkers(page: Page, selector: string): Promise<(NumberSeen | null)[]> {
  const still = await page.addStyleTag({ content: "*, *::before, *::after { animation: none !important; transition: none !important; }" });
  await page.waitForTimeout(100);
  const boxes = await page.locator(selector).evaluateAll((els) => els.map((el) => { const r = el.getBoundingClientRect(); return { x: r.x, y: r.y, width: r.width, height: r.height }; }));
  const withIt = await page.screenshot({ type: "png" });
  const all = ["", "::before", "::after"].flatMap((p) => [`${selector}${p}`, `${selector} *${p}`]).join(", ");
  const gone = await page.addStyleTag({ content: `${all} { color: transparent !important; -webkit-text-fill-color: transparent !important; -webkit-text-stroke-color: transparent !important; text-shadow: none !important; } ${selector} text, ${selector} tspan { fill: transparent !important; stroke: transparent !important; }` });
  const without = await page.screenshot({ type: "png" });
  await gone.evaluate((el) => (el as Element).remove());
  await still.evaluate((el) => (el as Element).remove());
  return page.evaluate(async ({ shots, boxes }) => {
    const read = async (url: string) => {
      const img = new Image();
      await new Promise<void>((resolve, reject) => { img.onload = () => resolve(); img.onerror = () => reject(new Error("screenshot PNG failed to decode in-browser")); img.src = url; });
      const canvas = document.createElement("canvas");
      canvas.width = img.naturalWidth; canvas.height = img.naturalHeight;
      const ctx = canvas.getContext("2d")!;
      ctx.drawImage(img, 0, 0);
      return { ctx, dpr: img.naturalWidth / window.innerWidth };
    };
    const [a, b] = [await read(shots[0]!), await read(shots[1]!)];
    const light = (d: Uint8ClampedArray, i: number) => {
      const c = [0, 1, 2].map((k) => { const v = d[i + k]! / 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
      return 0.2126 * c[0]! + 0.7152 * c[1]! + 0.0722 * c[2]!;
    };
    return boxes.map((box) => {
      const w = Math.round(box.width * a.dpr), h = Math.round(box.height * a.dpr);
      if (w < 2 || h < 2) return null;
      const at = [Math.round(box.x * a.dpr), Math.round(box.y * a.dpr)] as const;
      const p = a.ctx.getImageData(at[0], at[1], w, h).data, q = b.ctx.getImageData(at[0], at[1], w, h).data;
      let top = h, bottom = -1, left = w, right = -1;
      const ratios: number[] = [];
      for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
        const i = 4 * (y * w + x);
        if (Math.abs(p[i]! - q[i]!) + Math.abs(p[i + 1]! - q[i + 1]!) + Math.abs(p[i + 2]! - q[i + 2]!) <= 24) continue;
        top = Math.min(top, y); bottom = Math.max(bottom, y); left = Math.min(left, x); right = Math.max(right, x);
        const m = light(p, i), n = light(q, i);
        ratios.push((Math.max(m, n) + 0.05) / (Math.min(m, n) + 0.05));
      }
      if (bottom < 0) return null;
      ratios.sort((m, n) => n - m); // the strokes' own colour: their edges blend into what is behind
      return { height: (bottom - top + 1) / a.dpr, dx: ((left + right + 1) / 2 - w / 2) / a.dpr, dy: ((top + bottom + 1) / 2 - h / 2) / a.dpr, contrast: ratios[Math.floor(ratios.length * 0.2)]! };
    });
  }, { shots: [withIt, without].map((s) => "data:image/png;base64," + s.toString("base64")), boxes });
}
