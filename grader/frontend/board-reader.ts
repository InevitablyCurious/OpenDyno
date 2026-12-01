// ─────────────────────────────────────────────────────────────────────────────
// BOARD READER — what the board actually PAINTS, read from an RGB buffer.
//
// The geometry helpers (board-geometry.ts) measure the DOM: the box each tagged
// element occupies. A tag can sit on a box nobody can see, so those measurements
// say where things WOULD be drawn, not what a player looks at. This module is
// the other half: given the pixels of a screenshot and the tagged boxes, it
// reads whether each part is really drawn, how tall it is, and whether it stands
// out from the board.
//
// No imports, no DOM, no Playwright: pure maths over a typed array, so a Node
// (vitest) test can feed it a synthetic picture. Every coordinate is in the SAME
// integer space as the buffer — buffer pixels, row-major, RGBA, 4 bytes per px.
//
// The hard part is the felt: it shades top to bottom, so "is this part a
// different colour from the board?" cannot be answered against ONE felt colour
// sampled elsewhere (the trap that made every single-felt-colour check lie). The
// felt is read BESIDE each part, on the middle band between the rows — where a
// triangle narrows to nothing and only felt shows — and the part is compared
// with that.
// ─────────────────────────────────────────────────────────────────────────────

/**
 * How far apart two colours look (CIELAB ΔE 1976). Below FAINT_FROM two large
 * areas side by side read as one colour; from it up to STANDS_OUT_FROM they read
 * as faintly different — seen, but not standing out.
 */
export function colourDeltaE(a: number[], b: number[]): number {
  const lab = (c: number[]): number[] => {
    const lin = c.map((v) => {
      const s = v / 255;
      return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    });
    const xyz = [
      (0.4124 * lin[0] + 0.3576 * lin[1] + 0.1805 * lin[2]) / 0.95047,
      0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2],
      (0.0193 * lin[0] + 0.1192 * lin[1] + 0.9505 * lin[2]) / 1.08883,
    ].map((t) => (t > 216 / 24389 ? Math.cbrt(t) : ((24389 / 27) * t + 16) / 116));
    return [116 * xyz[1] - 16, 500 * (xyz[0] - xyz[1]), 200 * (xyz[1] - xyz[2])];
  };
  const [la, lb] = [lab(a), lab(b)];
  return Math.hypot(la[0] - lb[0], la[1] - lb[1], la[2] - lb[2]);
}

/** ΔE from which a strip the board's colour all but is still reads as apart. */
export const FAINT_FROM = 3;
/** ΔE from which a colour stands out from the board (or an RGB distance over 45). */
export const STANDS_OUT_FROM = 8;
/** How far a part's paint must run past its tag box before it "runs on" (a shadow or anti-aliased edge does not). */
const RUN_ON_PX = 8;

/** A box in buffer pixels: left edge, top edge, width, height. */
export interface ReaderRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** A point's tagged box, by number, in buffer pixels. */
export interface ReaderPoint {
  num: number;
  x: number;
  y: number;
  width: number;
  height: number;
  /** Another element is drawn over the point's box (the page's own hit test: two
   *  or more of five spots inside it land on an element that is neither the
   *  tagged element, inside it, nor one of its ancestors). */
  covered?: boolean;
}

/**
 * What a part reads as: drawn (stands out from the felt beside it, by colour or
 * by an edge), faint (apart from the felt, but not standing out), or undrawn
 * (nothing painted where the tag says it should be).
 */
export type PartClassification = "drawn" | "faint" | "undrawn";

/** A bar or off tray read from the picture. An undrawn part is still a truthy
 *  object (present:false, x:0, width:0) — gate on `present`, never on truthiness. */
export interface DrawnPart {
  present: boolean;
  /** Left edge of the painted run, buffer px. */
  x: number;
  /** Width of the run, in pixels (inclusive of both ends). */
  width: number;
  /** Share of the board's full height the part covers, top rim to bottom rim, 0..1:
   *  a part spanning both rows reads ≈ 1.0, a half-height one ≈ 0.5. Measured on the
   *  column through the middle line. */
  heightCoverage: number;
  /** The part's own colour on the middle band, or null when undrawn. */
  middleBandColour: number[] | null;
  hasEdge: boolean;
  classification: PartClassification;
  /** The felt beside the part on the middle band, or null when undrawn. */
  feltBeside: number[] | null;
  deltaE: number | null;
}

/** Whether the element tagged as a bar/off-tray matches the part the picture
 *  actually draws: `filled` = the part covers the tagged box horizontally (the
 *  box is not mostly felt); `runsOn` = the part's own colour continues past the
 *  tagged box's edge (left, right, top or bottom — never a side at the board's outer edge). */
export interface TagBoxMatch {
  filled: boolean;
  runsOn: boolean;
}

/** A point as read: where its column is and the rectangle its body is measured in. */
export interface DrawnPoint {
  num: number;
  row: "top" | "bottom";
  /** The point's tagged column, widened to the column pitch when it is narrow. */
  column: ReaderRect;
  /** The column's x-range over the row's rim-to-middle depth. */
  region: ReaderRect;
}

/** Everything the reader learned from the picture, in buffer pixels. */
export interface DrawnBoard {
  boardArea: ReaderRect;
  points: DrawnPoint[];
  /** Y of the line between the two rows, in buffer px. */
  middleLine: number;
  /** The band of rows the felt is read on. */
  middleBand: ReaderRect;
  /** [left half's felt, right half's felt]. */
  feltMedians: number[][];
  bar: DrawnPart;
  tray: DrawnPart;
  /** Whether the tagged bar box matches the drawn bar (null = no tag or no paint). */
  barMatch?: TagBoxMatch | null;
  /** Whether the tagged off-tray box matches the drawn tray (null = no tag or no paint). */
  trayMatch?: TagBoxMatch | null;
  /** For each element tagged `point`, whether the triangle drawn in its column
   *  runs on past the tag box (`runsOn`) or the tag box takes in a neighbour's
   *  triangle (`takesIn`). Numbers are the point numbers. */
  pointMatch?: { runsOn: number[]; takesIn: number[] } | null;
}

/** What the reader is given: the picture and the tagged boxes, all in buffer px. */
export interface BoardReaderInput {
  width: number;
  height: number;
  /** RGBA, 4 bytes per pixel, row-major. Alpha is ignored. */
  data: Uint8ClampedArray;
  boardArea: ReaderRect;
  points: ReaderPoint[];
  barTags: ReaderRect[];
  trayTags: ReaderRect[];
}

/** A pixel sampler: buffer coordinates in, [r, g, b] out. */
type AtFn = (x: number, y: number) => number[];

/** The point numbers drawn on the left half of a standard board. */
const LEFT_HALF = new Set([7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18]);

/** Sorted middle (the upper of the two middles for an even count). */
function median(xs: number[]): number {
  if (xs.length === 0) return 0;
  const sorted = [...xs].sort((a, b) => a - b);
  return sorted[Math.floor(sorted.length / 2)];
}

/** Per-channel median of a set of colours. */
function medianColour(colours: number[][]): number[] {
  if (colours.length === 0) return [0, 0, 0];
  return [0, 1, 2].map((channel) => median(colours.map((colour) => colour[channel])));
}

/** Plain RGB distance (the "painted" 45-unit measure the grader uses). */
function rgbDist(a: number[], b: number[]): number {
  return Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
}

/** A part with nothing painted where its tag says it should be. */
function undrawnPart(): DrawnPart {
  return {
    present: false,
    x: 0,
    width: 0,
    heightCoverage: 0,
    middleBandColour: null,
    hasEdge: false,
    classification: "undrawn",
    feltBeside: null,
    deltaE: null,
  };
}

/** One column's colour: the per-channel median down the middle band. */
function columnColour(x: number, bandRows: number[], at: AtFn): number[] {
  return medianColour(bandRows.map((y) => at(x, y)));
}

/**
 * Whether there is a SHARP colour step at column `x`: the colour at `x` differs
 * from the colour `dir * k` columns away, for k in 1..3, by FAINT_FROM ΔE or
 * more on ANY detection row. A gradual gradient (the felt's top-to-bottom shade,
 * an inset shadow) changes by a fraction of that per pixel and never trips it.
 */
function isStep(x: number, dir: 1 | -1, detectRows: number[], at: AtFn): boolean {
  return detectRows.some((y) =>
    [1, 2, 3].some((k) => colourDeltaE(at(x, y), at(x - dir * k, y)) >= FAINT_FROM),
  );
}

/**
 * The felt beside a run: the columns just outside each end, on the same band,
 * keeping only colours that are themselves felt-like (within ΔE 25 of the band's
 * felt, so a second part or a checker edge beside the run does not become the
 * felt). Falls back to the band's felt when neither side shows any.
 */
function feltBeside(run: [number, number], bandRows: number[], bandFelt: number[], at: AtFn): number[] {
  const samples = [run[0] - 2, run[0] - 4, run[1] + 2, run[1] + 4]
    .map((x) => columnColour(x, bandRows, at))
    .filter((colour) => colourDeltaE(colour, bandFelt) <= 25);
  return samples.length ? medianColour(samples) : bandFelt;
}

/**
 * Whether the run carries an edge of its own: a line on either side that stands
 * out from the felt. Counted at five heights down the row; a height counts when
 * any of the first three pixels inside that side is far from the felt, else when
 * the pixel exactly on the boundary is far while the one just outside is. Four
 * of the five heights on one side is an edge (one stray anti-aliased pixel is
 * not).
 */
function runHasEdge(run: [number, number], topRim: number, bottomRim: number, felt: number[], at: AtFn): boolean {
  const far = (colour: number[]): boolean => rgbDist(colour, felt) > 45 || colourDeltaE(colour, felt) >= STANDS_OUT_FROM;
  const hits = (edge: (inset: number) => number): number => {
    let count = 0;
    for (const fraction of [0.15, 0.3, 0.5, 0.7, 0.85]) {
      const y = Math.round(topRim + (bottomRim - topRim) * fraction);
      const insetFar = [1, 2, 3].some((inset) => far(at(edge(inset), y)));
      if (insetFar || (far(at(edge(0), y)) && !far(at(edge(-1), y)))) count += 1;
    }
    return count;
  };
  const left = hits((inset) => run[0] + inset);
  const right = hits((inset) => run[1] - inset);
  return Math.max(left, right) >= 4;
}

/**
 * How much of the rim-to-rim depth the part covers: at 25%, 50% and 75% of the
 * run's width, walk every row and mark it "part" where the pixel is nearer the
 * part's colour than the felt's. Near gaps are joined, the stretch containing
 * the middle line (the body of the part, not a stray fleck at a rim) is taken,
 * and the three lines' coverages are reduced to their median.
 */
function heightCoverage(
  run: [number, number],
  topRim: number,
  bottomRim: number,
  middleLine: number,
  partColour: number[],
  felt: number[],
  at: AtFn,
): number {
  const walkTop = Math.round(topRim);
  const walkBottom = Math.round(bottomRim);
  if (walkBottom < walkTop) return 0;
  const total = walkBottom - walkTop + 1;
  const span = run[1] - run[0];
  const target = Math.round(middleLine - topRim);
  const mergeGap = Math.max(1, Math.round(0.06 * (bottomRim - topRim)));
  const lines = [0.25, 0.5, 0.75].map((fraction) => {
    const x = run[0] + span * fraction;
    // Segments as offsets from the walk's first row, so `target` (an offset from
    // topRim) is comparable whichever way the buffer rounds.
    const segments: [number, number][] = [];
    let start: number | null = null;
    for (let offset = 0; offset < total; offset++) {
      const y = walkTop + offset;
      const colour = at(x, y);
      if (rgbDist(colour, partColour) < rgbDist(colour, felt)) {
        if (start === null) start = offset;
      } else if (start !== null) {
        segments.push([start, offset - 1]);
        start = null;
      }
    }
    if (start !== null) segments.push([start, total - 1]);

    const merged: [number, number][] = [];
    for (const segment of segments) {
      const previous = merged[merged.length - 1];
      if (previous && segment[0] - previous[1] - 1 <= mergeGap) previous[1] = segment[1];
      else merged.push([segment[0], segment[1]]);
    }
    if (merged.length === 0) return 0;
    const chosen = merged.find((segment) => segment[0] <= target && target <= segment[1]) ?? merged[0];
    return (chosen[1] - chosen[0] + 1) / total;
  });
  return median(lines);
}

/**
 * The rows a part is read on, and the line through them. A box that reaches the
 * middle band is read on the band, as before: there the triangles have narrowed
 * away and the felt shows. A box that does not reach it (a bar or tray drawn
 * short, above or below where the rows meet) is read on a band of the same depth
 * through its OWN middle, clamped to the box: a part is read where its tagged
 * box is, never on board outside it. Saved build sel-95eddeabeff5edce (2026-11-30)
 * draws its bar as a stub below the rows, tagged exactly; read on the middle band,
 * the "bar" was the point column above it and the contract told "the tagged
 * element covers board that isn't bar".
 */
function partRows(box: ReaderRect, bandRows: number[], middleLine: number): { rows: number[]; line: number } {
  const top = Math.ceil(box.y);
  const bottom = Math.floor(box.y + box.height - 1);
  if (bottom < top || bandRows.some((y) => y >= top && y <= bottom)) return { rows: bandRows, line: middleLine };
  const line = Math.round(box.y + box.height / 2);
  const half = Math.floor(bandRows.length / 2);
  const rows: number[] = [];
  for (let y = Math.max(top, line - half); y <= Math.min(bottom, line + half); y++) rows.push(y);
  return { rows: rows.length ? rows : [line], line };
}

/**
 * Read one bar or tray from the picture. The merged tag box IS the part's
 * position and size: `x` and `width` come from the box, and the paint inside it
 * decides whether the part is drawn, faint or undrawn. The box's colour on the
 * middle band is compared with the felt beside it, and the box's own edge is
 * checked. A null box is the undrawn sentinel.
 */
function measurePart(
  box: ReaderRect | null,
  bandRows: number[],
  bandFelt: number[],
  topRim: number,
  bottomRim: number,
  middleLine: number,
  at: AtFn,
): DrawnPart {
  if (box === null) return undrawnPart();
  const run: [number, number] = [box.x, box.x + box.width - 1];
  const { rows: readRows, line: readLine } = partRows(box, bandRows, middleLine);

  // The part's colour comes from the box's INTERIOR, at 25%, 50% and 75% of its
  // width: the edges may be a border of another colour, and a colour taken from
  // the border would make the fill read as "not part" in heightCoverage. It also
  // comes only from band pixels that are actually APART from the felt, not from
  // every band row: a part that fills only part of the band would otherwise take
  // its felt rows in with it. All collected pixels are the fallback when none is
  // apart.
  const bandPixels = readRows.flatMap((y) => [
    at(box.x + box.width * 0.25, y),
    at(box.x + box.width * 0.5, y),
    at(box.x + box.width * 0.75, y),
  ]);
  const apartPixels = bandPixels.filter((colour) => colourDeltaE(colour, bandFelt) >= FAINT_FROM);
  const colour = medianColour(apartPixels.length ? apartPixels : bandPixels);
  const felt = feltBeside(run, readRows, bandFelt, at);
  const edge = runHasEdge(run, topRim, bottomRim, felt, at);
  const deltaE = colourDeltaE(colour, felt);
  // A flat faint part has a sharp step at the box's boundary; a gradient shadow
  // (smooth, no step) does not. Detection looks at a narrow band around the
  // middle line, where the part is full-width and the felt beside is flat.
  const middleRow = Math.round(readLine);
  const detectRows = [middleRow - 1, middleRow, middleRow + 1];
  const hasStep = isStep(box.x, 1, detectRows, at) || isStep(box.x + box.width - 1, -1, detectRows, at);
  const classification: PartClassification =
    deltaE >= STANDS_OUT_FROM || edge ? "drawn"
    : deltaE >= FAINT_FROM && hasStep ? "faint"
    : "undrawn";

  return {
    present: classification !== "undrawn",
    x: box.x,
    width: box.width,
    heightCoverage: heightCoverage(run, topRim, bottomRim, readLine, colour, felt, at),
    middleBandColour: colour,
    hasEdge: edge,
    classification,
    feltBeside: felt,
    deltaE,
  };
}

/** The bar's tag taken together the way readBarBox merges it: the bounding
 *  union of every tagged box with positive area, or null when there are none. */
function mergeBarTags(tags: ReaderRect[]): ReaderRect | null {
  const rects = tags.filter((t) => t.width > 0 && t.height > 0);
  if (rects.length === 0) return null;
  const x0 = Math.min(...rects.map((t) => t.x));
  const y0 = Math.min(...rects.map((t) => t.y));
  const x1 = Math.max(...rects.map((t) => t.x + t.width));
  const y1 = Math.max(...rects.map((t) => t.y + t.height));
  return { x: x0, y: y0, width: x1 - x0, height: y1 - y0 };
}

/** The off tray's tag taken together the way readOffTray merges it: start from
 *  the first piece and absorb every other piece whose x-range overlaps by at
 *  least half the narrower and whose vertical gap is at most a tenth of the
 *  taller. Returns null when there are none. */
function mergeTrayTags(tags: ReaderRect[]): ReaderRect | null {
  const boxes = tags.filter((t) => t.width > 0 && t.height > 0);
  if (boxes.length === 0) return null;
  const merged = { ...boxes[0] };
  const parts = [0];
  let grew = true;
  while (grew) {
    grew = false;
    boxes.forEach((b, i) => {
      if (parts.includes(i)) return;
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
  return merged;
}

/** The part's vertical extent (top..bottom rows) within the board's rims, read
 *  down the run's middle column the way heightCoverage does: a row is "part"
 *  where it is nearer the part's colour than the felt's, near gaps are joined,
 *  and the segment holding the middle line is the body. */
function partVerticalExtent(
  run: [number, number],
  topRim: number,
  bottomRim: number,
  middleLine: number,
  partColour: number[],
  felt: number[],
  at: AtFn,
): { top: number; bottom: number } {
  const walkTop = Math.round(topRim);
  const walkBottom = Math.round(bottomRim);
  if (walkBottom < walkTop) return { top: Math.round(middleLine), bottom: Math.round(middleLine) };
  const x = Math.round(run[0] + (run[1] - run[0]) / 2);
  const total = walkBottom - walkTop + 1;
  const target = Math.round(middleLine - topRim);
  const mergeGap = Math.max(1, Math.round(0.06 * (bottomRim - topRim)));
  const segments: [number, number][] = [];
  let start: number | null = null;
  for (let offset = 0; offset < total; offset++) {
    const y = walkTop + offset;
    const colour = at(x, y);
    if (rgbDist(colour, partColour) < rgbDist(colour, felt)) {
      if (start === null) start = offset;
    } else if (start !== null) {
      segments.push([start, offset - 1]);
      start = null;
    }
  }
  if (start !== null) segments.push([start, total - 1]);
  const merged: [number, number][] = [];
  for (const segment of segments) {
    const previous = merged[merged.length - 1];
    if (previous && segment[0] - previous[1] - 1 <= mergeGap) previous[1] = segment[1];
    else merged.push([segment[0], segment[1]]);
  }
  if (merged.length === 0) return { top: Math.round(middleLine), bottom: Math.round(middleLine) };
  const chosen = merged.find((segment) => segment[0] <= target && target <= segment[1]) ?? merged[0];
  return { top: walkTop + chosen[0], bottom: walkTop + chosen[1] };
}

/** The part's horizontal extent (leftmost..rightmost columns) along row `y`,
 *  walked outward from the box's centre: a column is "part" where it is
 *  apart from the felt by FAINT_FROM, and the walk stops at the first column
 *  that is felt. This lets the walk cross a black seam into the surrounding bar
 *  (both are far from the felt) while a see-through zone's felt stops it.
 *  Bounded to the buffer's columns so a fully-apart row cannot loop forever
 *  (the sampler clamps, it never runs off). */
function partHorizontalExtent(
  box: ReaderRect,
  y: number,
  felt: number[],
  boardWidth: number,
  at: AtFn,
): { left: number; right: number } {
  const yy = Math.round(y);
  const isPart = (x: number): boolean => colourDeltaE(at(x, yy), felt) >= FAINT_FROM;
  const leftBound = 0;
  const rightBound = Math.max(0, boardWidth - 1);
  const start = Math.min(rightBound, Math.max(leftBound, Math.round(box.x + box.width / 2)));
  let left = start;
  let right = start;
  while (left > leftBound && isPart(left - 1)) left -= 1;
  while (right < rightBound && isPart(right + 1)) right += 1;
  return { left, right };
}

// THE PART'S OWN PAINT RUNS ON PAST THE BOX. Each side is judged on three
//     lines across it (at 25, 50 and 75 % of that side) and runs on when two of
//     the three do, so paint along a single row (a divider drawn where the rows
//     meet) never counts. On a line, walk out from RUN_ON_PX + 1 px past the box
//     (a drop shadow or an anti-aliased edge has faded by then) to 3 x RUN_ON_PX:
//     the side runs on when the walk meets the SAME paint as some pixel inside
//     the box along that line (a part drawn as two pieces restarts its gradient
//     where they meet) before it meets the felt. "Same" is below FAINT_FROM,
//     colours no one can tell apart: two paints 7-8 apart are plainly two (a bar
//     a shade off its board, a strip a shade off the column beside it). Left and
//     right, a box narrower than half a column (the tag on a seam or hinge inside
//     a wider part) also runs on when both sides show one paint that stands out
//     from the felt and from the box's own. A neighbour in another colour (a
//     triangle, the bar beside the tray, the frame) is not the part running on.
//     Never a side at the board's outer edge, never past the rows' rims.
//     Re-grade sweep-20261130-r6: all 13 saved builds told a contract line were
//     told it falsely when "the part" was any paint apart from the felt along one
//     row (a divider line, triangle tips meeting at the middle, the bar beside the
//     tray, a felt read wrongly on a board with no triangles) or was read on the
//     middle band away from its box.
function boxRunsOn(args: {
  box: ReaderRect;
  feltAt: (y: number) => number[];
  pitch: number;
  topRim: number;
  bottomRim: number;
  at: AtFn;
  outerLeft: boolean;
  outerRight: boolean;
  boardWidth: number;
  /** "Runs on" counts only on lines where the box's own edge is already in that
   *  paint (ΔE below FAINT_FROM to the felt). A part merely standing BESIDE the
   *  box — the bar next to a point, whose inset-shadow-darkened wood is within
   *  ΔE 3 of the point's gradient-darkened triangle — is not the box's paint
   *  continuing. Only the point path sets this; the bar/tray walk is unchanged. */
  edgePaintsOnly?: boolean;
  /** When set, a matched pixel counts only if this holds for it (points: it
   *  connects to the point's rim through paint — see measurePointMatch). */
  connected?: (x: number, y: number) => boolean;
}): boolean {
  const { box, feltAt, pitch, topRim, bottomRim, at, outerLeft, outerRight, boardWidth, edgePaintsOnly, connected } = args;
  const FAR = 3 * RUN_ON_PX;
  const same = (a: number[], b: number[]): boolean => colourDeltaE(a, b) < FAINT_FROM;
  const standsOut = (colour: number[], y: number): boolean => colourDeltaE(colour, feltAt(y)) >= STANDS_OUT_FROM;
  const inBuffer = (x: number, y: number): boolean => x >= 0 && x < boardWidth && y >= 0;
  const majority = (hits: boolean[]): boolean => hits.filter(Boolean).length >= 2;
  const left = Math.round(box.x);
  const right = Math.round(box.x + box.width - 1);
  const top = Math.round(box.y);
  const bottom = Math.round(box.y + box.height - 1);
  const yFrom = Math.max(top, Math.round(topRim));
  const yTo = Math.min(bottom, Math.round(bottomRim));
  const ys = [0.25, 0.5, 0.75].map((f) => Math.round(yFrom + (yTo - yFrom) * f));
  const xs = [0.25, 0.5, 0.75].map((f) => Math.round(left + (right - left) * f));
  // The box's own paint along a line, each colour once.
  const paletteOf = (pixels: number[][]): number[][] => {
    const seen = new Map<string, number[]>();
    for (const c of pixels) seen.set(c.map((v) => Math.round(v)).join(","), c);
    return [...seen.values()];
  };
  const rowPalette = (y: number): number[][] => {
    const pixels: number[][] = [];
    for (let x = left; x <= right; x++) pixels.push(at(x, y));
    return paletteOf(pixels);
  };
  const columnPalette = (x: number): number[][] => {
    const pixels: number[][] = [];
    for (let y = yFrom; y <= yTo; y++) pixels.push(at(x, y));
    return paletteOf(pixels);
  };
  const walkOut = (inside: number[][], step: (d: number) => [number, number], limit: (y: number) => boolean, edgeAt: [number, number]): boolean => {
    if (edgePaintsOnly && colourDeltaE(at(edgeAt[0], edgeAt[1]), feltAt(edgeAt[1])) < FAINT_FROM) return false;
    for (let d = RUN_ON_PX + 1; d <= FAR; d++) {
      const [x, y] = step(d);
      if (!inBuffer(x, y) || !limit(y)) return false;
      const colour = at(x, y);
      if (!standsOut(colour, y)) return false;
      if (inside.some((own) => same(colour, own))) return !connected || connected(x, y);
    }
    return false;
  };
  const anyRow = (): boolean => true; // left/right walks stay on their own row
  const withinRims = (y: number): boolean => y >= Math.round(topRim) && y <= Math.round(bottomRim);
  const leftHits = ys.map((y) => walkOut(rowPalette(y), (d) => [left - d, y], anyRow, [left + 1, y]));
  const rightHits = ys.map((y) => walkOut(rowPalette(y), (d) => [right + d, y], anyRow, [right - 1, y]));
  const OUT = [3, RUN_ON_PX + 1];
  const sliverHits = ys.map((y) => {
    const outsL = OUT.map((d) => [left - d, y] as [number, number]);
    const outsR = OUT.map((d) => [right + d, y] as [number, number]);
    if (![...outsL, ...outsR].every(([x, yy]) => inBuffer(x, yy))) return false;
    const [lNear, l] = outsL.map(([x, yy]) => at(x, yy));
    const [rNear, r] = outsR.map(([x, yy]) => at(x, yy));
    const own = at(Math.round((left + right) / 2), y);
    return same(l, lNear) && same(r, rNear) && same(l, r) && standsOut(l, y) && standsOut(r, y) && !same(l, own);
  });
  const topHits = xs.map((x) => walkOut(columnPalette(x), (d) => [x, top - d], withinRims, [x, top + 1]));
  const bottomHits = xs.map((x) => walkOut(columnPalette(x), (d) => [x, bottom + d], withinRims, [x, bottom - 1]));
  const sliver = !outerLeft && !outerRight && pitch > 0 && box.width < pitch / 2 && majority(sliverHits);
  const runsLeft = !outerLeft && (majority(leftHits) || sliver);
  const runsRight = !outerRight && (majority(rightHits) || sliver);
  const runsTop = majority(topHits);
  const runsBottom = majority(bottomHits);
  return runsLeft || runsRight || runsTop || runsBottom;
}

/** Whether the tagged box matches the drawn part. Returns null when there is no
 *  box or the part is not drawn (that is F29/F32's business, never this one's).
 *  Compares against the board's band felt, never the local felt-beside: at the
 *  board's edge those samples fall off-board and resolve to the page. */
function measureTagBoxMatch(args: {
  box: ReaderRect | null;
  part: DrawnPart;
  bandFelt: number[];
  bandRows: number[];
  /** The felt at a given row: the median of every point column's edges there. */
  feltAt: (y: number) => number[];
  /** The point columns' pitch (0 when unknown). */
  pitch: number;
  topRim: number;
  bottomRim: number;
  middleLine: number;
  at: AtFn;
  outerLeft: boolean;
  outerRight: boolean;
  boardWidth: number;
  tol?: number;
}): TagBoxMatch | null {
  const { box, part, bandFelt, bandRows, feltAt, pitch, topRim, bottomRim, middleLine, at, outerLeft, outerRight, boardWidth } = args;
  const felt = bandFelt;
  const partColour = part.middleBandColour;
  if (!box || !part.present || !felt || !partColour) return null;
  const tol = args.tol ?? 3;
  // The vertical extent first: the horizontal walk then runs at the paint's own
  // vertical centre, not the board's middle line — a split tray whose lower
  // piece is hidden has no paint on the lower half of the middle line.
  const { line: readLine } = partRows(box, bandRows, middleLine);
  const extent = partVerticalExtent([part.x, part.x + part.width - 1], topRim, bottomRim, readLine, partColour, felt, at);
  const walkY = Math.round((extent.top + extent.bottom) / 2);
  // (a) FILLED BY THE PART: the paint covers the box horizontally.
  const h = partHorizontalExtent(box, walkY, felt, boardWidth, at);
  const filled = h.left <= box.x + tol && h.right >= box.x + box.width - 1 - tol;
  const runsOn = boxRunsOn({ box, feltAt, pitch, topRim, bottomRim, at, outerLeft, outerRight, boardWidth });
  return { filled, runsOn };
}

/**
 * Whether the box TAKES IN A NEIGHBOUR'S TRIANGLE: its left or right quarter
 * holds the pattern "paint, a felt gap, paint" along the row's base — the
 * neighbour's triangle base, the felt between columns, then the point's own
 * base. A single point's own triangle is one contiguous paint run, and a
 * quarter of a normal column shows at most "felt then paint" or "paint then
 * felt", never "paint, gap, paint". The base sits at the row's rim: a top-row
 * triangle has its base at its top edge, a bottom-row one at its bottom edge.
 * A side at the board's outer edge is never scanned: beyond it lies the frame
 * or page, which stands out from the felt exactly as a neighbour's triangle
 * would, and there is no neighbour there.
 */
function pointTakesInNeighbour(args: {
  box: ReaderRect;
  row: "top" | "bottom";
  feltAt: (y: number) => number[];
  at: AtFn;
  outerLeft: boolean; // the box's left edge is the board's outer-left edge
  outerRight: boolean; // …and mirrored
}): boolean {
  const baseRow = args.row === "top" ? Math.round(args.box.y) + 2 : Math.round(args.box.y + args.box.height) - 3;
  const left = Math.round(args.box.x);
  const right = Math.round(args.box.x + args.box.width - 1);
  const quarter = Math.max(1, Math.round(args.box.width / 4));
  const felt = args.feltAt(baseRow);
  const paint = (x: number): boolean => colourDeltaE(args.at(x, baseRow), felt) >= STANDS_OUT_FROM;
  // paint-run, then a felt-run of length >= 2, then another paint-run.
  const twoBases = (from: number, to: number): boolean => {
    let run: "none" | "paint" | "felt" = "none";
    let feltRun = 0;
    let sawPaint = false;
    for (let x = from; x <= to; x++) {
      if (paint(x)) {
        if (run === "felt" && feltRun >= 2 && sawPaint) return true;
        run = "paint";
        sawPaint = true;
        feltRun = 0;
      } else if (run === "paint") {
        run = "felt";
        feltRun = 1;
      } else if (run === "felt") {
        feltRun += 1;
      }
    }
    return false;
  };
  return (!args.outerLeft && twoBases(left, left + quarter)) || (!args.outerRight && twoBases(right - quarter, right));
}

/**
 * The tag-versus-drawn contract for the 24 points, by point number. Each
 * element tagged `point` is measured on its OWN box (never the widened column):
 * `runsOn` names the points whose triangle paint runs on past the tag box (the
 * box is a printed number, half a column, anything narrower than the triangle),
 * `takesIn` names the points whose box is too wide for one column or holds a
 * neighbour's triangle base as well as its own. A box wider than 1.25 columns is
 * a takes-in fault and is never walked for a run-on fault.
 */
function measurePointMatch(args: {
  points: ReaderPoint[];
  drawnPoints: DrawnPoint[];
  pitch: number;
  feltAt: (y: number) => number[];
  topRim: number;
  bottomRim: number;
  at: AtFn;
  outerLeft: (box: ReaderRect) => boolean;
  outerRight: (box: ReaderRect) => boolean;
  boardWidth: number;
  /** The bar's and the off tray's merged tag boxes (null when untagged). */
  partBoxes: (ReaderRect | null)[];
}): { runsOn: number[]; takesIn: number[] } {
  const { points, drawnPoints, pitch, feltAt, topRim, bottomRim, at, outerLeft, outerRight, boardWidth, partBoxes } = args;
  const runsOn: number[] = [];
  const takesIn: number[] = [];
  // A point is judged only where its own triangle is what the box holds.
  // (1) Not where the bar or the off tray is drawn over its column: that paint is
  //     the part's, not the triangle's, and a part over the points is F29/F32's
  //     to tell (re-grade r8 preview, 2026-11-30: sel-340e21a6ec08fefd's tray over
  //     points 23/24/2/1 and sel-bd47f86ee82c328e's bar over 18/19/7/6 were told
  //     "the triangles … run on past their tagged elements").
  // (2) Not where the column shows no triangle (see showsTriangle): that is F30's /
  //     the render check's to tell (sel-fcd1b5977cff3b8f draws no triangles, half
  //     its columns under the side panel; every point was told "runs on").
  // (3) Not where another element is drawn over the point (ReaderPoint.covered):
  //     its paint is not the triangle's (re-grade r8: sel-c43f39c54f30c7b0's
  //     Double/Undo/End Turn buttons over points 12/11/10 were told "the triangles
  //     … run on past their tagged elements"). A covered point is the click
  //     checks' to tell.
  const overlapsPart = (box: ReaderRect): boolean =>
    partBoxes.some((part) => {
      if (!part) return false;
      const w = Math.min(box.x + box.width, part.x + part.width) - Math.max(box.x, part.x);
      const h = Math.min(box.y + box.height, part.y + part.height) - Math.max(box.y, part.y);
      return w > RUN_ON_PX && h > RUN_ON_PX;
    });
  // A triangle drawn at or beside the box: some vertical line, within half a
  // column of the box, along which a shape stands apart from the column edges
  // either side of it (half a column away, the same background on both sides)
  // on all but one row from 15 % to 60 %
  // of the way from the rim toward the middle — one shape narrowing toward its
  // tip. A uniform board, or a side panel's buttons and gaps, show none. The line
  // is searched, not taken at the box's centre: a tag on half a column is off
  // its triangle's centre line, and that is the fault this contract tells.
  const showsTriangle = (box: ReaderRect, region: ReaderRect, row: "top" | "bottom"): boolean => {
    const half = Math.max(2, Math.round((pitch > 0 ? pitch : box.width) * 0.45));
    const ys: number[] = [];
    for (let f = 0.15; f <= 0.6001; f += 0.05) {
      ys.push(row === "top" ? Math.round(region.y + region.height * f) : Math.round(region.y + region.height * (1 - f)));
    }
    const from = Math.round(box.x - half);
    const to = Math.round(box.x + box.width + half);
    for (let x = from; x <= to; x += 2) {
      let apart = 0;
      for (const y of ys) {
        const left = at(x - half, y);
        const right = at(x + half, y);
        const centre = at(x, y);
        // The same background either side (a board's edge or a panel beside it is
        // not a triangle), and the line apart from both.
        if (
          colourDeltaE(left, right) < STANDS_OUT_FROM &&
          colourDeltaE(centre, left) >= STANDS_OUT_FROM &&
          colourDeltaE(centre, right) >= STANDS_OUT_FROM
        ) apart += 1;
      }
      if (apart >= ys.length - 1) return true;
    }
    return false;
  };
  // A triangle widens toward its base, so any pixel of it connects to the point's
  // rim through paint: walking from the pixel to the rim along its own column of
  // pixels, the paint stands out from the felt the whole way (two stray pixels
  // forgiven). A button or a panel drawn across the middle of a column does not:
  // between it and the rim lies felt (re-grade r9, sel-c43f39c54f30c7b0: the
  // Double/Undo/End Turn buttons over points 12/11/10, under transparent point
  // click areas the page's hit test sees on top).
  const reachesRim = (x: number, y: number, row: "top" | "bottom", region: ReaderRect): boolean => {
    const rim = row === "top" ? Math.round(region.y) : Math.round(region.y + region.height - 1);
    const step = rim < y ? -1 : 1;
    let gaps = 0;
    for (let yy = y; step < 0 ? yy >= rim : yy <= rim; yy += step) {
      if (colourDeltaE(at(x, yy), feltAt(yy)) < STANDS_OUT_FROM) gaps += 1;
      if (gaps > 2) return false;
    }
    return true;
  };
  points.forEach((point, i) => {
    const box: ReaderRect = { x: point.x, y: point.y, width: point.width, height: point.height };
    if (point.covered || overlapsPart(box) || !showsTriangle(box, drawnPoints[i].region, drawnPoints[i].row)) return;
    const wide = pitch > 0 && box.width > 1.25 * pitch;
    if (wide) {
      // A too-wide box is a takes-in fault; the run-on walk would read the
      // neighbour's paint as the point's own and lie.
      takesIn.push(point.num);
    } else {
      const { region } = drawnPoints[i];
      if (
        boxRunsOn({
          box, feltAt, pitch,
          topRim: region.y,
          bottomRim: region.y + region.height,
          at,
          outerLeft: outerLeft(box),
          outerRight: outerRight(box),
          boardWidth,
          edgePaintsOnly: true,
          connected: (x, y) => reachesRim(x, y, drawnPoints[i].row, region),
        })
      ) {
        runsOn.push(point.num);
      }
      if (
        pointTakesInNeighbour({
          box,
          row: drawnPoints[i].row,
          feltAt,
          at,
          outerLeft: outerLeft(box),
          outerRight: outerRight(box),
        })
      ) takesIn.push(point.num);
    }
  });
  return { runsOn, takesIn };
}

/** Read the drawn board from the picture. Pure: no DOM, no browser, no globals. */
export function measureDrawnBoard(input: BoardReaderInput): DrawnBoard {
  const { width, height, data, boardArea, points } = input;
  if (points.length < 2 || width < 1 || height < 1) {
    return {
      boardArea,
      points: [],
      middleLine: 0,
      middleBand: { x: boardArea.x, y: boardArea.y, width: 0, height: 0 },
      feltMedians: [],
      bar: undrawnPart(),
      tray: undrawnPart(),
      barMatch: null,
      trayMatch: null,
      pointMatch: null,
    };
  }

  // The whole algorithm reads pixels through this one sampler: round to the
  // nearest buffer pixel and clamp, so a sample just past an edge reads the
  // edge's pixel rather than nothing.
  const at: AtFn = (x: number, y: number): number[] => {
    const px = Math.min(width - 1, Math.max(0, Math.round(x)));
    const py = Math.min(height - 1, Math.max(0, Math.round(y)));
    const offset = (py * width + px) * 4;
    return [data[offset], data[offset + 1], data[offset + 2]];
  };

  // The two rows: the points highest on the picture and the rest. The rims are
  // what the rows are drawn between; the middle line is halfway.
  const byCentre = [...points].sort((a, b) => a.y + a.height / 2 - (b.y + b.height / 2));
  const topCount = Math.ceil(points.length / 2);
  const top = byCentre.slice(0, topCount);
  const bottom = byCentre.slice(topCount);
  const topRim = Math.min(...top.map((point) => point.y));
  const bottomRim = Math.max(...bottom.map((point) => point.y + point.height));
  const middleLine = (topRim + bottomRim) / 2;
  const rowsSpan = bottomRim - topRim;

  // The column pitch: the median gap between neighbouring points' centres,
  // within each row. It is the width a point's column is assumed to fill when
  // the tag's own box is suspiciously narrow.
  const gaps: number[] = [];
  for (const row of [top, bottom]) {
    const centres = row.map((point) => point.x + point.width / 2).sort((a, b) => a - b);
    for (let i = 1; i < centres.length; i++) {
      const gap = centres[i] - centres[i - 1];
      if (gap > 0) gaps.push(gap);
    }
  }
  const pitch = median(gaps);

  // The middle band: a thin strip of rows across the middle line, where the
  // triangles have narrowed away and the felt shows. Every integer row inside
  // the band's bounds is sampled; a band that holds no integer row falls back to
  // the one row nearest the middle line.
  const bandHalf = Math.max(2, Math.round(rowsSpan * 0.04));
  let bandTop = Math.ceil(Math.max(boardArea.y, middleLine - bandHalf));
  let bandBottom = Math.floor(Math.min(boardArea.y + boardArea.height, middleLine + bandHalf));
  let bandRows: number[];
  if (bandBottom < bandTop) {
    bandTop = Math.round(middleLine);
    bandBottom = bandTop;
    bandRows = [bandTop];
  } else {
    bandRows = [];
    for (let y = bandTop; y <= bandBottom; y++) bandRows.push(y);
  }

  // Each point's column x-range, widened to the column pitch when the tag's own
  // box is narrower than half of it. Computed once so the measurement region and
  // the felt read below agree on the same column.
  const columnOf = (point: ReaderPoint): [number, number] => {
    const centreX = point.x + point.width / 2;
    if (pitch > 0 && point.width < pitch / 2) return [centreX - pitch / 2, centreX + pitch / 2];
    return [point.x, point.x + point.width];
  };

  // Each point's column and measurement region. The region is the column's
  // x-range over its own row's rim-to-middle depth.
  const drawnPoints: DrawnPoint[] = points.map((point) => {
    const [x0, x1] = columnOf(point);
    const row: "top" | "bottom" = point.y + point.height / 2 < middleLine ? "top" : "bottom";
    const rimTop = row === "top" ? topRim : middleLine;
    const rimBottom = row === "top" ? middleLine : bottomRim;
    return {
      num: point.num,
      row,
      column: { x: x0, y: point.y, width: x1 - x0, height: point.height },
      region: { x: x0, y: rimTop, width: x1 - x0, height: Math.max(0, rimBottom - rimTop) },
    };
  });

  // The felt, per half, at each COLUMN's edges on the middle band — 2 px in from
  // the left edge and 3 px in from the right (the grader's inset convention).
  // Never the centre: a triangle whose apex sits on the middle line (height
  // 100%, apex at the middle) paints the centre with its own colour, while its
  // edges are felt. A half with no points of its own borrows the other's; only
  // an empty board reads black.
  const leftSamples: number[][] = [];
  const rightSamples: number[][] = [];
  for (const point of points) {
    const [x0, x1] = columnOf(point);
    const sample = medianColour(bandRows.flatMap((y) => [at(x0 + 2, y), at(x1 - 3, y)]));
    (LEFT_HALF.has(point.num) ? leftSamples : rightSamples).push(sample);
  }
  let leftFelt = medianColour(leftSamples);
  let rightFelt = medianColour(rightSamples);
  if (leftSamples.length === 0) leftFelt = rightFelt;
  if (rightSamples.length === 0) rightFelt = leftFelt;
  const feltMedians = [leftFelt, rightFelt];
  const bandFelt = medianColour(feltMedians);
  // The felt at any row, for the contract's run-on test: the median of every
  // point column's edges at that row (where the triangles have narrowed away),
  // the band's felt when no point is tagged. Cached per row.
  const feltRows = new Map<number, number[]>();
  const feltAt = (y: number): number[] => {
    const row = Math.round(y);
    let colour = feltRows.get(row);
    if (!colour) {
      const samples = points.flatMap((point) => {
        const [x0, x1] = columnOf(point);
        return [at(x0 + 2, row), at(x1 - 3, row)];
      });
      colour = samples.length ? medianColour(samples) : bandFelt;
      feltRows.set(row, colour);
    }
    return colour;
  };

  const barBox = mergeBarTags(input.barTags);
  const trayBox = mergeTrayTags(input.trayTags);
  const bar = measurePart(barBox, bandRows, bandFelt, topRim, bottomRim, middleLine, at);
  const tray = measurePart(trayBox, bandRows, bandFelt, topRim, bottomRim, middleLine, at);

  // A box side that sits at the board's outer edge faces the page or frame,
  // which may share the part's own colour (a real build's frame did), so its
  // colour continuing there is not "running on past the box". The outer side
  // is the one past the points: the tray's far end, and a bar moved to the
  // board's edge.
  const ptsLeft = Math.min(...points.map((p) => p.x));
  const ptsRight = Math.max(...points.map((p) => p.x + p.width));
  const outerLeft = (box: ReaderRect) => box.x <= ptsLeft + 3;
  const outerRight = (box: ReaderRect) => box.x + box.width >= ptsRight - 3;

  const barMatch = measureTagBoxMatch({
    box: barBox,
    part: bar,
    bandFelt,
    bandRows,
    feltAt,
    pitch,
    topRim, bottomRim, middleLine, at,
    outerLeft: !!barBox && outerLeft(barBox),
    outerRight: !!barBox && outerRight(barBox),
    boardWidth: width,
  });
  const trayMatch = measureTagBoxMatch({
    box: trayBox,
    part: tray,
    bandFelt,
    bandRows,
    feltAt,
    pitch,
    topRim, bottomRim, middleLine, at,
    outerLeft: !!trayBox && outerLeft(trayBox),
    outerRight: !!trayBox && outerRight(trayBox),
    boardWidth: width,
  });

  const pointMatch = measurePointMatch({ points, drawnPoints, pitch, feltAt, topRim, bottomRim, at, outerLeft, outerRight, boardWidth: width, partBoxes: [barBox, trayBox] });

  return {
    boardArea,
    points: drawnPoints,
    middleLine,
    middleBand: { x: boardArea.x, y: bandTop, width: boardArea.width, height: Math.max(0, bandBottom - bandTop) },
    feltMedians,
    bar,
    barMatch,
    tray,
    trayMatch,
    pointMatch,
  };
}
