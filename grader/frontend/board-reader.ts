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

  // The part's colour comes from the box's INTERIOR, at 25%, 50% and 75% of its
  // width: the edges may be a border of another colour, and a colour taken from
  // the border would make the fill read as "not part" in heightCoverage. It also
  // comes only from band pixels that are actually APART from the felt, not from
  // every band row: a part that fills only part of the band would otherwise take
  // its felt rows in with it. All collected pixels are the fallback when none is
  // apart.
  const bandPixels = bandRows.flatMap((y) => [
    at(box.x + box.width * 0.25, y),
    at(box.x + box.width * 0.5, y),
    at(box.x + box.width * 0.75, y),
  ]);
  const apartPixels = bandPixels.filter((colour) => colourDeltaE(colour, bandFelt) >= FAINT_FROM);
  const colour = medianColour(apartPixels.length ? apartPixels : bandPixels);
  const felt = feltBeside(run, bandRows, bandFelt, at);
  const edge = runHasEdge(run, topRim, bottomRim, felt, at);
  const deltaE = colourDeltaE(colour, felt);
  // A flat faint part has a sharp step at the box's boundary; a gradient shadow
  // (smooth, no step) does not. Detection looks at a narrow band around the
  // middle line, where the part is full-width and the felt beside is flat.
  const middleRow = Math.round(middleLine);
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
    heightCoverage: heightCoverage(run, topRim, bottomRim, middleLine, colour, felt, at),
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
  apartFrom: number = FAINT_FROM,
): { left: number; right: number } {
  const yy = Math.round(y);
  const isPart = (x: number): boolean => colourDeltaE(at(x, yy), felt) >= apartFrom;
  const leftBound = 0;
  const rightBound = Math.max(0, boardWidth - 1);
  const start = Math.min(rightBound, Math.max(leftBound, Math.round(box.x + box.width / 2)));
  let left = start;
  let right = start;
  while (left > leftBound && isPart(left - 1)) left -= 1;
  while (right < rightBound && isPart(right + 1)) right += 1;
  return { left, right };
}

/** Whether the tagged box matches the drawn part. Returns null when there is no
 *  box or the part is not drawn (that is F29/F32's business, never this one's).
 *  Compares against the board's band felt, never the local felt-beside: at the
 *  board's edge those samples fall off-board and resolve to the page. */
function measureTagBoxMatch(args: {
  box: ReaderRect | null;
  part: DrawnPart;
  bandFelt: number[];
  topRim: number;
  bottomRim: number;
  middleLine: number;
  at: AtFn;
  outerLeft: boolean;
  outerRight: boolean;
  boardWidth: number;
  tol?: number;
}): TagBoxMatch | null {
  const { box, part, bandFelt, topRim, bottomRim, middleLine, at, outerLeft, outerRight, boardWidth } = args;
  const felt = bandFelt;
  const partColour = part.middleBandColour;
  if (!box || !part.present || !felt || !partColour) return null;
  const tol = args.tol ?? 3;
  // The vertical extent first: the horizontal walk then runs at the paint's own
  // vertical centre, not the board's middle line — a split tray whose lower
  // piece is hidden has no paint on the lower half of the middle line.
  const extent = partVerticalExtent([part.x, part.x + part.width - 1], topRim, bottomRim, middleLine, partColour, felt, at);
  const walkY = Math.round((extent.top + extent.bottom) / 2);
  // (a) FILLED BY THE PART: the paint covers the box horizontally.
  const h = partHorizontalExtent(box, walkY, felt, boardWidth, at);
  const filled = h.left <= box.x + tol && h.right >= box.x + box.width - 1 - tol;
  // (b) COLOUR DOES NOT RUN ON PAST THE BOX: not past left/right (skip a side
  //     that sits at the board's outer edge, past the points) and not past top/bottom.
  //     "Runs on" is paint that stands out from the felt (STANDS_OUT_FROM, not
  //     the faint FAINT_FROM) for more than RUN_ON_PX past the box: a drop
  //     shadow or anti-aliased edge fades out within a few pixels (saved build
  //     sel-9c163ce7b29d3080's tray, told "the colour runs on past" of its own
  //     box-shadow, 2026-11-30), while a part drawn past its tag runs on for a
  //     seam's or a label's whole bar or tray.
  const run = partHorizontalExtent(box, walkY, felt, boardWidth, at, STANDS_OUT_FROM);
  const runsLeft = !outerLeft && run.left < box.x - RUN_ON_PX;
  const runsRight = !outerRight && run.right > box.x + box.width - 1 + RUN_ON_PX;
  const runsTop = extent.top < box.y - RUN_ON_PX;
  const runsBottom = extent.bottom > box.y + box.height + RUN_ON_PX;
  return { filled, runsOn: runsLeft || runsRight || runsTop || runsBottom };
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
    topRim, bottomRim, middleLine, at,
    outerLeft: !!barBox && outerLeft(barBox),
    outerRight: !!barBox && outerRight(barBox),
    boardWidth: width,
  });
  const trayMatch = measureTagBoxMatch({
    box: trayBox,
    part: tray,
    bandFelt,
    topRim, bottomRim, middleLine, at,
    outerLeft: !!trayBox && outerLeft(trayBox),
    outerRight: !!trayBox && outerRight(trayBox),
    boardWidth: width,
  });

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
  };
}
