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

/**
 * Width, in pixels, under which a painted run is "nothing but a narrow strip" — a
 * border, seam or label ON a part, never the part on its own. Measured basis: the
 * real build's off tray carries a 2 px `border-left` (`#4a4a66`, read from the
 * saved build's screenshot) at its inner edge, and walking left from the board's
 * edge meets that line's inner edge first, collapsing the whole tray run to the
 * 2 px line. "A few px" covers a 2–4 px border/seam/label, so this is 2× the
 * measured 2 px border, with margin.
 */
const NARROW_STRIP_WIDTH = 4;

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
 * Whether column `x` is a TRIANGLE TIP: the 1-px anti-aliased apex of a point's
 * triangle where the triangle reaches the middle band (a board whose triangles
 * run all the way to the middle line). It reads as a sharp step, but it is a
 * SPIKE — on a detection row its colour differs from BOTH neighbours while the
 * neighbours themselves agree (the felt around it) — and it sits DEEP INSIDE a
 * point's column, not at a part's boundary. A part's own edge is a solid
 * boundary: the colour does not change back one column later, so the neighbours
 * across it differ and it never matches this.
 */
function isTriangleTip(x: number, detectRows: number[], columnRanges: [number, number][], at: AtFn): boolean {
  const deepInside = columnRanges.some(([c0, c1]) => x > c0 + 3 && x < c1 - 3);
  if (!deepInside) return false;
  return detectRows.some(
    (y) =>
      colourDeltaE(at(x, y), at(x - 1, y)) >= FAINT_FROM &&
      colourDeltaE(at(x, y), at(x + 1, y)) >= FAINT_FROM &&
      colourDeltaE(at(x - 1, y), at(x + 1, y)) < FAINT_FROM,
  );
}

/**
 * Whether the sharp step at `x` in direction `dir` belongs to a triangle tip
 * rather than to a part's boundary. `isStep` samples 1 to 3 columns BACK along
 * the walk, so a 1-px apex (see `isTriangleTip`) casts a step not only at its own
 * column but also on the up-to-three columns AFTER it, where the sample that
 * differs is the apex. The step is the tip's when `x` IS the apex, or when EVERY
 * look-back column that differs from `x` is an apex. A part's own boundary
 * differs from the felt immediately before it — which is never an apex — so a
 * solid edge is always kept.
 */
function isTipStep(
  x: number,
  dir: 1 | -1,
  detectRows: number[],
  columnRanges: [number, number][],
  at: AtFn,
): boolean {
  if (isTriangleTip(x, detectRows, columnRanges, at)) return true;
  const differing = [1, 2, 3].filter((k) =>
    detectRows.some((y) => colourDeltaE(at(x, y), at(x - dir * k, y)) >= FAINT_FROM),
  );
  return differing.length > 0 && differing.every((k) => isTriangleTip(x - dir * k, detectRows, columnRanges, at));
}

/**
 * Walk integer columns from just inside `from` toward `to`, in direction `dir`,
 * and return the first column carrying a sharp step (see `isStep`) that is not a
 * triangle's anti-aliased tip (see `isTipStep`), or null when the whole walk is
 * smooth or every step it meets is such a tip. The tip skip is what lets a walk
 * cross a point column without mistaking the triangle's apex for a part's edge,
 * while still finding a part painted over that column.
 */
function walkToStep(
  from: number,
  to: number,
  dir: 1 | -1,
  detectRows: number[],
  columnRanges: [number, number][],
  at: AtFn,
): number | null {
  const start = dir > 0 ? Math.floor(from) + 1 : Math.ceil(from) - 1;
  const stop = dir > 0 ? Math.floor(to) : Math.ceil(to);
  for (let x = start; dir > 0 ? x <= stop : x >= stop; x += dir) {
    if (!isStep(x, dir, detectRows, at)) continue;
    if (isTipStep(x, dir, detectRows, columnRanges, at)) continue;
    return x;
  }
  return null;
}

/**
 * Whether the run overlaps the tag by at least half of the narrower of the two:
 * the tag locates the part, so a step found far outside it (a frame line, a
 * neighbouring part) is not this part's evidence.
 */
function overlapsHalf(run: [number, number], tagFrom: number, tagTo: number): boolean {
  const overlap = Math.min(run[1], tagTo) - Math.max(run[0], tagFrom) + 1;
  const runWidth = run[1] - run[0] + 1;
  const tagWidth = tagTo - tagFrom + 1;
  return overlap >= 0.5 * Math.min(runWidth, tagWidth);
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
 * Read one bar or tray from the picture. The tags say where to look; the part
 * is whatever painted stretch lies in the window the tag marks. The run's colour
 * on the middle band is compared with the felt beside it, and its own edge is
 * checked.
 *
 * The part is found WHEREVER ITS TAG POINTS, never walked to from an expected
 * position: a build may paint the bar at the board's edge or the tray over a
 * point column, and an anchored walk would then report it undrawn.
 */
function measurePart(
  tags: ReaderRect[],
  bandRows: number[],
  bandFelt: number[],
  topRim: number,
  bottomRim: number,
  middleLine: number,
  pitch: number,
  boardArea: ReaderRect,
  columnRanges: [number, number][],
  at: AtFn,
): DrawnPart {
  if (tags.length === 0) return undrawnPart();
  const tagFrom = Math.min(...tags.map((tag) => tag.x));
  const tagTo = Math.max(...tags.map((tag) => tag.x + tag.width));

  // The scan window is the tag range widened by ONE column pitch on each side —
  // a tag can sit on the part's seam or on a narrow label, so its painted edges
  // lie up to a column away — clamped to the board's columns, which run
  // [x, x + width - 1] inclusive.
  const boardFirst = Math.round(boardArea.x);
  const boardLast = Math.round(boardArea.x + boardArea.width - 1);
  const scanFrom = Math.max(boardFirst, Math.round(tagFrom - pitch));
  const scanTo = Math.min(boardLast, Math.round(tagTo + pitch));
  if (scanTo < scanFrom) return undrawnPart();

  // Detection looks at a NARROW band around the middle line, not the full felt
  // band. At the band's outer rows a triangle tip that reaches the middle (F70's
  // tooclose board) is still wide enough to read apart from the felt, and the
  // run would then swallow the point columns and run into the bar; on the middle
  // line itself the bar is full-width and a triangle is about a pixel. Colour
  // sampling and feltBeside below still use the full band — they keep only apart
  // pixels and only felt-like columns respectively.
  const middleRow = Math.round(middleLine);
  const detectRows = [middleRow - 1, middleRow, middleRow + 1];

  // The part is found by its EDGE, not by distance from one global felt colour:
  // the felt shades top to bottom and darkens toward the board's edges (an inset
  // shadow), so an undrawn area near an edge can sit FAINT_FROM or more from the
  // band's felt and would read as paint. A painted part has a sharp step at its
  // boundary (a colour change of FAINT_FROM or more within 3 px); a gradient does
  // not.
  //
  // So the part is the painted stretch bounded by a sharp step on BOTH sides, or
  // by a step on one side and the board's edge on the other: take the leftmost
  // step walking right across the window and the rightmost step walking left.
  // No step anywhere (empty felt, or a shadow/vignette gradient) is nothing
  // painted. A triangle's 1-px apex on the middle band reads as a step too, so
  // the walk skips those tips (see `isTipStep`) rather than stopping at one.
  const leftStep = walkToStep(scanFrom - 1, scanTo, 1, detectRows, columnRanges, at);
  const rightStep = walkToStep(scanTo + 1, scanFrom, -1, detectRows, columnRanges, at);
  if (leftStep === null && rightStep === null) return undrawnPart();
  const left = leftStep ?? boardFirst;
  const right = rightStep ?? boardLast;
  if (right < left) return undrawnPart();
  const run: [number, number] = [left, right];
  // RULING 4: a run that is nothing but a narrow strip is not the part on its
  // own — it is a border, seam or label ON the part. The real build's tray has a
  // 2 px inner border, and walking left from the board's edge meets the fill→line
  // step first, so the whole tray would be told "2 px wide". Merge such a strip
  // into the adjacent painted stretch: grow from `right` rightward and from
  // `left` leftward, column by column, while the next column is apart from the
  // felt (ΔE ≥ FAINT_FROM), stopping at felt or at the board's edge. A run wider
  // than N is left exactly as found.
  if (run[1] - run[0] + 1 <= NARROW_STRIP_WIDTH) {
    const apart = (x: number): boolean =>
      colourDeltaE(columnColour(x, bandRows, at), bandFelt) >= FAINT_FROM;
    while (run[1] < boardLast && apart(run[1] + 1)) run[1] += 1;
    while (run[0] > boardFirst && apart(run[0] - 1)) run[0] -= 1;
  }
  if (!overlapsHalf(run, tagFrom, tagTo)) return undrawnPart();

  // The part's colour comes from the run's INTERIOR, at 25%, 50% and 75% of its
  // width: the edges may be a border of another colour (a 2 px outline around a
  // dark fill), and a colour taken from the border would make the fill read as
  // "not part" in heightCoverage. It also comes only from band pixels that are
  // actually APART from the felt, not from every band row: a part that fills
  // only part of the band would otherwise take its felt rows in with it. All
  // collected pixels are the fallback when none is apart.
  const span = run[1] - run[0];
  const bandPixels = bandRows.flatMap((y) => [
    at(run[0] + span * 0.25, y),
    at(run[0] + span * 0.5, y),
    at(run[0] + span * 0.75, y),
  ]);
  const apartPixels = bandPixels.filter((colour) => colourDeltaE(colour, bandFelt) >= FAINT_FROM);
  const colour = medianColour(apartPixels.length ? apartPixels : bandPixels);
  const felt = feltBeside(run, bandRows, bandFelt, at);
  const edge = runHasEdge(run, topRim, bottomRim, felt, at);
  const deltaE = colourDeltaE(colour, felt);
  const classification: PartClassification =
    deltaE >= STANDS_OUT_FROM || edge ? "drawn" : deltaE >= FAINT_FROM ? "faint" : "undrawn";

  return {
    present: true,
    x: run[0],
    width: run[1] - run[0] + 1,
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

/** Whether the tagged box matches the drawn part. Returns null when there is no
 *  box or the part is not drawn (that is F29/F32's business, never this one's). */
function measureTagBoxMatch(args: {
  box: ReaderRect | null;
  part: DrawnPart;
  topRim: number;
  bottomRim: number;
  middleLine: number;
  at: AtFn;
  outerLeft: boolean;
  outerRight: boolean;
  tol?: number;
}): TagBoxMatch | null {
  const { box, part, topRim, bottomRim, middleLine, at, outerLeft, outerRight } = args;
  const felt = part.feltBeside;
  const partColour = part.middleBandColour;
  if (!box || !part.present || !felt || !partColour) return null;
  const tol = args.tol ?? 3;
  // (a) FILLED BY THE PART: the part covers the box horizontally.
  const filled = part.x <= box.x + tol && part.x + part.width >= box.x + box.width - tol;
  // (b) COLOUR DOES NOT RUN ON PAST THE BOX: not past left/right (skip a side
  //     that sits at the board's outer edge, past the points) and not past top/bottom.
  const runsLeft = !outerLeft && part.x < box.x - tol;
  const runsRight = !outerRight && part.x + part.width > box.x + box.width + tol;
  const extent = partVerticalExtent([part.x, part.x + part.width - 1], topRim, bottomRim, middleLine, partColour, felt, at);
  const runsTop = extent.top < box.y - tol;
  const runsBottom = extent.bottom > box.y + box.height + tol;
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
  // Every point's column x-range, shared by the region, felt read and tip check.
  const columnRanges: [number, number][] = points.map((point) => columnOf(point));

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

  const bar = measurePart(input.barTags, bandRows, bandFelt, topRim, bottomRim, middleLine, pitch, boardArea, columnRanges, at);
  const tray = measurePart(input.trayTags, bandRows, bandFelt, topRim, bottomRim, middleLine, pitch, boardArea, columnRanges, at);

  // A box side that sits at the board's outer edge faces the page or frame,
  // which may share the part's own colour (a real build's frame did), so its
  // colour continuing there is not "running on past the box". The outer side
  // is the one past the points: the tray's far end, and a bar moved to the
  // board's edge.
  const ptsLeft = Math.min(...points.map((p) => p.x));
  const ptsRight = Math.max(...points.map((p) => p.x + p.width));
  const barBox = mergeBarTags(input.barTags);
  const trayBox = mergeTrayTags(input.trayTags);
  const outerLeft = (box: ReaderRect) => box.x <= ptsLeft + 3;
  const outerRight = (box: ReaderRect) => box.x + box.width >= ptsRight - 3;

  const barMatch = measureTagBoxMatch({
    box: barBox,
    part: bar,
    topRim, bottomRim, middleLine, at,
    outerLeft: !!barBox && outerLeft(barBox),
    outerRight: !!barBox && outerRight(barBox),
  });
  const trayMatch = measureTagBoxMatch({
    box: trayBox,
    part: tray,
    topRim, bottomRim, middleLine, at,
    outerLeft: !!trayBox && outerLeft(trayBox),
    outerRight: !!trayBox && outerRight(trayBox),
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
