// THE INK FINDER AND THE THREE-WAY CHECK ARE PINNED, NOT RE-DERIVED.
//
// `findCheckerBlobs` and `compareCheckerInk` (frontend/board-reader.ts) are pure
// maths over an RGBA buffer and a seeded state: no DOM, no browser. These tests
// are their proof on synthetic pictures and hand-built objects. Each case pins
// one threshold or verdict that must not silently rot:
//
//   - the classifier keeps pale (white) and dark (black) paint and nothing else:
//     felt green, wood, the brown tray, the badge gold and the hint green are
//     all background;
//   - a checker's size gate is 0.18..0.80 of a point column's width;
//   - a centre's region is the bar, the tray or the point whose box holds it;
//   - the three-way verdict tells a clean board from extra ink, a missing piece,
//     a merged pair, a wrong colour and a seven-or-more stack's count badge;
//   - an empty input finds nothing.
//
// Coordinates are buffer pixels; alpha is written but ignored by the finder.
import { describe, expect, it } from "vitest";

import {
  compareCheckerInk,
  findCheckerBlobs,
  type CheckerBadge,
  type CheckerCompareVerdict,
  type CheckerDeclaration,
  type CheckerInkInput,
  type DrawnChecker,
  type ReaderPoint,
  type ReaderRect,
} from "../frontend/board-reader.ts";

// ─────────────────────────────────────────────────────────────────────────────
// THE SYNTHETIC PICTURE
// ─────────────────────────────────────────────────────────────────────────────

const WIDTH = 320;
const HEIGHT = 120;

/** The classifier's pinned paints (the golden's measured colours at dpr 1). */
const FELT = [18, 78, 53];
const WOOD = [92, 58, 28];
const TRAY_BROWN = [34, 21, 11];
const PALE = [245, 247, 249];
const DARK = [43, 49, 58];
const GOLD = [253, 208, 121];
const GREEN_HINT = [144, 238, 144];

/** A point box's width; the finder's size gate is 0.18..0.80 of this. */
const POINT_WIDTH = 20;
const POINT_HEIGHT = 40;

/** The bar's and the off tray's merged boxes, in buffer px. */
const BAR: ReaderRect = { x: 150, y: 10, width: 20, height: 100 };
const TRAY: ReaderRect = { x: 292, y: 10, width: 16, height: 100 };

/** The six tagged points: 13/14/15 across the top, 1/2/3 beneath them. */
function makePoints(): ReaderPoint[] {
  return [
    { num: 13, x: 30, y: 10, width: POINT_WIDTH, height: POINT_HEIGHT },
    { num: 14, x: 70, y: 10, width: POINT_WIDTH, height: POINT_HEIGHT },
    { num: 15, x: 110, y: 10, width: POINT_WIDTH, height: POINT_HEIGHT },
    { num: 1, x: 30, y: 70, width: POINT_WIDTH, height: POINT_HEIGHT },
    { num: 2, x: 70, y: 70, width: POINT_WIDTH, height: POINT_HEIGHT },
    { num: 3, x: 110, y: 70, width: POINT_WIDTH, height: POINT_HEIGHT },
  ];
}

/** Paint one buffer pixel, ignoring writes that fall off the picture. */
function putPixel(
  data: Uint8ClampedArray,
  width: number,
  height: number,
  x: number,
  y: number,
  colour: number[],
): void {
  if (x < 0 || y < 0 || x >= width || y >= height) return;
  const offset = (y * width + x) * 4;
  data[offset] = colour[0];
  data[offset + 1] = colour[1];
  data[offset + 2] = colour[2];
  data[offset + 3] = 255;
}

/** Paint an axis-aligned rectangle, clipped to the buffer. */
function fillRect(
  data: Uint8ClampedArray,
  width: number,
  height: number,
  x: number,
  y: number,
  w: number,
  h: number,
  colour: number[],
): void {
  for (let py = y; py < y + h; py++) {
    for (let px = x; px < x + w; px++) putPixel(data, width, height, px, py, colour);
  }
}

/** A filled disc: every pixel whose centre is within `r` px of (cx, cy). */
function fillDisc(
  data: Uint8ClampedArray,
  width: number,
  height: number,
  cx: number,
  cy: number,
  r: number,
  colour: number[],
): void {
  for (let y = cy - r; y <= cy + r; y++) {
    for (let x = cx - r; x <= cx + r; x++) {
      const dx = x - cx;
      const dy = y - cy;
      if (dx * dx + dy * dy <= r * r) putPixel(data, width, height, x, y, colour);
    }
  }
}

/** A felt board with the wood bar and the brown off tray painted on it. */
function makeBoard(): CheckerInkInput {
  const data = new Uint8ClampedArray(WIDTH * HEIGHT * 4);
  for (let y = 0; y < HEIGHT; y++) {
    for (let x = 0; x < WIDTH; x++) putPixel(data, WIDTH, HEIGHT, x, y, FELT);
  }
  fillRect(data, WIDTH, HEIGHT, BAR.x, BAR.y, BAR.width, BAR.height, WOOD);
  fillRect(data, WIDTH, HEIGHT, TRAY.x, TRAY.y, TRAY.width, TRAY.height, TRAY_BROWN);
  return { width: WIDTH, height: HEIGHT, data, points: makePoints(), bar: BAR, tray: TRAY };
}

/** A centre or radius the finder reports must sit within 1.5 buffer px. */
function expectNear(actual: number, expected: number): void {
  expect(Math.abs(actual - expected)).toBeLessThanOrEqual(1.5);
}

// ─────────────────────────────────────────────────────────────────────────────
// 1. THE FINDER: CLASSIFIER, REGION AND SIZE GATE
// ─────────────────────────────────────────────────────────────────────────────

describe("findCheckerBlobs — synthetic picture", () => {
  it("classifies pale on a point, dark on the bar and dark in the tray", () => {
    const board = makeBoard();
    fillDisc(board.data, board.width, board.height, 40, 30, 8, PALE); // point 13
    fillDisc(board.data, board.width, board.height, 160, 60, 8, DARK); // bar
    fillDisc(board.data, board.width, board.height, 300, 60, 8, DARK); // tray

    const found = findCheckerBlobs(board);
    expect(found).toHaveLength(3);

    const pale = found.filter((checker) => checker.colour === "pale");
    expect(pale).toHaveLength(1);
    expect(pale[0].region).toEqual({ kind: "point", num: 13 });
    expectNear(pale[0].centerX, 40);
    expectNear(pale[0].centerY, 30);
    expectNear(pale[0].radius, 8);

    const dark = found.filter((checker) => checker.colour === "dark");
    expect(dark).toHaveLength(2);

    const onBar = dark.find((checker) => checker.region.kind === "bar");
    expect(onBar).toBeDefined();
    expectNear(onBar!.centerX, 160);
    expectNear(onBar!.centerY, 60);
    expectNear(onBar!.radius, 8);

    const inTray = dark.find((checker) => checker.region.kind === "tray");
    expect(inTray).toBeDefined();
    expectNear(inTray!.centerX, 300);
    expectNear(inTray!.centerY, 60);
    expectNear(inTray!.radius, 8);
  });

  it("excludes the badge gold and the hint green (only the pale checker survives)", () => {
    const board = makeBoard();
    fillDisc(board.data, board.width, board.height, 40, 30, 8, PALE); // point 13
    fillDisc(board.data, board.width, board.height, 80, 30, 8, GOLD); // point 14, bright-warm
    fillDisc(board.data, board.width, board.height, 120, 30, 8, GREEN_HINT); // point 15, green

    const found = findCheckerBlobs(board);
    expect(found).toHaveLength(1);
    expect(found[0].colour).toBe("pale");
    expect(found[0].region).toEqual({ kind: "point", num: 13 });
  });

  it("drops a disc below 0.18 and above 0.80 of a point column's width", () => {
    const board = makeBoard();
    fillDisc(board.data, board.width, board.height, 40, 90, 2, PALE); // point 1: r 2 < 3.6
    fillDisc(board.data, board.width, board.height, 80, 90, 20, PALE); // point 2: r 20 > 16

    expect(findCheckerBlobs(board)).toEqual([]);
  });

  it("finds nothing in an empty input", () => {
    expect(
      findCheckerBlobs({
        width: 0,
        height: 0,
        data: new Uint8ClampedArray(0),
        points: [],
        bar: null,
        tray: null,
      }),
    ).toEqual([]);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 1b. THE FINDER: STACKED AND OVERLAPPING CHECKERS COUNT ONE BY ONE
//
// A tangent or overlapping same-colour stack is ONE connected component (the
// circles share ink). It must not be thrown away as a non-circle blob, nor
// counted as one: the width profile along its long axis has one plateau per
// circle, and every plateau is one checker.
// ─────────────────────────────────────────────────────────────────────────────

describe("findCheckerBlobs — stacked / overlapping checkers", () => {
  function onPoint(found: DrawnChecker[], num: number, colour: "pale" | "dark"): DrawnChecker[] {
    return found.filter(
      (checker) => checker.colour === colour && checker.region.kind === "point" && checker.region.num === num,
    );
  }

  it("splits two overlapping dark checkers on point 13 into two", () => {
    const board = makeBoard();
    fillDisc(board.data, board.width, board.height, 40, 30, 8, DARK); // point 13
    fillDisc(board.data, board.width, board.height, 40, 44, 8, DARK); // point 13, 2 px overlap

    const found = findCheckerBlobs(board);
    const dark13 = onPoint(found, 13, "dark");
    expect(dark13).toHaveLength(2);
    const [top, bottom] = [...dark13].sort((a, b) => a.centerY - b.centerY);
    expectNear(top.centerY, 30);
    expectNear(bottom.centerY, 44);
    for (const checker of dark13) {
      expectNear(checker.centerX, 40);
      expectNear(checker.radius, 8);
    }
    expect(found).toHaveLength(2);
  });

  it("splits three touching pale checkers on the point-14 column into three", () => {
    const board = makeBoard();
    fillDisc(board.data, board.width, board.height, 90, 30, 8, PALE); // point 14
    fillDisc(board.data, board.width, board.height, 90, 46, 8, PALE); // point 14, touching
    fillDisc(board.data, board.width, board.height, 90, 62, 8, PALE); // on the same column, past the tag box

    const found = findCheckerBlobs(board);
    const pale = found.filter((checker) => checker.colour === "pale");
    expect(pale).toHaveLength(3);
    const centers = pale.map((checker) => checker.centerY).sort((a, b) => a - b);
    expectNear(centers[0], 30);
    expectNear(centers[1], 46);
    expectNear(centers[2], 62);
    for (const checker of pale) {
      expectNear(checker.centerX, 90);
      expectNear(checker.radius, 8);
    }
    // The tag box for point 14 ends 12 px above the last circle, so that one
    // is nearer point 2's centre (both lie on the same column); the two inside
    // the box stay on point 14. The split counted all three.
    expect(onPoint(found, 14, "pale")).toHaveLength(2);
    expect(onPoint(found, 2, "pale")).toHaveLength(1);
  });

  it("splits two heavily overlapped pale checkers on point 15 into two", () => {
    const board = makeBoard();
    fillDisc(board.data, board.width, board.height, 130, 30, 8, PALE); // point 15
    fillDisc(board.data, board.width, board.height, 130, 34, 8, PALE); // point 15, ~0.25x diameter apart

    const found = findCheckerBlobs(board);
    const pale15 = onPoint(found, 15, "pale");
    expect(pale15).toHaveLength(2);
    const [top, bottom] = [...pale15].sort((a, b) => a.centerY - b.centerY);
    expectNear(top.centerY, 30);
    expectNear(bottom.centerY, 34);
    for (const checker of pale15) {
      expectNear(checker.centerX, 130);
      expectNear(checker.radius, 8);
    }
    expect(found).toHaveLength(2);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 2. THE THREE-WAY COMPARISON (hand-built objects, no picture)
// ─────────────────────────────────────────────────────────────────────────────

/** A 26-slot state array: index 0 = bar space, 25 = off, 1..24 playable. */
function emptyPoints(): number[] {
  return new Array(26).fill(0);
}

/** Median point width in CSS px; the match tolerance is max(8, 0.5 x 68) = 34. */
const POINT_WIDTH_CSS = 68;

function declared(
  loc: string,
  color: "white" | "black",
  centerX: number,
  centerY: number,
): CheckerDeclaration {
  return { loc, color, centerX, centerY };
}

function paleAt(num: number, centerX: number, centerY: number): DrawnChecker {
  return { centerX, centerY, radius: 8, colour: "pale", region: { kind: "point", num } };
}

function darkAt(num: number, centerX: number, centerY: number): DrawnChecker {
  return { centerX, centerY, radius: 8, colour: "dark", region: { kind: "point", num } };
}

function badgeAt(parentLoc: string, text: string): CheckerBadge {
  return { parentLoc, text };
}

function compare(args: {
  points: number[];
  declarations: CheckerDeclaration[];
  ink: DrawnChecker[];
  badges?: CheckerBadge[];
}): CheckerCompareVerdict {
  return compareCheckerInk({
    points: args.points,
    bar: { white: 0, black: 0 },
    off: { white: 0, black: 0 },
    declarations: args.declarations,
    ink: args.ink,
    badges: args.badges ?? [],
    pointWidth: POINT_WIDTH_CSS,
  });
}

describe("compareCheckerInk — three-way verdict", () => {
  it("passes a clean board (2 white on 13, 1 black on 12)", () => {
    const points = emptyPoints();
    points[13] = 2;
    points[12] = -1;
    const verdict = compare({
      points,
      declarations: [
        declared("13", "white", 40, 40),
        declared("13", "white", 40, 99),
        declared("12", "black", 100, 100),
      ],
      ink: [paleAt(13, 40, 40), paleAt(13, 40, 99), darkAt(12, 100, 100)],
    });

    expect(verdict.ok).toBe(true);
    expect(verdict.problems).toEqual([]);
    expect(verdict.stateTotal).toBe(3);
    expect(verdict.declaredTotal).toBe(3);
    expect(verdict.inkTotal).toBe(3);
    expect(verdict.missing).toEqual([]);
    expect(verdict.extraInk).toEqual([]);
    expect(verdict.colourWrong).toEqual([]);
    expect(verdict.perPoint.find((row) => row.loc === "13" && row.colour === "white")).toMatchObject({
      state: 2,
      declared: 2,
      ink: 2,
      ok: true,
    });
  });

  it("tells extra ink from the declarations", () => {
    const points = emptyPoints();
    points[13] = 2;
    points[12] = -1;
    const verdict = compare({
      points,
      declarations: [
        declared("13", "white", 40, 40),
        declared("13", "white", 40, 99),
        declared("12", "black", 100, 100),
      ],
      ink: [
        paleAt(13, 40, 40),
        paleAt(13, 40, 99),
        darkAt(12, 100, 100),
        paleAt(1, 200, 100), // a fourth circle on an empty point
      ],
    });

    expect(verdict.ok).toBe(false);
    expect(verdict.extraInk).toHaveLength(1);
    expect(verdict.extraInk[0].region).toEqual({ kind: "point", num: 1 });
    expect(verdict.problems.some((problem) => problem.startsWith("extra:"))).toBe(true);
  });

  it("tells a declared piece the picture never draws", () => {
    const points = emptyPoints();
    points[13] = 2;
    points[12] = -1;
    const verdict = compare({
      points,
      declarations: [
        declared("13", "white", 40, 40),
        declared("13", "white", 40, 99),
        declared("12", "black", 100, 100),
      ],
      ink: [paleAt(13, 40, 40), darkAt(12, 100, 100)], // the second @13 circle is gone
    });

    expect(verdict.ok).toBe(false);
    expect(verdict.missing).toHaveLength(1);
    expect(verdict.missing[0]).toEqual(declared("13", "white", 40, 99));
    expect(verdict.problems.some((problem) => problem.startsWith("missing:"))).toBe(true);
  });

  it("tells two declared pieces merged into one drawn circle", () => {
    const points = emptyPoints();
    points[24] = 2;
    const verdict = compare({
      points,
      declarations: [declared("24", "white", 40, 40), declared("24", "white", 40, 99)],
      ink: [paleAt(24, 40, 70)], // one circle where two are declared
    });

    expect(verdict.ok).toBe(false);
    expect(verdict.missing).toHaveLength(1);
    expect(verdict.perPoint.find((row) => row.loc === "24" && row.colour === "white")).toMatchObject({
      loc: "24",
      colour: "white",
      state: 2,
      declared: 2,
      ink: 1,
      ok: false,
    });
    expect(verdict.problems.some((problem) => problem.startsWith("count:"))).toBe(true);
  });

  it("tells a declared white piece drawn dark", () => {
    const points = emptyPoints();
    points[13] = 1;
    const verdict = compare({
      points,
      declarations: [declared("13", "white", 40, 40)],
      ink: [darkAt(13, 40, 40)],
    });

    expect(verdict.ok).toBe(false);
    expect(verdict.colourWrong).toHaveLength(1);
    expect(verdict.colourWrong[0]).toEqual({ loc: "13", declared: "white", drawn: "dark" });
    expect(verdict.problems.some((problem) => problem.startsWith("colour:"))).toBe(true);
  });

  it("accepts a seven-stack whose badge carries the true total", () => {
    const points = emptyPoints();
    points[13] = 7;
    const declarations = Array.from({ length: 6 }, (_, index) =>
      declared("13", "white", 40, 40 + index * 10),
    );
    const ink = Array.from({ length: 6 }, (_, index) => paleAt(13, 40, 40 + index * 10));
    const verdict = compare({ points, declarations, ink, badges: [badgeAt("13", "7")] });

    expect(verdict.ok).toBe(true);
    expect(verdict.badgeChecks).toHaveLength(1);
    expect(verdict.badgeChecks[0]).toMatchObject({ loc: "13", text: "7", stateTotal: 7, ok: true });
    expect(verdict.perPoint.find((row) => row.loc === "13" && row.colour === "white")).toMatchObject({
      state: 6,
      declared: 6,
      ink: 6,
      ok: true,
    });
  });

  it("tells a count badge whose text misses the true total", () => {
    const points = emptyPoints();
    points[13] = 7;
    const declarations = Array.from({ length: 6 }, (_, index) =>
      declared("13", "white", 40, 40 + index * 10),
    );
    const ink = Array.from({ length: 6 }, (_, index) => paleAt(13, 40, 40 + index * 10));
    const verdict = compare({ points, declarations, ink, badges: [badgeAt("13", "6")] });

    expect(verdict.ok).toBe(false);
    expect(verdict.badgeChecks[0].ok).toBe(false);
    expect(verdict.badgeChecks[0].text).toBe("6");
    expect(verdict.problems.some((problem) => problem.startsWith("badge:"))).toBe(true);
  });
});
