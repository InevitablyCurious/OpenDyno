// THE BOARD READER READS THE PICTURE, NOT THE TAGS.
//
// `measureDrawnBoard` (frontend/board-reader.ts) is pure maths over an RGBA
// buffer: no DOM, no browser. These tests are its proof, on synthetic pictures
// in Node. Each case pins one fact the reader must not get wrong:
//
//   - the felt is read on the middle band, where a top-to-bottom gradient means
//     no single felt colour is the answer;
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
// 2. THE BAR'S TAG BOX IS ITS POSITION; THE PAINT DECIDES WHETHER IT DRAWS
// ─────────────────────────────────────────────────────────────────────────────

describe("measureDrawnBoard — bar", () => {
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
// 5. A PART IS CLASSIFIED BY ITS PAINT AND EDGE, NOT BY ONE FELT COLOUR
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

  it("reads a bar drawn short below the rows where its tag is, not on the middle band", () => {
    // Saved build sel-95eddeabeff5edce (2026-11-30): the bar is a stub below the
    // rows, tagged exactly, while a triangle's tip is painted on the middle band
    // above it. Read on the middle band, the tip was taken for the bar and the
    // contract told "the tagged element covers board that isn't bar".
    const board = makeBoard();
    const stubTop = BOTTOM_RIM - 20;
    fillRect(board, BAR_X, stubTop, BAR_WIDTH, BOTTOM_RIM - stubTop + 1, BAR_COLOUR);
    fillRect(board, BAR_X + 7, MIDDLE_LINE - 6, 6, 12, [160, 120, 70]);
    const stubBox = { x: BAR_X, y: stubTop, width: BAR_WIDTH, height: BOTTOM_RIM - stubTop + 1 };

    const drawn = read(board, { barTags: [stubBox] });

    expect(drawn.bar.present).toBe(true);
    expect(drawn.bar.heightCoverage).toBeLessThan(0.3);
    expect(drawn.barMatch).not.toBeNull();
    expect(drawn.barMatch!.filled).toBe(true);
    expect(drawn.barMatch!.runsOn).toBe(false);
  });

  it("does not take a divider line drawn where the rows meet for the bar running on", () => {
    // Saved builds sel-1093cf239005fe04 / sel-340e21a6ec08fefd (2026-11-30): a
    // line drawn across the whole board at the middle; read along that one row,
    // the bar and the tray were told their colour "runs on past" their tags.
    const board = makeBoard();
    fillRect(board, BAR_X, TOP_RIM, BAR_WIDTH, BOTTOM_RIM - TOP_RIM + 1, BAR_COLOUR);
    fillRect(board, 0, Math.round(MIDDLE_LINE) - 1, WIDTH, 2, [120, 80, 50]);

    const drawn = read(board, { barTags: [rimToRimBox(BAR_X, BAR_WIDTH)] });

    expect(drawn.barMatch).not.toBeNull();
    expect(drawn.barMatch!.filled).toBe(true);
    expect(drawn.barMatch!.runsOn).toBe(false);
  });

  it("does not take a part of another colour beside the tray for the tray running on", () => {
    // Saved build sel-7929baaed7625329 (2026-11-30): the bar drawn right beside
    // the tray; the tray was told its colour "runs on past" its tag.
    const board = makeBoard();
    fillRect(board, TRAY_X, TOP_RIM, TRAY_WIDTH, BOTTOM_RIM - TOP_RIM + 1, TRAY_COLOUR);
    fillRect(board, TRAY_X - 14, TOP_RIM, 14, BOTTOM_RIM - TOP_RIM + 1, BAR_COLOUR);

    const drawn = read(board, { trayTags: [rimToRimBox(TRAY_X, TRAY_WIDTH)] });

    expect(drawn.trayMatch).not.toBeNull();
    expect(drawn.trayMatch!.runsOn).toBe(false);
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

  it("accepts a tray whose soft drop shadow fades out just past its tag", () => {
    // Saved build sel-9c163ce7b29d3080 (2026-11-30): a tray with a box-shadow was
    // told "the off tray's colour runs on past the tagged element".
    const board = makeBoard();
    const height = BOTTOM_RIM - TOP_RIM + 1;
    fillRect(board, TRAY_X, TOP_RIM, TRAY_WIDTH, height, TRAY_COLOUR);
    for (let i = 1; i <= 5; i++) {
      for (let y = TOP_RIM; y < TOP_RIM + height; y++) {
        const f = feltAt(y);
        const k = 1 - i / 6; // fades from near the tray's colour to the felt
        fillRect(board, TRAY_X - i, y, 1, 1, f.map((v, c) => Math.round(v + (TRAY_COLOUR[c] - v) * k)));
      }
    }

    const drawn = read(board, { trayTags: [rimToRimBox(TRAY_X, TRAY_WIDTH)] });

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

// ─────────────────────────────────────────────────────────────────────────────
// 7. THE TAG ON A POINT MUST BE THE WHOLE COLUMN
// ─────────────────────────────────────────────────────────────────────────────
//
// The contract for a point tag is its whole column: the tagged box must cover
// the triangle drawn in it and nothing of a neighbour's. `measureDrawnBoard`
// reports `pointMatch` = {runsOn, takesIn} | null (null when fewer than two
// points are tagged). A point's triangle is solid here — the measurement reads
// paint extent, not shape — but at a 40 px pitch inset 5 px a side, it leaves
// felt between columns: the felt the reader samples at x0 + 2 / x1 - 3, and the
// felt gap the quarter pattern in `pointTakesInNeighbour` needs. (The shared
// `makeBoard` is NOT reused: at its 20 px pitch a triangle inset far enough to
// leave felt at those samples does not reach the run-on walk, which starts
// RUN_ON_PX + 1 = 9 px past the box.)

const POINT_PITCH = 40;
/** Triangle inset each side: leaves felt at x0 + 2 and x1 - 3 of a column. */
const TRI_INSET = 5;
const POINT_CENTRES = [80, 120, 160, 200, 240];
const TOP_NUMS = [13, 14, 15, 16, 17];
const BOTTOM_NUMS = [7, 8, 9, 10, 11];
/** Two clearly distinct triangle colours, so a walk into a neighbour never matches the point's own paint. */
const COLOUR_A = [150, 90, 40];
const COLOUR_B = [40, 110, 150];

/** Paint a column's triangle as a solid block from `top` to `bottom` (exclusive bottom row). */
function drawTriangle(
  board: SyntheticBoard,
  centre: number,
  top: number,
  bottom: number,
  colour: number[],
): void {
  const x = centre - POINT_PITCH / 2 + TRI_INSET;
  const width = POINT_PITCH - 2 * TRI_INSET;
  fillRect(board, x, top, width, bottom - top, colour);
}

/**
 * A felt board with five points a side at a 40 px pitch. Every tag box IS the
 * whole column (rim to middle / middle to rim), so a golden board matches; each
 * case below moves ONE point's box. Adjacent triangles in a row differ in
 * colour, so a left/right walk into a neighbour never finds the point's own paint.
 */
function makePointBoard(): SyntheticBoard {
  const data = new Uint8ClampedArray(WIDTH * HEIGHT * 4);
  const board: SyntheticBoard = {
    width: WIDTH,
    height: HEIGHT,
    data,
    boardArea: { x: 0, y: 0, width: WIDTH, height: HEIGHT },
    points: [],
  };

  for (let y = 0; y < HEIGHT; y++) {
    fillRect(board, 0, y, WIDTH, 1, feltAt(y));
  }

  TOP_NUMS.forEach((num, index) => {
    board.points.push({
      num,
      x: POINT_CENTRES[index] - POINT_PITCH / 2,
      y: TOP_RIM,
      width: POINT_PITCH,
      height: MIDDLE_LINE - TOP_RIM,
    });
  });
  BOTTOM_NUMS.forEach((num, index) => {
    board.points.push({
      num,
      x: POINT_CENTRES[index] - POINT_PITCH / 2,
      y: MIDDLE_LINE,
      width: POINT_PITCH,
      height: BOTTOM_RIM - MIDDLE_LINE,
    });
  });

  TOP_NUMS.forEach((_num, index) => {
    drawTriangle(board, POINT_CENTRES[index], TOP_RIM, MIDDLE_LINE, index % 2 === 0 ? COLOUR_A : COLOUR_B);
  });
  BOTTOM_NUMS.forEach((_num, index) => {
    drawTriangle(board, POINT_CENTRES[index], MIDDLE_LINE, BOTTOM_RIM, index % 2 === 0 ? COLOUR_B : COLOUR_A);
  });

  return board;
}

/** Replace point 15's tag box (centre 160: an interior column, neighbours both sides). */
function retag15(board: SyntheticBoard, box: Omit<ReaderPoint, "num">): SyntheticBoard {
  board.points[board.points.findIndex((point) => point.num === 15)] = { num: 15, ...box };
  return board;
}

describe("measureDrawnBoard — a point's tag box matches its column", () => {
  it("does not take a button drawn across the middle of the columns for a triangle running on", () => {
    // Re-grade r9, saved build sel-c43f39c54f30c7b0 (2026-12-01): Double / Undo /
    // End Turn buttons drawn across points 12/11/10 under transparent point click
    // areas (the page's hit test sees the points on top). Real triangles narrow
    // toward the middle, so the button's paint beside a column never connects to
    // the rim; a triangle's always does.
    const board = makePointBoard();
    const depth = MIDDLE_LINE - TOP_RIM;
    // Repaint the top row as narrowing triangles (felt first, then each row narrower).
    fillRect(board, 0, TOP_RIM, WIDTH, depth, [0, 0, 0]);
    for (let y = TOP_RIM; y < MIDDLE_LINE; y++) fillRect(board, 0, y, WIDTH, 1, feltAt(y));
    TOP_NUMS.forEach((_num, index) => {
      const full = POINT_PITCH - 2 * TRI_INSET;
      for (let y = TOP_RIM; y < MIDDLE_LINE; y++) {
        const width = Math.max(2, Math.round(full * (1 - (y - TOP_RIM) / depth)));
        fillRect(board, POINT_CENTRES[index] - width / 2, y, width, 1, index % 2 === 0 ? COLOUR_A : COLOUR_B);
      }
    });
    // The buttons: two thin bars across columns 13-15, on the lines the run-on
    // test reads at half and three quarters of the column's depth; the triangles
    // still show above and between them.
    fillRect(board, 60, TOP_RIM + Math.round(depth * 0.5) - 2, 120, 5, [120, 110, 95]);
    fillRect(board, 60, TOP_RIM + Math.round(depth * 0.75) - 2, 120, 5, [120, 110, 95]);

    const drawn = read(board);

    // Every tag here is on its column: no point may be named (the previous reader
    // named 16 and 17 here, plain narrowing triangles beside the buttons' row).
    expect(drawn.pointMatch).not.toBeNull();
    expect(drawn.pointMatch!.runsOn).toEqual([]);
    expect(drawn.pointMatch!.takesIn).toEqual([]);
  });

  it("does not judge a point whose column the off tray is drawn over", () => {
    // Saved build sel-340e21a6ec08fefd (2026-11-30): the tray drawn over the last
    // column and part of the one before it; its paint running across their tag
    // boxes was told "the triangles on points 23, 24 … run on past their tagged
    // elements". A part drawn over the points is F32's to tell, not this contract's.
    const board = makePointBoard();
    const tray = { x: 205, y: TOP_RIM, width: 75, height: BOTTOM_RIM - TOP_RIM };
    fillRect(board, tray.x, tray.y, tray.width, tray.height, TRAY_COLOUR);

    const drawn = read(board, { trayTags: [tray] });

    expect(drawn.pointMatch).not.toBeNull();
    for (const num of [16, 17, 10, 11]) expect(drawn.pointMatch!.runsOn).not.toContain(num);
  });

  it("does not judge columns that show no triangle (a bare board, half of it under a side panel)", () => {
    // Saved build sel-fcd1b5977cff3b8f (2026-11-30): no triangles drawn and half
    // the columns under the side panel; every point was told "runs on".
    const board = makePointBoard();
    fillRect(board, 0, TOP_RIM, WIDTH, BOTTOM_RIM - TOP_RIM, [44, 24, 16]);
    fillRect(board, 180, TOP_RIM, WIDTH - 180, BOTTOM_RIM - TOP_RIM, [22, 33, 62]);

    const drawn = read(board);

    expect(drawn.pointMatch).not.toBeNull();
    expect(drawn.pointMatch!.runsOn).toEqual([]);
    expect(drawn.pointMatch!.takesIn).toEqual([]);
  });

  it("does not judge a point that another element is drawn over", () => {
    // Re-grade r8, saved build sel-c43f39c54f30c7b0 (2026-12-01): the Double /
    // Undo / End Turn buttons drawn over points 12/11/10 were told "the triangles
    // … run on past their tagged elements". The page's own hit test marks such a
    // point covered; the paint over it is not the triangle's.
    const board = retag15(makePointBoard(), {
      x: 160 - POINT_PITCH / 2,
      y: TOP_RIM,
      width: POINT_PITCH,
      height: 10,
    });
    board.points[board.points.findIndex((point) => point.num === 15)].covered = true;

    const drawn = read(board);

    expect(drawn.pointMatch).not.toBeNull();
    expect(drawn.pointMatch!.runsOn).not.toContain(15);
  });

  it("names a point whose tag is on the printed number — the triangle runs on past it", () => {
    // A 10 px strip at the very top of the column: the triangle runs on below it.
    const board = retag15(makePointBoard(), {
      x: 160 - POINT_PITCH / 2,
      y: TOP_RIM,
      width: POINT_PITCH,
      height: 10,
    });

    const drawn = read(board);

    expect(drawn.pointMatch).not.toBeNull();
    expect(drawn.pointMatch!.runsOn).toContain(15);
    expect(drawn.pointMatch!.takesIn).not.toContain(15);
  });

  it("names a point tagged on half its column — the triangle runs on past it", () => {
    const board = retag15(makePointBoard(), {
      x: 160 - POINT_PITCH / 2,
      y: TOP_RIM,
      width: POINT_PITCH / 2,
      height: MIDDLE_LINE - TOP_RIM,
    });

    const drawn = read(board);

    expect(drawn.pointMatch).not.toBeNull();
    expect(drawn.pointMatch!.runsOn).toContain(15);
    expect(drawn.pointMatch!.takesIn).not.toContain(15);
  });

  it("names a point tagged on a wrapper wider than its column — it takes in a neighbour's triangle", () => {
    // 1.5 pitches: wider than 1.25, so it is a takes-in fault and never walked.
    const board = retag15(makePointBoard(), {
      x: 160 - 0.75 * POINT_PITCH,
      y: TOP_RIM,
      width: 1.5 * POINT_PITCH,
      height: MIDDLE_LINE - TOP_RIM,
    });

    const drawn = read(board);

    expect(drawn.pointMatch).not.toBeNull();
    expect(drawn.pointMatch!.takesIn).toContain(15);
    expect(drawn.pointMatch!.runsOn).not.toContain(15);
  });

  it("names a point tagged on a box that covers a neighbour's base without being wider than the column", () => {
    // Shifted left so the box spans the left neighbour's base (130–134), the
    // felt gap (135–144) and its own base (145–174) — "paint, felt, paint" in
    // the quarter. 44 px is under 1.25 pitches, so the takes-in verdict here
    // comes from the quarter pattern, never the width branch. (A full 40 px box
    // cannot show it: its quarter is 11 px inclusive, one short of the
    // 1 + 10 felt + 1 the 5 px inset leaves between columns.)
    const board = retag15(makePointBoard(), {
      x: 160 - POINT_PITCH / 2 - 6,
      y: TOP_RIM,
      width: POINT_PITCH + 4,
      height: MIDDLE_LINE - TOP_RIM,
    });

    const drawn = read(board);

    expect(drawn.pointMatch).not.toBeNull();
    expect(drawn.pointMatch!.takesIn).toContain(15);
  });

  it("accepts a golden column — every tag is the whole column, neither list is non-empty", () => {
    const drawn = read(makePointBoard());

    expect(drawn.pointMatch).not.toBeNull();
    expect(drawn.pointMatch!.runsOn).toHaveLength(0);
    expect(drawn.pointMatch!.takesIn).toHaveLength(0);
  });

  /**
   * The same tags over a board striped from rim to rim, the triangles narrowing to
   * a tip as a real board's do: the stripes then show beside each triangle, inside
   * its column and past it, which a column of solid paint would hide.
   */
  function stripedPointBoard(): SyntheticBoard {
    const board = makePointBoard();
    for (let x = 0; x < WIDTH; x++) {
      fillRect(board, x, 0, 1, HEIGHT, Math.floor(x / 32) % 2 === 0 ? [20, 86, 58] : [58, 31, 92]);
    }
    const depth = 0.9 * (MIDDLE_LINE - TOP_RIM);
    for (let d = 0; d < depth; d++) {
      const half = (POINT_PITCH / 2 - TRI_INSET) * (1 - d / depth);
      POINT_CENTRES.forEach((centre, index) => {
        const x = Math.round(centre - half);
        const width = Math.max(1, Math.round(2 * half));
        fillRect(board, x, TOP_RIM + d, width, 1, index % 2 === 0 ? COLOUR_A : COLOUR_B);
        fillRect(board, x, BOTTOM_RIM - 1 - d, width, 1, index % 2 === 0 ? COLOUR_B : COLOUR_A);
      });
    }
    return board;
  }

  it("does not take a striped board's stripes for its triangles", () => {
    // Every tag is the whole column; only the board behind is striped. The stripes
    // stand apart from the felt as paint does, and points were told their triangles
    // run on past tags that were right. F30.boardcolours tells the stripes.
    const drawn = read(stripedPointBoard());

    expect(drawn.pointMatch).toEqual({ runsOn: [], takesIn: [] });
  });

  it.each([-12, -10, -8, 8, 10, 12])("names a point whose tag is moved %i px onto its neighbour on a plain board", (dx) => {
    // A fix for the striped board once read the box's own edges as the board's
    // background: a moved tag holds its neighbour's triangle there, so the fault
    // excused itself and nothing was told.
    const board = retag15(makePointBoard(), {
      x: 160 - POINT_PITCH / 2 + dx,
      y: TOP_RIM,
      width: POINT_PITCH,
      height: MIDDLE_LINE - TOP_RIM,
    });

    expect(read(board).pointMatch!.runsOn).toContain(15);
  });
});
