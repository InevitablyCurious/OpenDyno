// THE BOARD READER READS THE PICTURE, NOT THE TAGS.
//
// `measureDrawnBoard` (frontend/board-reader.ts) is pure maths over an RGBA
// buffer: no DOM, no browser. These tests are its proof, on synthetic pictures
// in Node. Each case pins one fact the reader must not get wrong:
//
//   - the felt is read on the middle band, where a top-to-bottom gradient means
//     no single felt colour is the answer;
//   - a bar tag sitting on a dark seam still measures the WHOLE painted bar;
//   - a tag over unpainted felt is undrawn, not "present because tagged";
//   - a half-painted bar measures half the band's height;
//   - a tray with a label near each rim is still full height (the gaps are ≤6%);
//   - a tray stops at the board's edge and never swallows the frame or page;
//   - a narrow tag on a point's label is widened to the column pitch.
//
// Coordinates are buffer pixels; alpha is written but ignored by the reader.
import { describe, expect, it } from "vitest";

import {
  measureDrawnBoard,
  type BoardReaderInput,
  type ReaderPoint,
  type ReaderRect,
} from "../frontend/board-reader.ts";

// ─────────────────────────────────────────────────────────────────────────────
// THE SYNTHETIC BOARD
// ─────────────────────────────────────────────────────────────────────────────

const WIDTH = 320;
const HEIGHT = 120;

/** Points' rows, in buffer px: rims at 10 and 110, middle line at 60. */
const TOP_Y = 10;
const BOTTOM_Y = 70;
const ROW_HEIGHT = 40;
const TOP_RIM = TOP_Y;
const BOTTOM_RIM = BOTTOM_Y + ROW_HEIGHT;
const MIDDLE_LINE = (TOP_RIM + BOTTOM_RIM) / 2;

/** Column pitch (both halves use the same spacing) and the tagged box width. */
const COLUMN_PITCH = 20;
const TAG_WIDTH = 10;

/** Felt shades top to bottom; the same formula fills and is asserted against. */
const FELT_TOP = [25, 120, 70];
const FELT_BOTTOM = [15, 80, 45];

/** Six columns each side of the bar gap, matching the standard numbering. */
const LEFT_CENTRES = [30, 50, 70, 90, 110, 130];
const RIGHT_CENTRES = [190, 210, 230, 250, 270, 290];
const TOP_LEFT_NUMS = [13, 14, 15, 16, 17, 18];
const TOP_RIGHT_NUMS = [19, 20, 21, 22, 23, 24];
const BOTTOM_LEFT_NUMS = [7, 8, 9, 10, 11, 12];
const BOTTOM_RIGHT_NUMS = [1, 2, 3, 4, 5, 6];

const BAR_X = 150;
const BAR_WIDTH = 20;
const TRAY_X = 292;
const TRAY_WIDTH = 16;

const BAR_COLOUR = [90, 56, 32];
const SEAM_COLOUR = [0, 0, 0];
const TRAY_COLOUR = [200, 170, 90];
const LABEL_COLOUR = [30, 60, 40];
const FRAME_COLOUR = [107, 68, 35];
const PAGE_COLOUR = [15, 23, 32];
/** A triangle's anti-aliased apex: ΔE ≈ 3.2–3.6 from the felt at the middle line —
 *  above FAINT_FROM (3), below STANDS_OUT_FROM (8), so it reads as a step. */
const TIP_COLOUR = [28, 94, 52];

interface SyntheticBoard {
  width: number;
  height: number;
  data: Uint8ClampedArray;
  boardArea: ReaderRect;
  points: ReaderPoint[];
}

/** The felt's colour at a given buffer row (linear top-to-bottom gradient). */
function feltAt(y: number): number[] {
  const t = y / (HEIGHT - 1);
  return FELT_TOP.map((top, channel) => Math.round(top + (FELT_BOTTOM[channel] - top) * t));
}

/** Paint an axis-aligned rectangle, clipped to the buffer. */
function fillRect(
  board: SyntheticBoard,
  x: number,
  y: number,
  width: number,
  height: number,
  colour: number[],
): void {
  for (let py = y; py < y + height; py++) {
    for (let px = x; px < x + width; px++) {
      if (px < 0 || py < 0 || px >= board.width || py >= board.height) continue;
      const offset = (py * board.width + px) * 4;
      board.data[offset] = colour[0];
      board.data[offset + 1] = colour[1];
      board.data[offset + 2] = colour[2];
      board.data[offset + 3] = 255;
    }
  }
}

/**
 * Darken columns [fromX, toX) by a linear inset-shadow factor, over every row:
 * a column's factor goes from 1 at `fromX` to `minFactor` at `toX - 1`, so the
 * darkening is a gradient, never a sharp step. Represents the board's 40 px
 * inset box-shadow.
 */
function applyEdgeShadow(board: SyntheticBoard, fromX: number, toX: number, minFactor: number): void {
  for (let x = fromX; x < toX; x++) {
    const factor = 1 - (1 - minFactor) * ((x - fromX) / (toX - fromX));
    for (let y = 0; y < board.height; y++) {
      const offset = (y * board.width + x) * 4;
      board.data[offset] = Math.round(board.data[offset] * factor);
      board.data[offset + 1] = Math.round(board.data[offset + 1] * factor);
      board.data[offset + 2] = Math.round(board.data[offset + 2] * factor);
    }
  }
}

/**
 * A felt-filled board with the 24 point tags laid out in two rows. The boxes
 * are geometry only: nothing is painted at them unless a case asks for it.
 */
function makeBoard(opts: {
  tagWidth?: number;
  boardWidth?: number;
  felt?: (y: number) => number[];
} = {}): SyntheticBoard {
  const tagWidth = opts.tagWidth ?? TAG_WIDTH;
  const felt = opts.felt ?? feltAt;
  const data = new Uint8ClampedArray(WIDTH * HEIGHT * 4);
  const board: SyntheticBoard = {
    width: WIDTH,
    height: HEIGHT,
    data,
    boardArea: { x: 0, y: 0, width: opts.boardWidth ?? WIDTH, height: HEIGHT },
    points: [],
  };

  for (let y = 0; y < HEIGHT; y++) {
    fillRect(board, 0, y, WIDTH, 1, felt(y));
  }

  const addRow = (nums: number[], centres: number[], y: number): void => {
    nums.forEach((num, index) => {
      board.points.push({
        num,
        x: centres[index] - tagWidth / 2,
        y,
        width: tagWidth,
        height: ROW_HEIGHT,
      });
    });
  };
  addRow(TOP_LEFT_NUMS, LEFT_CENTRES, TOP_Y);
  addRow(TOP_RIGHT_NUMS, RIGHT_CENTRES, TOP_Y);
  addRow(BOTTOM_LEFT_NUMS, LEFT_CENTRES, BOTTOM_Y);
  addRow(BOTTOM_RIGHT_NUMS, RIGHT_CENTRES, BOTTOM_Y);

  return board;
}

/** Run the reader over a board, with the bar/tray tags under test. */
function read(
  board: SyntheticBoard,
  tags: Partial<Pick<BoardReaderInput, "barTags" | "trayTags">> = {},
) {
  return measureDrawnBoard({
    width: board.width,
    height: board.height,
    data: board.data,
    boardArea: board.boardArea,
    points: board.points,
    barTags: tags.barTags ?? [],
    trayTags: tags.trayTags ?? [],
  });
}

/** The full-height box a bar or tray occupies between the rows' rims. */
function rimToRimBox(x: number, width: number): ReaderRect {
  return { x, y: TOP_RIM, width, height: BOTTOM_RIM - TOP_RIM + 1 };
}

// ─────────────────────────────────────────────────────────────────────────────
// 1. THE FELT IS READ ON THE MIDDLE BAND, NOT AS ONE COLOUR
// ─────────────────────────────────────────────────────────────────────────────

describe("measureDrawnBoard — felt", () => {
  it("reads a plain felt with a top-to-bottom gradient", () => {
    const drawn = read(makeBoard());

    expect(drawn.bar.present).toBe(false);
    expect(drawn.tray.present).toBe(false);

    expect(drawn.feltMedians).toHaveLength(2);
    const expected = feltAt(MIDDLE_LINE);
    for (const median of drawn.feltMedians) {
      for (let channel = 0; channel < 3; channel++) {
        expect(Math.abs(median[channel] - expected[channel])).toBeLessThanOrEqual(15);
      }
    }

    // The middle line is halfway between the two rows' rims.
    expect(drawn.middleLine).toBe(MIDDLE_LINE);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 2. THE BAR IS THE PAINTED RUN, NOT THE SEAM ITS TAG SITS ON
// ─────────────────────────────────────────────────────────────────────────────

describe("measureDrawnBoard — bar", () => {
  it("measures the whole drawn bar when the tag is only its dark seam", () => {
    const board = makeBoard();
    fillRect(board, BAR_X, TOP_RIM, BAR_WIDTH, BOTTOM_RIM - TOP_RIM + 1, BAR_COLOUR);
    const seamX = BAR_X + Math.round(BAR_WIDTH * 0.45);
    const seamWidth = 2;
    fillRect(board, seamX, TOP_RIM, seamWidth, BOTTOM_RIM - TOP_RIM + 1, SEAM_COLOUR);

    const drawn = read(board, { barTags: [rimToRimBox(seamX, seamWidth)] });

    expect(drawn.bar.present).toBe(true);
    expect(Math.abs(drawn.bar.x - BAR_X)).toBeLessThanOrEqual(2);
    expect(Math.abs(drawn.bar.width - BAR_WIDTH)).toBeLessThanOrEqual(2);
    expect(drawn.bar.classification).toBe("drawn");
  });

  it("reads a bar tag over unpainted felt as undrawn", () => {
    const drawn = read(makeBoard(), { barTags: [rimToRimBox(BAR_X, BAR_WIDTH)] });

    expect(drawn.bar.present).toBe(false);
    expect(drawn.bar.classification).toBe("undrawn");
  });

  it("measures a bar drawn on its top half at about half height coverage", () => {
    const board = makeBoard();
    // From the top rim down to the middle line only; the bottom half is felt.
    fillRect(board, BAR_X, TOP_RIM, BAR_WIDTH, MIDDLE_LINE - TOP_RIM + 1, BAR_COLOUR);

    const drawn = read(board, { barTags: [rimToRimBox(BAR_X, BAR_WIDTH)] });

    expect(drawn.bar.present).toBe(true);
    expect(drawn.bar.heightCoverage).toBeGreaterThan(0.4);
    expect(drawn.bar.heightCoverage).toBeLessThan(0.6);
  });

  it("reads a bar drawn away from the middle as drawn", () => {
    const board = makeBoard();
    fillRect(board, 4, TOP_RIM, BAR_WIDTH, BOTTOM_RIM - TOP_RIM + 1, BAR_COLOUR);
    const drawn = read(board, { barTags: [rimToRimBox(4, BAR_WIDTH)] });
    expect(drawn.bar.present).toBe(true);
    expect(Math.abs(drawn.bar.x - 4)).toBeLessThanOrEqual(2);
    expect(Math.abs(drawn.bar.width - BAR_WIDTH)).toBeLessThanOrEqual(2);
  });

  it("reads a bar beside a triangle tip reaching the middle as drawn", () => {
    const board = makeBoard();
    // Column 18's box is x=125..135 (centre 130): a 1-px apex reaches the middle.
    fillRect(board, 130, TOP_RIM, 1, BOTTOM_RIM - TOP_RIM + 1, TIP_COLOUR);
    fillRect(board, BAR_X, TOP_RIM, BAR_WIDTH, BOTTOM_RIM - TOP_RIM + 1, BAR_COLOUR);
    const drawn = read(board, { barTags: [rimToRimBox(BAR_X, BAR_WIDTH)] });
    expect(drawn.bar.present).toBe(true);
    expect(Math.abs(drawn.bar.x - BAR_X)).toBeLessThanOrEqual(2);
    expect(Math.abs(drawn.bar.width - BAR_WIDTH)).toBeLessThanOrEqual(2);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 3. THE TRAY IS FULL HEIGHT DESPITE ITS END LABELS, AND STOPS AT THE BOARD
// ─────────────────────────────────────────────────────────────────────────────

describe("measureDrawnBoard — tray", () => {
  it("forgives a label near each rim and reads full height coverage", () => {
    const board = makeBoard();
    fillRect(board, TRAY_X, TOP_RIM, TRAY_WIDTH, BOTTOM_RIM - TOP_RIM + 1, TRAY_COLOUR);
    fillRect(board, TRAY_X, 14, TRAY_WIDTH, 3, LABEL_COLOUR);
    fillRect(board, TRAY_X, 104, TRAY_WIDTH, 3, LABEL_COLOUR);

    const drawn = read(board, { trayTags: [rimToRimBox(TRAY_X, TRAY_WIDTH)] });

    expect(drawn.tray.present).toBe(true);
    // The two 3-row label gaps are ≤6% of the span, so they are forgiven.
    expect(drawn.tray.heightCoverage).toBeGreaterThanOrEqual(0.9);
  });

  it("stops at the board's edge and never swallows the frame or page", () => {
    // The board area ends at the tray's outer edge; the frame and page lie
    // beyond it in the buffer but outside the board.
    const board = makeBoard({ boardWidth: TRAY_X + TRAY_WIDTH });
    fillRect(board, TRAY_X, TOP_RIM, TRAY_WIDTH, BOTTOM_RIM - TOP_RIM + 1, TRAY_COLOUR);
    fillRect(board, TRAY_X + TRAY_WIDTH, 0, 6, HEIGHT, FRAME_COLOUR);
    fillRect(board, TRAY_X + TRAY_WIDTH + 6, 0, WIDTH - (TRAY_X + TRAY_WIDTH + 6), HEIGHT, PAGE_COLOUR);

    const drawn = read(board, { trayTags: [rimToRimBox(TRAY_X, TRAY_WIDTH)] });

    expect(drawn.tray.present).toBe(true);
    // The tray's own width, not the tray + frame/page run.
    expect(drawn.tray.width).toBeGreaterThanOrEqual(TRAY_WIDTH - 1);
    expect(drawn.tray.width).toBeLessThanOrEqual(TRAY_WIDTH + 1);
  });

  it("reads a tray drawn over a point column as drawn", () => {
    const board = makeBoard();
    fillRect(board, TRAY_X - 7, TOP_RIM, TRAY_WIDTH, BOTTOM_RIM - TOP_RIM + 1, TRAY_COLOUR);
    const drawn = read(board, { trayTags: [rimToRimBox(TRAY_X - 7, TRAY_WIDTH)] });
    expect(drawn.tray.present).toBe(true);
    expect(Math.abs(drawn.tray.x - (TRAY_X - 7))).toBeLessThanOrEqual(2);
    expect(Math.abs(drawn.tray.width - TRAY_WIDTH)).toBeLessThanOrEqual(2);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 3b. A NARROW INNER BORDER IS PART OF THE TRAY, NOT THE TRAY ITSELF
// ─────────────────────────────────────────────────────────────────────────────

describe("measureDrawnBoard — narrow inner border", () => {
  it("merges a 2 px bright inner line into the whole faint tray at the board's edge", () => {
    // The operator's misread: the tray's fill is only faintly apart from the felt
    // (ΔE ≈ 6.9) and its LEFT (inner) edge carries a 2 px bright line (ΔE ≈ 11.9).
    // Walking left from the board's edge stops on the fill→line step, so without
    // the narrow-strip merge the tray reads as that 2 px line.
    const board = makeBoard({ boardWidth: TRAY_X + TRAY_WIDTH });
    const height = BOTTOM_RIM - TOP_RIM + 1;
    fillRect(board, TRAY_X, TOP_RIM, TRAY_WIDTH, height, [28, 88, 50]);
    fillRect(board, TRAY_X, TOP_RIM, 2, height, [50, 130, 80]);
    fillRect(board, TRAY_X + TRAY_WIDTH, 0, WIDTH - (TRAY_X + TRAY_WIDTH), HEIGHT, [28, 88, 50]);

    const drawn = read(board, { trayTags: [rimToRimBox(TRAY_X, TRAY_WIDTH)] });

    expect(drawn.tray.present).toBe(true);
    expect(Math.abs(drawn.tray.x - TRAY_X)).toBeLessThanOrEqual(2);
    expect(Math.abs(drawn.tray.width - TRAY_WIDTH)).toBeLessThanOrEqual(2);
    expect(drawn.tray.classification).toBe("drawn");
  });

  it("merges the real build's 2 px #4a4a66 border into the whole #1e1e32 tray", () => {
    // The exact saved-build colours: solid #2c2c44 felt, #1e1e32 tray fill, a 2 px
    // #4a4a66 inner border, and the #1a1a2e page just past the board's edge.
    const board = makeBoard({ boardWidth: TRAY_X + TRAY_WIDTH, felt: () => [44, 44, 68] });
    const height = BOTTOM_RIM - TOP_RIM + 1;
    fillRect(board, TRAY_X, TOP_RIM, TRAY_WIDTH, height, [30, 30, 50]);
    fillRect(board, TRAY_X, TOP_RIM, 2, height, [74, 74, 102]);
    fillRect(board, TRAY_X + TRAY_WIDTH, 0, WIDTH - (TRAY_X + TRAY_WIDTH), HEIGHT, [26, 26, 46]);

    const drawn = read(board, { trayTags: [rimToRimBox(TRAY_X, TRAY_WIDTH)] });

    expect(drawn.tray.present).toBe(true);
    expect(Math.abs(drawn.tray.x - TRAY_X)).toBeLessThanOrEqual(2);
    expect(Math.abs(drawn.tray.width - TRAY_WIDTH)).toBeLessThanOrEqual(2);
    expect(drawn.tray.classification).toBe("drawn");
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 4. A NARROW TAG IS THE POINT'S LABEL, NOT ITS COLUMN
// ─────────────────────────────────────────────────────────────────────────────

describe("measureDrawnBoard — point columns", () => {
  it("widens a narrow tag to the column pitch", () => {
    const board = makeBoard({ tagWidth: 2 });
    const drawn = read(board);

    expect(drawn.points).toHaveLength(24);
    for (const point of drawn.points) {
      expect(point.region.width).toBeGreaterThan(2);
      expect(Math.abs(point.region.width - COLUMN_PITCH)).toBeLessThanOrEqual(1);
    }
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 5. A PART IS FOUND BY ITS EDGE, NOT BY DISTANCE FROM ONE FELT COLOUR
// ─────────────────────────────────────────────────────────────────────────────

describe("measureDrawnBoard — edge rule", () => {
  it("reads an empty tray area darkened by an edge shadow as undrawn", () => {
    const board = makeBoard();
    applyEdgeShadow(board, 280, 320, 0.7);

    const drawn = read(board, { trayTags: [rimToRimBox(TRAY_X, TRAY_WIDTH)] });

    expect(drawn.tray.present).toBe(false);
    expect(drawn.tray.classification).toBe("undrawn");
  });

  it("reads a tray painted over an edge shadow as drawn", () => {
    const board = makeBoard();
    applyEdgeShadow(board, 280, 320, 0.7);
    fillRect(board, TRAY_X, TOP_RIM, TRAY_WIDTH, BOTTOM_RIM - TOP_RIM + 1, TRAY_COLOUR);

    const drawn = read(board, { trayTags: [rimToRimBox(TRAY_X, TRAY_WIDTH)] });

    expect(drawn.tray.present).toBe(true);
    expect(drawn.tray.classification).toBe("drawn");
  });

  it("reads a faint tray (a small but sharp step) as faint", () => {
    const board = makeBoard();
    fillRect(board, TRAY_X, TOP_RIM, TRAY_WIDTH, BOTTOM_RIM - TOP_RIM + 1, [28, 88, 50]);

    const drawn = read(board, { trayTags: [rimToRimBox(TRAY_X, TRAY_WIDTH)] });

    expect(drawn.tray.present).toBe(true);
    expect(drawn.tray.classification).toBe("faint");
  });

  it("reads a bar with a 1 px border as drawn", () => {
    const board = makeBoard();
    const height = BOTTOM_RIM - TOP_RIM + 1;
    fillRect(board, BAR_X, TOP_RIM, BAR_WIDTH, height, feltAt(MIDDLE_LINE));
    fillRect(board, BAR_X, TOP_RIM, 1, height, BAR_COLOUR);
    fillRect(board, BAR_X + BAR_WIDTH - 1, TOP_RIM, 1, height, BAR_COLOUR);

    const drawn = read(board, { barTags: [rimToRimBox(BAR_X, BAR_WIDTH)] });

    expect(drawn.bar.present).toBe(true);
    expect(drawn.bar.classification).toBe("drawn");
  });

  it("reads an unpainted area whose only step is the frame outside the tag as undrawn", () => {
    const board = makeBoard();
    fillRect(board, 140, TOP_RIM, 2, BOTTOM_RIM - TOP_RIM + 1, FRAME_COLOUR);

    const drawn = read(board, { barTags: [rimToRimBox(BAR_X, BAR_WIDTH)] });

    expect(drawn.bar.present).toBe(false);
    expect(drawn.bar.classification).toBe("undrawn");
  });

  it("reads a tray painted at the far left as drawn", () => {
    const board = makeBoard();
    fillRect(board, 8, TOP_RIM, TRAY_WIDTH, BOTTOM_RIM - TOP_RIM + 1, TRAY_COLOUR);

    const drawn = read(board, { trayTags: [rimToRimBox(8, TRAY_WIDTH)] });

    expect(drawn.tray.present).toBe(true);
    expect(drawn.tray.classification).toBe("drawn");
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 6. THE TAG ON A BAR/TRAY MUST BE THE WHOLE PART AS DRAWN
// ─────────────────────────────────────────────────────────────────────────────
//
// The contract (REQ-TESTID/bar-element, REQ-TESTID/off-tray-element): the
// element tagged "bar"/"off-tray" is taken to be the whole part, so its box
// must be filled by the part and the part's colour must not run on past it.
// `measureDrawnBoard` reports `barMatch`/`trayMatch` = {filled, runsOn} | null
// (null when there is no tag or no paint — not this check's fault).

describe("measureDrawnBoard — tag box matches the drawn part", () => {
  it("rejects a bar tag on a seam inside the bar (the bar runs on past it)", () => {
    const board = makeBoard();
    fillRect(board, BAR_X, TOP_RIM, BAR_WIDTH, BOTTOM_RIM - TOP_RIM + 1, BAR_COLOUR);
    const seamX = BAR_X + Math.round(BAR_WIDTH * 0.45);
    const seamWidth = 2;
    fillRect(board, seamX, TOP_RIM, seamWidth, BOTTOM_RIM - TOP_RIM + 1, SEAM_COLOUR);

    const drawn = read(board, { barTags: [rimToRimBox(seamX, seamWidth)] });

    expect(drawn.barMatch).not.toBeNull();
    expect(drawn.barMatch!.filled).toBe(true);
    expect(drawn.barMatch!.runsOn).toBe(true);
  });

  it("rejects a bar tag on a see-through zone wider than the bar", () => {
    const board = makeBoard();
    fillRect(board, BAR_X, TOP_RIM, BAR_WIDTH, BOTTOM_RIM - TOP_RIM + 1, BAR_COLOUR);
    const zoneWidth = BAR_WIDTH * 3;
    const zoneX = BAR_X + BAR_WIDTH / 2 - zoneWidth / 2;

    const drawn = read(board, { barTags: [rimToRimBox(zoneX, zoneWidth)] });

    expect(drawn.barMatch).not.toBeNull();
    expect(drawn.barMatch!.filled).toBe(false);
  });

  it("rejects an off-tray tag on a small label (the tray runs on past it)", () => {
    const board = makeBoard();
    fillRect(board, TRAY_X, TOP_RIM, TRAY_WIDTH, BOTTOM_RIM - TOP_RIM + 1, TRAY_COLOUR);
    const labelBox = { x: TRAY_X, y: BOTTOM_RIM - 6, width: TRAY_WIDTH, height: 6 };

    const drawn = read(board, { trayTags: [labelBox] });

    expect(drawn.trayMatch).not.toBeNull();
    expect(drawn.trayMatch!.runsOn).toBe(true);
  });

  it("rejects a bar tag on its top half while the bar runs on below", () => {
    const board = makeBoard();
    const height = BOTTOM_RIM - TOP_RIM + 1;
    fillRect(board, BAR_X, TOP_RIM, BAR_WIDTH, height, BAR_COLOUR);
    const topBox = { x: BAR_X, y: TOP_RIM, width: BAR_WIDTH, height: Math.round(height / 2) };

    const drawn = read(board, { barTags: [topBox] });

    expect(drawn.barMatch).not.toBeNull();
    expect(drawn.barMatch!.runsOn).toBe(true);
  });

  it("accepts a bar tagged as two halves that meet", () => {
    const board = makeBoard();
    fillRect(board, BAR_X, TOP_RIM, BAR_WIDTH, BOTTOM_RIM - TOP_RIM + 1, BAR_COLOUR);
    const halfW = BAR_WIDTH / 2;

    const drawn = read(board, {
      barTags: [rimToRimBox(BAR_X, halfW), rimToRimBox(BAR_X + halfW, halfW)],
    });

    expect(drawn.barMatch).not.toBeNull();
    expect(drawn.barMatch!.filled).toBe(true);
    expect(drawn.barMatch!.runsOn).toBe(false);
  });

  it("accepts an off tray drawn as two stacked pieces taken together", () => {
    const board = makeBoard();
    const height = BOTTOM_RIM - TOP_RIM + 1;
    fillRect(board, TRAY_X, TOP_RIM, TRAY_WIDTH, height, TRAY_COLOUR);
    const halfH = Math.round(height / 2);

    const drawn = read(board, {
      trayTags: [
        { x: TRAY_X, y: TOP_RIM, width: TRAY_WIDTH, height: halfH },
        { x: TRAY_X, y: TOP_RIM + halfH, width: TRAY_WIDTH, height: height - halfH },
      ],
    });

    expect(drawn.trayMatch).not.toBeNull();
    expect(drawn.trayMatch!.filled).toBe(true);
    expect(drawn.trayMatch!.runsOn).toBe(false);
  });

  it("accepts the golden shape (tag on the whole bar and the whole tray)", () => {
    const board = makeBoard();
    const height = BOTTOM_RIM - TOP_RIM + 1;
    fillRect(board, BAR_X, TOP_RIM, BAR_WIDTH, height, BAR_COLOUR);
    fillRect(board, TRAY_X, TOP_RIM, TRAY_WIDTH, height, TRAY_COLOUR);

    const drawn = read(board, {
      barTags: [rimToRimBox(BAR_X, BAR_WIDTH)],
      trayTags: [rimToRimBox(TRAY_X, TRAY_WIDTH)],
    });

    expect(drawn.barMatch).not.toBeNull();
    expect(drawn.barMatch!.filled).toBe(true);
    expect(drawn.barMatch!.runsOn).toBe(false);
    expect(drawn.trayMatch).not.toBeNull();
    expect(drawn.trayMatch!.filled).toBe(true);
    expect(drawn.trayMatch!.runsOn).toBe(false);
  });

  it("does not treat a bar at the board's edge as running on (the frame shares its colour)", () => {
    const board = makeBoard();
    const height = BOTTOM_RIM - TOP_RIM + 1;
    const marginW = 4; // page colour beyond the frame
    const frameW = 8; // frame, same wood as the bar
    fillRect(board, 0, TOP_RIM, marginW, height, PAGE_COLOUR);                 // page
    fillRect(board, marginW, TOP_RIM, frameW, height, BAR_COLOUR);             // frame
    fillRect(board, marginW + frameW, TOP_RIM, BAR_WIDTH, height, BAR_COLOUR); // bar
    const drawn = read(board, { barTags: [rimToRimBox(marginW + frameW, BAR_WIDTH)] });
    expect(drawn.barMatch).not.toBeNull();
    expect(drawn.barMatch!.runsOn).toBe(false);
  });
});
