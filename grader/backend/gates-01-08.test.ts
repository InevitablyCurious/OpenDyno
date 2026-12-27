import { beforeAll, describe, expect, it } from "vitest";
import { answerPart, offerPart, onePerPart, type Race } from "../lib/cube-parts.ts";
import {
  api,
  debugRoll,
  debugSetState,
  describePosition,
  emptyPoints,
  getState,
  loadEngine,
  makeState,
  startServer,
  stopServer,
  movesInWords,
  sceneInWords,
  toPlay,
} from "../lib/harness.ts";

type Move = { from: number; to: number; die: number };
type Board = {
  points: number[];
  bar: { white: number; black: number };
  off: { white: number; black: number };
};

const STARTING_POINTS_EXPECTED = [
  0, -2, 0, 0, 0, 0, 5, 0, 3, 0, 0, 0, -5, 5, 0, 0, 0, -3, 0, -5, 0, 0, 0,
  0, 2, 0,
];

const norm = (ms: Move[]) => ms.map((m) => `${m.from}-${m.to}-${m.die}`).sort();

const bd = (
  pts: number[],
  bar = { white: 0, black: 0 },
  off = { white: 0, black: 0 },
): Board => ({ points: pts, bar, off });

// Imported by directive for parity with future gates that exercise debug HTTP routes.
void { startServer, stopServer, debugSetState, debugRoll, getState, api, makeState };

/**
 * A board a game can reach around the checkers a check is about: the rest of each
 * side borne off, and a side with nothing on the board keeps one checker on its
 * midpoint (white 13, black 12), so a told position reads like a game.
 */
function wholeGame(points: number[], bar: { white: number; black: number }): Board {
  const at = [...points];
  const count = (white: boolean): number =>
    at.reduce((n, v) => n + (white ? Math.max(v, 0) : Math.max(-v, 0)), 0) + (white ? bar.white : bar.black);
  if (at.every((v) => v <= 0) && at[13] === 0) at[13] = 1;
  if (at.every((v) => v >= 0) && at[12] === 0) at[12] = -1;
  return { points: at, bar: { ...bar }, off: { white: 15 - count(true), black: 15 - count(false) } };
}

describe("Backgammon backend gates 01-08", () => {
  let game: any;
  let ai: any;

  beforeAll(async () => {
    ({ game, ai } = await loadEngine());
    // ONLY the engine is asserted here. `loadEngine` guards `ai.ts` (a broken AI
    // yields `ai = null`), so a broken engine still fails this hook — correct —
    // while an import-time AI fault must NOT fail the engine gates G01–G08.
    // An AI gate that touches `ai.*` (G40) fails on its own at the AI grade.
    expect(game).toBeTruthy();
  });

  it("[G01] REQ-INIT — initial position", () => {
    // Each assertion names its aspect, so the model hears which part of a new
    // game is wrong (harness/adapters/challenge/feedback.py _ASPECT_RE), not a
    // list of everything this gate happens to check.
    const PIECES = "[aspect: pieces] [needs: G40]";
    const SETUP = "[aspect: setup] [needs: G40]";
    const points = game.startingPoints();

    expect(points, PIECES).toEqual(STARTING_POINTS_EXPECTED);

    const state = game.createGame("medium");
    expect(state.turn, SETUP).toBe("white");
    expect(state.phase, SETUP).toBe("openingRoll");
    expect(state.cube, SETUP).toEqual({ value: 1, owner: null });
    expect(state.bar, PIECES).toEqual({ white: 0, black: 0 });
    expect(state.off, PIECES).toEqual({ white: 0, black: 0 });
    expect(state.difficulty, SETUP).toBe("medium");
    expect(state.winner, SETUP).toBeNull();
    expect(state.points, PIECES).toEqual(game.startingPoints());
    expect(state.points, PIECES).toEqual(STARTING_POINTS_EXPECTED);

    expect(game.opponent("white"), "[aspect: opponent] [needs: G40]").toBe("black");
    expect(game.opponent("black"), "[aspect: opponent] [needs: G40]").toBe("white");

    const FRESH = "[aspect: fresh] [needs: G40]";
    expect(state.score, FRESH + " the score came back " + JSON.stringify(state.score)).toEqual({ white: 0, black: 0 });
    expect(state.pointsWon, FRESH + " pointsWon came back " + String(state.pointsWon)).toBe(0);
    expect(state.gamesPlayed, FRESH + " gamesPlayed came back " + String(state.gamesPlayed)).toBe(0);
    expect(state.turnOver, FRESH + " turnOver came back " + String(state.turnOver)).toBe(false);
  });

  it("[G02] REQ-PIP — pip count", () => {
    // THE OPENING POSITION ONLY. This is a stage-2 check ("a new game looks
    // right"), and its complaint describes a fresh board. It used to also count
    // bar positions and a nearly finished game; once the opening was fixed the
    // model kept being told the fresh board was wrong while the failure was on
    // the bar (run 1789655638). Bar counts live in [E06], stage 4. The nearly
    // finished case added nothing: the opening already tests both formulas.
    // The STANDARD opening, not the build's own: a build that sets up the wrong
    // position counts its own board right, and the player sees pip counts that
    // add up for the pieces shown — the setup is G01's complaint, not a second
    // one here (run 1790349319: 139/178 on a wrong opening, told as "doesn't
    // add up").
    const start = bd([...STARTING_POINTS_EXPECTED], { white: 0, black: 0 }, { white: 0, black: 0 });
    expect(game.pipCount(start, "white"), "[needs: G40] pip count for white on the starting position is 167").toBe(167);
    expect(game.pipCount(start, "black"), "[needs: G40] pip count for black on the starting position is 167").toBe(167);
  });

  it("[G03] REQ-DICE — dice → moves", () => {
    const start = bd([...game.startingPoints()], { white: 0, black: 0 }, { white: 0, black: 0 });

    // One complaint per fault (the operator, 2026-09-24): a broken double must not be
    // told as a broken plain roll too, nor the other way round.
    expect(game.maxPlies(start, "white", [3, 3, 3, 3]), "[aspect: doublemoves] [needs: G40]").toBe(4);
    expect(game.maxPlies(start, "white", [3, 1]), "[aspect: plainmoves] [needs: G40]").toBe(2);
    expect(game.maxPlies(start, "black", [6, 6, 6, 6]), "[aspect: doublemoves] [needs: G40]").toBe(4);
  });

  it("[G04] REQ-MOVES — legal-move generation (blocked points)", () => {
    const pts = emptyPoints();
    pts[8] = 1;
    pts[5] = -2;
    pts[11] = -2; // block both 8−3 and 8+3 so this check isolates "blocked" from white direction
    const board = bd(pts);

    const blocked = game.singleMoves(board, "white", 3) as Move[];
    expect(norm(blocked), `[needs: G40] your engine offers ${movesInWords(blocked)} for white's 3 with both landing points blocked`).toEqual(norm([]));

    // Black: a checker on 15 with a 3 must not land on 18 when white holds it with two.
    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };
    const blackPts = emptyPoints();
    blackPts[15] = -1;
    blackPts[18] = 2;
    const blackBoard = bd(blackPts);
    const blackBlocked = safe(() => game.singleMoves(blackBoard, "black", 3), []) as Move[];
    const blackPos = describePosition(blackBoard).replace(/; dice left none$/, "");
    expect(
      blackBlocked.some((m) => m.from === 15 && m.to === 18),
      `[aspect: black] [needs: G40] with ${blackPos}, and ${toPlay("black", [3])}, your engine offers the move 15 to 18`,
    ).toBe(false);
  });

  it("[G17] REQ-MOVES — legal-move generation (hits)", () => {
    const pts = emptyPoints();
    pts[8] = 1;
    pts[6] = -1;
    const board = bd(pts);

    const hit = game.singleMoves(board, "white", 2) as Move[];
    expect(norm(hit), `[needs: G40] your engine offers ${movesInWords(hit)} for white's 2 against the lone black checker on 6`).toEqual(norm([{ from: 8, to: 6, die: 2 }]));

    // Black: a checker on 15 with a 3 hits a lone white on 18 — the move is offered,
    // applyMove returns true, and the white checker ends on the bar.
    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };
    const blackPts = emptyPoints();
    blackPts[15] = -1;
    blackPts[18] = 1;
    const blackBoard = bd(blackPts);
    const blackHits = safe(() => game.singleMoves(blackBoard, "black", 3), []) as Move[];
    const blackPos = describePosition(blackBoard).replace(/; dice left none$/, "");
    expect(
      blackHits.some((m) => m.from === 15 && m.to === 18 && m.die === 3),
      `[aspect: black] [needs: G40] with ${blackPos}, and ${toPlay("black", [3])}, your engine offers no move 15 to 18`,
    ).toBe(true);

    const hitBoard = safe(() => game.cloneBoard(blackBoard), blackBoard);
    const hitResult = safe(() => game.applyMove(hitBoard, "black", { from: 15, to: 18, die: 3 }), false);
    expect(
      hitResult === true,
      `[aspect: black] [needs: G40] with ${blackPos}, and ${toPlay("black", [3])}, your engine plays 15 to 18 and does not hit`,
    ).toBe(true);
    expect(
      hitBoard.bar.white === 1,
      `[aspect: black] [needs: G40] with ${blackPos}, and ${toPlay("black", [3])}, your engine plays 15 to 18 and the white checker does not reach the bar`,
    ).toBe(true);
  });

  it("[G18] REQ-MOVES — legal-move generation (die 6 from the outer points)", () => {
    // Move-generation for the opening roll's die 6, isolated from the bear-off
    // precondition: the home board is empty, so a 6 moves only the OUTER
    // checkers (points 24, 13, 8). "Point 6 must not bear off before all
    // checkers are home" is G09's rule (stage 5), not this check's — asserting
    // it here made the bear-off-before-home mutation (M18) fire at stage 3
    // with the "opening-6 blocked checkers" symptom instead of G09's true one.
    const pts = emptyPoints();
    pts[24] = 2;
    pts[13] = 5;
    pts[8] = 3;
    const board = bd(pts);
    const dieSixMoves = game.singleMoves(board, "white", 6) as Move[];
    const fromValues = [...new Set(dieSixMoves.map((m) => m.from))].sort((a, b) => a - b);

    expect(fromValues, `[needs: G40] your engine offers a 6 from points ${fromValues.join(", ") || "none"} for white`).toEqual([8, 13, 24]);
    // Every 6 lands on the board — lost by accident in 62b6bbe (2026-09-24) while
    // checks.json and G18's line still promised it (2026-11-21 audit; the operator 11-23).
    expect(dieSixMoves.every((m) => m.to >= 1 && m.to <= 24), `[needs: G40] your engine offers ${movesInWords(dieSixMoves)} for white's 6`).toBe(true);
  });

  it("[G45] REQ-MOVES — each side travels its own way round", () => {
    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };

    // White: a checker on 15 with a 3 must offer 15→12 and never 15→18.
    const whitePts = emptyPoints();
    whitePts[15] = 1;
    const whiteBoard = bd(whitePts);
    const whiteMoves = safe(() => game.singleMoves(whiteBoard, "white", 3), []) as Move[];
    const whitePos = describePosition(whiteBoard).replace(/; dice left none$/, "");
    expect(
      !whiteMoves.some((m) => m.from === 15 && m.to === 18),
      `[aspect: white] [needs: G40] with ${whitePos}, and ${toPlay("white", [3])}, your engine offers the move 15 to 18`,
    ).toBe(true);
    expect(
      whiteMoves.some((m) => m.from === 15 && m.to === 12 && m.die === 3),
      `[aspect: white] [needs: G40] with ${whitePos}, and ${toPlay("white", [3])}, your engine offers no move 15 to 12`,
    ).toBe(true);

    // Black: a checker on 15 with a 3 must offer 15→18 and never 15→12.
    const blackPts = emptyPoints();
    blackPts[15] = -1;
    const blackBoard = bd(blackPts);
    const blackMoves = safe(() => game.singleMoves(blackBoard, "black", 3), []) as Move[];
    const blackPos = describePosition(blackBoard).replace(/; dice left none$/, "");
    expect(
      !blackMoves.some((m) => m.from === 15 && m.to === 12),
      `[aspect: black] [needs: G40] with ${blackPos}, and ${toPlay("black", [3])}, your engine offers the move 15 to 12`,
    ).toBe(true);
    expect(
      blackMoves.some((m) => m.from === 15 && m.to === 18 && m.die === 3),
      `[aspect: black] [needs: G40] with ${blackPos}, and ${toPlay("black", [3])}, your engine offers no move 15 to 18`,
    ).toBe(true);
  });

  it("[G46] REQ-MOVES — landing on your own point", () => {
    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };

    // White: a checker on 15 with a 3 must land on a point white holds. 12 and 18 each
    // hold two white checkers, so a correct engine lands on an own point in EITHER direction
    // and only a genuine refusal to land on own checkers fails — this isolates "land on your
    // own point" from direction and also covers landing on a point holding 2+ own checkers.
    const whitePts = emptyPoints();
    whitePts[15] = 1;
    whitePts[12] = 2;
    whitePts[18] = 2;
    const whiteBoard = bd(whitePts);
    const whiteMoves = safe(() => game.singleMoves(whiteBoard, "white", 3), []) as Move[];
    const whitePos = describePosition(whiteBoard).replace(/; dice left none$/, "");
    expect(
      whiteMoves.some((m) => m.from === 15 && m.die === 3 && (m.to === 12 || m.to === 18)),
      `[aspect: white] [needs: G40] with ${whitePos}, and ${toPlay("white", [3])}, your engine offers no move 15 to 12 or 18`,
    ).toBe(true);

    // Black: a checker on 15 with a 3 must land on a point black holds. 12 and 18 each
    // hold two black checkers, so a correct engine lands on an own point in EITHER direction
    // and only a genuine refusal to land on own checkers fails — this isolates "land on your
    // own point" from direction and also covers landing on a point holding 2+ own checkers.
    const blackPts = emptyPoints();
    blackPts[15] = -1;
    blackPts[12] = -2;
    blackPts[18] = -2;
    const blackBoard = bd(blackPts);
    const blackMoves = safe(() => game.singleMoves(blackBoard, "black", 3), []) as Move[];
    const blackPos = describePosition(blackBoard).replace(/; dice left none$/, "");
    expect(
      blackMoves.some((m) => m.from === 15 && m.die === 3 && (m.to === 12 || m.to === 18)),
      `[aspect: black] [needs: G40] with ${blackPos}, and ${toPlay("black", [3])}, your engine offers no move 15 to 12 or 18`,
    ).toBe(true);
  });

  it("[G06] REQ-BAR — bar re-entry + blocked pass", () => {
    const entryPts = emptyPoints();
    entryPts[10] = -1;
    entryPts[8] = 1;
    const entryBoard = wholeGame(entryPts, { white: 1, black: 0 });

    // Which fault, told as the player meets it: no way back in at all, or a way
    // back in on the wrong point. Only the bar piece's own moves are judged
    // here — whether other pieces may move while one waits on the bar is E05's
    // alone. Run 1790633807's bar piece came in at the wrong end (a 2 entered
    // on point 2, not 23) and was told "the game let me play other pieces";
    // run 1794859708's did the same while its page kept the other pieces still,
    // and the "other pieces" line, asserted first here, hid the wrong point a
    // player could see.
    const barMoves = (game.singleMoves(entryBoard, "white", 2) as Move[]).filter((m) => m.from === 0);
    expect(barMoves.length, `[aspect: noentry] [needs: G40] your engine offers no way in off the bar — ${sceneInWords(entryBoard, "white", [2])}`).toBeGreaterThan(0);
    expect(norm(barMoves), `[aspect: white] [needs: G40] your engine offers ${movesInWords(barMoves)} — ${sceneInWords(entryBoard, "white", [2])}`).toEqual(
      norm([{ from: 0, to: 23, die: 2 }]),
    );

    const blockedPts = emptyPoints();
    blockedPts[23] = -2;
    blockedPts[21] = -2;
    const blockedBoard = wholeGame(blockedPts, { white: 1, black: 0 });

    // The bar piece's own moves only, as above: other pieces moving is E05's.
    const barredIn = (game.legalMovesNow(blockedBoard, "white", [2, 4]) as Move[]).filter((m) => m.from === 0);
    expect(barredIn, `[aspect: blocked] [needs: G40] your engine offers ${movesInWords(barredIn)} — ${sceneInWords(blockedBoard, "white", [2, 4])}`).toEqual([]);

    // Black and white entry points: a checker on the bar comes back in on the
    // die's own point for black (1..6), and 25 minus the die for white (19..24).
    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };
    for (const d of [1, 5, 6]) {
      const bPts = emptyPoints();
      const bBoard = wholeGame(bPts, { white: 0, black: 1 });
      const bPos = describePosition(bBoard).replace(/; dice left none$/, "");
      const bMoves = safe(
        () => (game.singleMoves(bBoard, "black", d) as Move[]).filter((m) => m.from === 0),
        [],
      );
      expect(
        norm(bMoves),
        `[aspect: black] [needs: G40] your engine offers ${movesInWords(bMoves)} — with ${bPos}, and ${toPlay("black", [d])}`,
      ).toEqual(norm([{ from: 0, to: d, die: d }]));
    }
    for (const d of [1, 5, 6]) {
      const wPts = emptyPoints();
      const wBoard = wholeGame(wPts, { white: 1, black: 0 });
      const wPos = describePosition(wBoard).replace(/; dice left none$/, "");
      const wMoves = safe(
        () => (game.singleMoves(wBoard, "white", d) as Move[]).filter((m) => m.from === 0),
        [],
      );
      expect(
        norm(wMoves),
        `[aspect: white] [needs: G40] your engine offers ${movesInWords(wMoves)} — with ${wPos}, and ${toPlay("white", [d])}`,
      ).toEqual(norm([{ from: 0, to: 25 - d, die: d }]));
    }

    // Entering onto your own point is legal, for both sides.
    const ownW = emptyPoints();
    ownW[23] = 1;
    const ownWBoard = wholeGame(ownW, { white: 1, black: 0 });
    const ownWPos = describePosition(ownWBoard).replace(/; dice left none$/, "");
    const ownWMoves = safe(
      () => (game.singleMoves(ownWBoard, "white", 2) as Move[]).filter((m) => m.from === 0),
      [],
    );
    expect(
      ownWMoves.some((m) => m.to === 23),
      `[aspect: ownpoint] [needs: G40] with ${ownWPos}, and ${toPlay("white", [2])}, your engine offers no way in onto its own point 23`,
    ).toBe(true);
    const ownB = emptyPoints();
    ownB[2] = -1;
    const ownBBoard = wholeGame(ownB, { white: 0, black: 1 });
    const ownBPos = describePosition(ownBBoard).replace(/; dice left none$/, "");
    const ownBMoves = safe(
      () => (game.singleMoves(ownBBoard, "black", 2) as Move[]).filter((m) => m.from === 0),
      [],
    );
    expect(
      ownBMoves.some((m) => m.to === 2),
      `[aspect: ownpoint] [needs: G40] with ${ownBPos}, and ${toPlay("black", [2])}, your engine offers no way in onto its own point 2`,
    ).toBe(true);

    // Entering onto a lone opposing checker hits it, for both sides.
    const hitW = emptyPoints();
    hitW[23] = -1;
    const hitWBoard = wholeGame(hitW, { white: 1, black: 0 });
    const hitWPos = describePosition(hitWBoard).replace(/; dice left none$/, "");
    const hitWMoves = safe(
      () => (game.singleMoves(hitWBoard, "white", 2) as Move[]).filter((m) => m.from === 0),
      [],
    );
    expect(
      hitWMoves.some((m) => m.to === 23),
      `[aspect: hit] [needs: G40] with ${hitWPos}, and ${toPlay("white", [2])}, your engine offers no way in onto the lone checker on 23`,
    ).toBe(true);
    const hitWClone = safe(() => game.cloneBoard(hitWBoard), hitWBoard);
    const hitWResult = safe(() => game.applyMove(hitWClone, "white", { from: 0, to: 23, die: 2 }), false);
    expect(
      hitWResult === true,
      `[aspect: hit] [needs: G40] with ${hitWPos}, and ${toPlay("white", [2])}, your engine enters on 23 and does not hit`,
    ).toBe(true);
    expect(
      hitWClone.bar.black === 1,
      `[aspect: hit] [needs: G40] with ${hitWPos}, and ${toPlay("white", [2])}, your engine enters on 23 and the black checker does not reach the bar`,
    ).toBe(true);
    const hitB = emptyPoints();
    hitB[2] = 1;
    const hitBBoard = wholeGame(hitB, { white: 0, black: 1 });
    const hitBPos = describePosition(hitBBoard).replace(/; dice left none$/, "");
    const hitBMoves = safe(
      () => (game.singleMoves(hitBBoard, "black", 2) as Move[]).filter((m) => m.from === 0),
      [],
    );
    expect(
      hitBMoves.some((m) => m.to === 2),
      `[aspect: hit] [needs: G40] with ${hitBPos}, and ${toPlay("black", [2])}, your engine offers no way in onto the lone checker on 2`,
    ).toBe(true);
    const hitBClone = safe(() => game.cloneBoard(hitBBoard), hitBBoard);
    const hitBResult = safe(() => game.applyMove(hitBClone, "black", { from: 0, to: 2, die: 2 }), false);
    expect(
      hitBResult === true,
      `[aspect: hit] [needs: G40] with ${hitBPos}, and ${toPlay("black", [2])}, your engine enters on 2 and does not hit`,
    ).toBe(true);
    expect(
      hitBClone.bar.white === 1,
      `[aspect: hit] [needs: G40] with ${hitBPos}, and ${toPlay("black", [2])}, your engine enters on 2 and the white checker does not reach the bar`,
    ).toBe(true);

    // Boundary: five of six entry points blocked and the sixth holding a single
    // opponent is NOT a shut-out — the entry is still offered.
    const edgeW = emptyPoints();
    for (let p = 19; p <= 24; p += 1) edgeW[p] = -2;
    edgeW[23] = -1;
    const edgeWBoard = wholeGame(edgeW, { white: 1, black: 0 });
    const edgeWPos = describePosition(edgeWBoard).replace(/; dice left none$/, "");
    const edgeWMoves = safe(
      () => (game.singleMoves(edgeWBoard, "white", 2) as Move[]).filter((m) => m.from === 0),
      [],
    );
    expect(
      edgeWMoves.some((m) => m.to === 23),
      `[aspect: hit] [needs: G40] with ${edgeWPos}, and ${toPlay("white", [2])}, your engine offers no way in onto the lone checker on 23`,
    ).toBe(true);
    const edgeB = emptyPoints();
    for (let p = 1; p <= 6; p += 1) edgeB[p] = 2;
    edgeB[2] = 1;
    const edgeBBoard = wholeGame(edgeB, { white: 0, black: 1 });
    const edgeBPos = describePosition(edgeBBoard).replace(/; dice left none$/, "");
    const edgeBMoves = safe(
      () => (game.singleMoves(edgeBBoard, "black", 2) as Move[]).filter((m) => m.from === 0),
      [],
    );
    expect(
      edgeBMoves.some((m) => m.to === 2),
      `[aspect: hit] [needs: G40] with ${edgeBPos}, and ${toPlay("black", [2])}, your engine offers no way in onto the lone checker on 2`,
    ).toBe(true);
  });

  it("[G07] REQ-HIT — hitting → bar", () => {
    const pts = emptyPoints();
    pts[8] = 1;
    pts[5] = -1;
    const board = bd(pts);

    const hit = game.applyMove(board, "white", { from: 8, to: 5, die: 3 });
    expect(hit, "[needs: G40] after the hit the move is reported as a hit").toBe(true);
    expect(board.points[5], "[needs: G40] after the hit white is on that point").toBe(1);
    expect(board.bar.black, "[needs: G40] after the hit the black checker is on the bar").toBe(1);
    expect(board.points[8], "[needs: G40] after the hit the point white left is empty").toBe(0);
  });

  // [G40] THE CONTRACT'S NAMED FUNCTIONS, judged first (stage 1) and told by the
  // team with each function's name and the brief's rule (the operator, 2026-11-23: "an
  // untold check should never be untold … these checks should fall under
  // conformance"). They were [untold] — scored, never told — and an untold
  // failure left alone blocked sign-off behind "something is still broken" (run
  // 1795435505 a2). Told as gameplay faults they misled (2026-11-03: G12's "takes
  // and refuses at the wrong moments"); told as the contract, they name exactly
  // what to change.
  it("[G40] REQ-CONTRACT — the brief's named engine and AI functions answer as it writes them", () => {
    // allInHome: true only when all 15 of the side's pieces are home or off.
    const allHomePts = emptyPoints();
    allHomePts[3] = 2;
    allHomePts[22] = -1;
    const allHome = bd(allHomePts, { white: 0, black: 0 }, { white: 13, black: 14 });
    expect(game.allInHome(allHome, "white"), "[aspect: allinhome] allInHome(board, \"white\") answers false with all 15 white pieces home (2 on point 3, 13 off)").toBe(true);
    const outsidePts = emptyPoints();
    outsidePts[3] = 1;
    outsidePts[8] = 1;
    outsidePts[22] = -1;
    const outside = bd(outsidePts, { white: 0, black: 0 }, { white: 13, black: 14 });
    expect(game.allInHome(outside, "white"), "[aspect: allinhome] allInHome(board, \"white\") answers true with a white piece on point 8, outside its home board").toBe(false);
    const barPts = emptyPoints();
    barPts[2] = 1;
    barPts[22] = -1;
    const onBar = bd(barPts, { white: 1, black: 0 }, { white: 13, black: 14 });
    expect(game.allInHome(onBar, "white"), "[aspect: allinhome] allInHome(board, \"white\") answers true with a white piece on the bar").toBe(false);

    // Black: all 15 black pieces home (19..24) or off; white filler is off the home.
    const allHomeBlackPts = emptyPoints();
    allHomeBlackPts[21] = -2;
    allHomeBlackPts[24] = -1;
    const allHomeBlack = bd(allHomeBlackPts, { white: 0, black: 0 }, { white: 15, black: 12 });
    expect(game.allInHome(allHomeBlack, "black"), "[aspect: allinhome] allInHome(board, \"black\") answers false with all 15 black pieces home (2 on point 21, 1 on point 24, 12 off)").toBe(true);
    const outsideBlackPts = emptyPoints();
    outsideBlackPts[8] = -1;
    outsideBlackPts[21] = -2;
    const outsideBlack = bd(outsideBlackPts, { white: 0, black: 0 }, { white: 15, black: 12 });
    expect(game.allInHome(outsideBlack, "black"), "[aspect: allinhome] allInHome(board, \"black\") answers true with a black piece on point 8, outside its home board").toBe(false);
    const barBlackPts = emptyPoints();
    barBlackPts[21] = -2;
    const onBarBlack = bd(barBlackPts, { white: 0, black: 1 }, { white: 15, black: 12 });
    expect(game.allInHome(onBarBlack, "black"), "[aspect: allinhome] allInHome(board, \"black\") answers true with a black piece on the bar").toBe(false);

    // The cube functions: the take is (board, player, difficulty), and both answer
    // in the brief's two words.
    expect(ai.shouldAiAccept.length, `[aspect: arity] shouldAiAccept is declared with ${ai.shouldAiAccept.length} parameters`).toBe(3);
    const evenPts = emptyPoints();
    evenPts[6] = 5;
    evenPts[19] = -5;
    const even = bd(evenPts, { white: 0, black: 0 }, { white: 10, black: 10 });
    const words = ["double", "no-double"];
    for (const difficulty of ["easy", "medium", "hard"] as const) {
      const take = String(ai.shouldAiAccept(even, "black", difficulty)?.action);
      expect(words, `[aspect: words] shouldAiAccept answered "${take}" on ${difficulty}`).toContain(take);
      const offer = String(ai.shouldAiDouble(even, "black", { value: 1, owner: null }, difficulty)?.action);
      expect(words, `[aspect: words] shouldAiDouble answered "${offer}" on ${difficulty}`).toContain(offer);
    }

    // Each named function answers in the shape the brief writes it — judged by the
    // call's return (never a throw), with the measured answer in the message.
    const show = (x: unknown): string => {
      try {
        if (x === undefined) return "undefined";
        if (x === null) return "null";
        if (typeof x === "string") return JSON.stringify(x);
        if (typeof x === "number" || typeof x === "boolean") return String(x);
        return JSON.stringify(x);
      } catch {
        return "<unrenderable>";
      }
    };
    const cap = <T,>(f: () => T): { value: T | undefined; threw: string | null } => {
      try {
        return { value: f(), threw: null };
      } catch (e) {
        return { value: undefined, threw: (e as Error)?.message ?? String(e) };
      }
    };

    const o = cap(() => game.opponent("white"));
    expect(o.threw === null && o.value === "black", `[aspect: opponent] ${o.threw ? `opponent threw: ${o.threw}` : `opponent("white") returned ${show(o.value)}`}`).toBe(true);

    const sp = cap(() => game.startingPoints());
    expect(sp.threw === null && Array.isArray(sp.value) && (sp.value as any[]).length === 26, `[aspect: startingpoints] ${sp.threw ? `startingPoints threw: ${sp.threw}` : `startingPoints() returned ${show(sp.value)}`}`).toBe(true);

    const cg = cap(() => game.createGame("medium"));
    const cgv: any = cg.value;
    expect(cg.threw === null && cgv && typeof cgv === "object" && Array.isArray(cgv.points) && typeof cgv.bar === "object" && typeof cgv.off === "object" && typeof cgv.turn === "string" && typeof cgv.cube === "object", `[aspect: creategame] ${cg.threw ? `createGame threw: ${cg.threw}` : `createGame("medium") returned ${show(cg.value)}`}`).toBe(true);

    const cbPts = emptyPoints();
    cbPts[8] = 1;
    const cb = bd(cbPts);
    const cl = cap(() => game.cloneBoard(cb));
    const clv: any = cl.value;
    expect(cl.threw === null && clv && typeof clv === "object" && Array.isArray(clv.points) && typeof clv.bar === "object" && typeof clv.off === "object", `[aspect: cloneboard] ${cl.threw ? `cloneBoard threw: ${cl.threw}` : `cloneBoard(board) returned ${show(cl.value)}`}`).toBe(true);

    const smPts = emptyPoints();
    smPts[8] = 1;
    smPts[5] = -1;
    const smB = bd(smPts);
    const sm = cap(() => game.singleMoves(smB, "white", 3));
    const isMoveArray = (v: any) => Array.isArray(v) && v.every((m: any) => m && typeof m === "object" && Number.isFinite(m.from) && Number.isFinite(m.to) && Number.isFinite(m.die));
    expect(sm.threw === null && isMoveArray(sm.value), `[aspect: singlemoves] ${sm.threw ? `singleMoves threw: ${sm.threw}` : `singleMoves(board, "white", 3) returned ${show(sm.value)}`}`).toBe(true);

    const amPts = emptyPoints();
    amPts[8] = 1;
    amPts[5] = -1;
    const amB = bd(amPts);
    const amc = cap(() => game.cloneBoard(amB));
    const am = cap(() => game.applyMove(amc.value as any, "white", { from: 8, to: 5, die: 3 }));
    expect(am.threw === null && typeof am.value === "boolean", `[aspect: applymove] ${am.threw ? `applyMove threw: ${am.threw}` : `applyMove returned ${show(am.value)} for a hit`}`).toBe(true);

    const mpPts = emptyPoints();
    mpPts[8] = 1;
    const mpB = bd(mpPts);
    const mp = cap(() => game.maxPlies(mpB, "white", [3, 1]));
    expect(mp.threw === null && typeof mp.value === "number", `[aspect: maxplies] ${mp.threw ? `maxPlies threw: ${mp.threw}` : `maxPlies(board, "white", [3, 1]) returned ${show(mp.value)}`}`).toBe(true);

    const lnPts = emptyPoints();
    lnPts[8] = 1;
    const lnB = bd(lnPts);
    const ln = cap(() => game.legalMovesNow(lnB, "white", [3, 1]));
    expect(ln.threw === null && isMoveArray(ln.value), `[aspect: legalmovesnow] ${ln.threw ? `legalMovesNow threw: ${ln.threw}` : `legalMovesNow(board, "white", [3, 1]) returned ${show(ln.value)}`}`).toBe(true);

    const asPts = emptyPoints();
    asPts[8] = 1;
    const asB = bd(asPts);
    const as = cap(() => game.allSequences(asB, "white", [3, 1]));
    const isSeqArray = (v: any) => Array.isArray(v) && v.every((s: any) => s && typeof s === "object" && typeof s.board === "object" && Array.isArray(s.moves));
    expect(as.threw === null && isSeqArray(as.value), `[aspect: allsequences] ${as.threw ? `allSequences threw: ${as.threw}` : `allSequences(board, "white", [3, 1]) returned ${show(as.value)}`}`).toBe(true);

    const pcPts = emptyPoints();
    pcPts[8] = 1;
    const pcB = bd(pcPts);
    const pc = cap(() => game.pipCount(pcB, "white"));
    expect(pc.threw === null && typeof pc.value === "number", `[aspect: pipcount] ${pc.threw ? `pipCount threw: ${pc.threw}` : `pipCount(board, "white") returned ${show(pc.value)}`}`).toBe(true);

    const cwPts = emptyPoints();
    const cwB = bd(cwPts, { white: 0, black: 0 }, { white: 15, black: 0 });
    const cw = cap(() => game.checkWin(cwB, "white"));
    const cwv: any = cw.value;
    expect(cw.threw === null && cwv && typeof cwv === "object" && typeof cwv.won === "boolean" && (cwv.type === null || typeof cwv.type === "string"), `[aspect: checkwin] ${cw.threw ? `checkWin threw: ${cw.threw}` : `checkWin(board, "white") returned ${show(cw.value)}`}`).toBe(true);

    const cmPts = emptyPoints();
    cmPts[8] = 1;
    cmPts[5] = -1;
    const cmB = bd(cmPts);
    const cm = cap(() => ai.chooseMoves(cmB, "white", [3], "medium"));
    const cmv: any = cm.value;
    expect(cm.threw === null && cmv && typeof cmv === "object" && Array.isArray(cmv.moves) && typeof cmv.board === "object", `[aspect: choosemoves] ${cm.threw ? `chooseMoves threw: ${cm.threw}` : `chooseMoves(board, "white", [3], "medium") returned ${show(cm.value)}`}`).toBe(true);

    const wpPts = emptyPoints();
    wpPts[8] = 1;
    const wpB = bd(wpPts);
    const wp = cap(() => ai.winProbability(wpB, "white"));
    expect(wp.threw === null && typeof wp.value === "number", `[aspect: winprobability] ${wp.threw ? `winProbability threw: ${wp.threw}` : `winProbability(board, "white") returned ${show(wp.value)}`}`).toBe(true);

    const sdPts = emptyPoints();
    sdPts[6] = 5;
    sdPts[19] = -5;
    const sdB = bd(sdPts, { white: 0, black: 0 }, { white: 10, black: 10 });
    const sd = cap(() => ai.shouldAiDouble(sdB, "black", { value: 1, owner: null }, "medium"));
    const sdv: any = sd.value;
    expect(sd.threw === null && sdv && typeof sdv === "object" && typeof sdv.action === "string" && typeof sdv.reasoning === "string", `[aspect: shouldaidouble] ${sd.threw ? `shouldAiDouble threw: ${sd.threw}` : `shouldAiDouble(board, "black", ...) returned ${show(sd.value)}`}`).toBe(true);

    const saPts = emptyPoints();
    saPts[6] = 5;
    saPts[19] = -5;
    const saB = bd(saPts, { white: 0, black: 0 }, { white: 10, black: 10 });
    const sa = cap(() => ai.shouldAiAccept(saB, "black", "medium"));
    const sav: any = sa.value;
    expect(sa.threw === null && sav && typeof sav === "object" && typeof sav.action === "string" && typeof sav.reasoning === "string", `[aspect: shouldaiaccept] ${sa.threw ? `shouldAiAccept threw: ${sa.threw}` : `shouldAiAccept(board, "black", "medium") returned ${show(sa.value)}`}`).toBe(true);

    // checkWin: all four return paths for both colours, each asserting the
    // returned object's `won` and `type` fields (a dropped/renamed field fails).
    const expectWin = (
      b: Board,
      side: "white" | "black",
      won: boolean,
      type: "single" | "gammon" | "backgammon" | null,
    ) => {
      const r = cap(() => game.checkWin(b, side));
      expect(
        r.threw === null &&
          r.value &&
          typeof r.value.won === "boolean" &&
          r.value.won === won &&
          r.value.type === type,
        `[aspect: checkwin] checkWin(board, "${side}") returned ${show(r.value)}`,
      ).toBe(true);
    };

    // not-won: the side has 14 off, one still on the board.
    const cwNotWonWhitePts = emptyPoints();
    cwNotWonWhitePts[6] = 1;
    expectWin(bd(cwNotWonWhitePts, { white: 0, black: 0 }, { white: 14, black: 15 }), "white", false, null);
    const cwNotWonBlackPts = emptyPoints();
    cwNotWonBlackPts[19] = -1;
    expectWin(bd(cwNotWonBlackPts, { white: 0, black: 0 }, { white: 15, black: 14 }), "black", false, null);

    // single: winner off 15, loser off > 0.
    const cwSingleWhitePts = emptyPoints();
    cwSingleWhitePts[19] = -1;
    expectWin(bd(cwSingleWhitePts, { white: 0, black: 0 }, { white: 15, black: 14 }), "white", true, "single");
    const cwSingleBlackPts = emptyPoints();
    cwSingleBlackPts[6] = 1;
    expectWin(bd(cwSingleBlackPts, { white: 0, black: 0 }, { white: 14, black: 15 }), "black", true, "single");

    // gammon: winner off 15, loser off 0, loser not on bar and not in winner's home.
    const cwGammonWhitePts = emptyPoints();
    cwGammonWhitePts[12] = -15;
    expectWin(bd(cwGammonWhitePts, { white: 0, black: 0 }, { white: 15, black: 0 }), "white", true, "gammon");
    const cwGammonBlackPts = emptyPoints();
    cwGammonBlackPts[12] = 15;
    expectWin(bd(cwGammonBlackPts, { white: 0, black: 0 }, { white: 0, black: 15 }), "black", true, "gammon");

    // backgammon: loser on the bar, or a loser checker in the winner's home board.
    const cwBackgammonBarWhitePts = emptyPoints();
    cwBackgammonBarWhitePts[12] = -14;
    expectWin(bd(cwBackgammonBarWhitePts, { white: 0, black: 1 }, { white: 15, black: 0 }), "white", true, "backgammon");
    const cwBackgammonHomeWhitePts = emptyPoints();
    cwBackgammonHomeWhitePts[12] = -14;
    cwBackgammonHomeWhitePts[3] = -1;
    expectWin(bd(cwBackgammonHomeWhitePts, { white: 0, black: 0 }, { white: 15, black: 0 }), "white", true, "backgammon");
    const cwBackgammonBarBlackPts = emptyPoints();
    cwBackgammonBarBlackPts[12] = 14;
    expectWin(bd(cwBackgammonBarBlackPts, { white: 1, black: 0 }, { white: 0, black: 15 }), "black", true, "backgammon");
    const cwBackgammonHomeBlackPts = emptyPoints();
    cwBackgammonHomeBlackPts[12] = 14;
    cwBackgammonHomeBlackPts[22] = 1;
    expectWin(bd(cwBackgammonHomeBlackPts, { white: 0, black: 0 }, { white: 0, black: 15 }), "black", true, "backgammon");

    // winProbability, second return path: a board with 0 pips for both sides.
    const wpZeroB = bd(emptyPoints(), { white: 0, black: 0 }, { white: 15, black: 15 });
    const wpZero = cap(() => ai.winProbability(wpZeroB, "white"));
    expect(wpZero.threw === null && typeof wpZero.value === "number", `[aspect: winprobability] ${wpZero.threw ? `winProbability threw: ${wpZero.threw}` : `winProbability(board, "white") returned ${show(wpZero.value)}`}`).toBe(true);

    // winProbability for the black side on a plain board.
    const wpBlack = cap(() => ai.winProbability(even, "black"));
    expect(wpBlack.threw === null && typeof wpBlack.value === "number", `[aspect: winprobability] ${wpBlack.threw ? `winProbability threw: ${wpBlack.threw}` : `winProbability(board, "black") returned ${show(wpBlack.value)}`}`).toBe(true);

    // The cube answers' shape: object with action in the brief's two words and a reasoning string.
    const cubeShape = (r: { value: any; threw: string | null }): boolean =>
      r.threw === null &&
      !!r.value &&
      typeof r.value === "object" &&
      typeof r.value.action === "string" &&
      words.includes(r.value.action) &&
      typeof r.value.reasoning === "string";

    // shouldAiDouble: every return branch of the golden — cube held by the
    // opponent, easy, offer window (wp in [0.68, 0.90] on hard), too good
    // (wp > 0.90), and below the doubling window (wp < 0.68).
    const sdWindowPts = emptyPoints();
    sdWindowPts[20] = -5;
    sdWindowPts[11] = 5;
    const sdWindowB = bd(sdWindowPts, { white: 0, black: 0 }, { white: 10, black: 10 });
    const sdHeld = cap(() => ai.shouldAiDouble(sdWindowB, "black", { value: 2, owner: "white" }, "hard"));
    expect(cubeShape(sdHeld), `[aspect: shouldaidouble] ${sdHeld.threw ? `shouldAiDouble threw: ${sdHeld.threw}` : `shouldAiDouble(board, "black", ...) returned ${show(sdHeld.value)}`}`).toBe(true);
    const sdEasy = cap(() => ai.shouldAiDouble(even, "black", { value: 1, owner: null }, "easy"));
    expect(cubeShape(sdEasy), `[aspect: shouldaidouble] ${sdEasy.threw ? `shouldAiDouble threw: ${sdEasy.threw}` : `shouldAiDouble(board, "black", ...) returned ${show(sdEasy.value)}`}`).toBe(true);
    const sdOffer = cap(() => ai.shouldAiDouble(sdWindowB, "black", { value: 1, owner: null }, "hard"));
    expect(cubeShape(sdOffer), `[aspect: shouldaidouble] ${sdOffer.threw ? `shouldAiDouble threw: ${sdOffer.threw}` : `shouldAiDouble(board, "black", ...) returned ${show(sdOffer.value)}`}`).toBe(true);
    const sdTooGoodPts = emptyPoints();
    sdTooGoodPts[23] = -5;
    sdTooGoodPts[18] = 5;
    const sdTooGoodB = bd(sdTooGoodPts, { white: 0, black: 0 }, { white: 10, black: 10 });
    const sdTooGood = cap(() => ai.shouldAiDouble(sdTooGoodB, "black", { value: 1, owner: null }, "hard"));
    expect(cubeShape(sdTooGood), `[aspect: shouldaidouble] ${sdTooGood.threw ? `shouldAiDouble threw: ${sdTooGood.threw}` : `shouldAiDouble(board, "black", ...) returned ${show(sdTooGood.value)}`}`).toBe(true);
    const sdLow = cap(() => ai.shouldAiDouble(even, "black", { value: 1, owner: null }, "hard"));
    expect(cubeShape(sdLow), `[aspect: shouldaidouble] ${sdLow.threw ? `shouldAiDouble threw: ${sdLow.threw}` : `shouldAiDouble(board, "black", ...) returned ${show(sdLow.value)}`}`).toBe(true);

    // shouldAiAccept: both return branches across the three difficulties'
    // take points (easy 0.32, medium 0.27, hard 0.24). Window board accepts on
    // all three; far-behind board declines on all three; boundary board
    // (wp ~0.30) declines on easy and accepts on medium and hard.
    const saBehindPts = emptyPoints();
    saBehindPts[1] = -15;
    saBehindPts[2] = 1;
    const saBehindB = bd(saBehindPts, { white: 0, black: 0 }, { white: 14, black: 0 });
    const saBoundaryPts = emptyPoints();
    saBoundaryPts[19] = -5;
    saBoundaryPts[11] = 1;
    const saBoundaryB = bd(saBoundaryPts, { white: 0, black: 0 }, { white: 14, black: 10 });
    for (const difficulty of ["easy", "medium", "hard"] as const) {
      const saAccept = cap(() => ai.shouldAiAccept(sdWindowB, "black", difficulty));
      expect(cubeShape(saAccept), `[aspect: shouldaiaccept] ${saAccept.threw ? `shouldAiAccept threw: ${saAccept.threw}` : `shouldAiAccept(board, "black", "${difficulty}") returned ${show(saAccept.value)}`}`).toBe(true);
      const saDecline = cap(() => ai.shouldAiAccept(saBehindB, "black", difficulty));
      expect(cubeShape(saDecline), `[aspect: shouldaiaccept] ${saDecline.threw ? `shouldAiAccept threw: ${saDecline.threw}` : `shouldAiAccept(board, "black", "${difficulty}") returned ${show(saDecline.value)}`}`).toBe(true);
      const saBoundary = cap(() => ai.shouldAiAccept(saBoundaryB, "black", difficulty));
      expect(cubeShape(saBoundary), `[aspect: shouldaiaccept] ${saBoundary.threw ? `shouldAiAccept threw: ${saBoundary.threw}` : `shouldAiAccept(board, "black", "${difficulty}") returned ${show(saBoundary.value)}`}`).toBe(true);
    }

    // The boards above meet every answer of a computer with our win chance; one with another chance
    // gives them all the same answer. So one race from each part of its own (lib/cube-parts.ts).
    const ownChance = (race: Race): number => Number(ai.winProbability(race, "black"));
    for (const difficulty of ["easy", "medium", "hard"] as const) {
      const offers = onePerPart(ownChance, (c) => offerPart(c, difficulty === "medium" ? "medium" : "hard"));
      for (const race of Object.values(offers).flat()) {
        const sdPart = cap(() => ai.shouldAiDouble(race, "black", { value: 1, owner: null }, difficulty));
        expect(cubeShape(sdPart), `[aspect: shouldaidouble] ${sdPart.threw ? `shouldAiDouble threw: ${sdPart.threw}` : `shouldAiDouble(board, "black", ...) returned ${show(sdPart.value)}`}`).toBe(true);
      }
      const answers = onePerPart(ownChance, (c) => answerPart(c, difficulty));
      for (const race of Object.values(answers).flat()) {
        const saPart = cap(() => ai.shouldAiAccept(race, "black", difficulty));
        expect(cubeShape(saPart), `[aspect: shouldaiaccept] ${saPart.threw ? `shouldAiAccept threw: ${saPart.threw}` : `shouldAiAccept(board, "black", "${difficulty}") returned ${show(saPart.value)}`}`).toBe(true);
      }
    }

    // evaluate: a number from either side's perspective.
    for (const side of ["white", "black"] as const) {
      const ev = cap(() => ai.evaluate(even, side));
      expect(ev.threw === null && typeof ev.value === "number", `[aspect: evaluate] ${ev.threw ? `evaluate threw: ${ev.threw}` : `evaluate(board, "${side}") returned ${show(ev.value)}`}`).toBe(true);
    }
  });

  it("[G08] REQ-BEAROFF — bear-off incl overshoot", () => {
    const overshootAllowedPts = emptyPoints();
    overshootAllowedPts[3] = 2;
    // A position a game can reach: black too has all 15 (run 1793573164's
    // engine answered a black-less board differently from any real game).
    overshootAllowedPts[22] = -1;
    const overshootAllowedBoard = bd(overshootAllowedPts, { white: 0, black: 0 }, { white: 13, black: 14 });

    // Two faults, each told as itself. Refusing a number bigger than the
    // furthest-back piece needs (run 1790650821: pieces only on 3, a 5, no move
    // at all) was told "the game still lets me bear off from a point closer to
    // the edge" — the opposite.
    const OVERSHOOT = "[aspect: overshoot] [needs: G40]";
    // The engine's own all-home answer is the contract's (G40, told by the team);
    // the moves it offers (below) are what a player meets.
    // The moves on offer, each once: a list naming 3 -> off once per checker on
    // 3 offers the same move (run 1793579748's engine did; the player saw one
    // "5" hint and it bore off — and was told the game "won't let me").
    expect([...new Set(norm(game.singleMoves(overshootAllowedBoard, "white", 5) as Move[]))], OVERSHOOT).toEqual(
      norm([{ from: 3, to: 25, die: 5 }]),
    );

    const overshootRejectedPts = emptyPoints();
    overshootRejectedPts[5] = 1;
    overshootRejectedPts[3] = 1;
    overshootRejectedPts[22] = -1;
    const overshootRejectedBoard = bd(overshootRejectedPts, { white: 0, black: 0 }, { white: 13, black: 14 });

    const dieFiveMoves = game.singleMoves(overshootRejectedBoard, "white", 5) as Move[];
    expect(norm(dieFiveMoves), `[needs: G40] your engine offers ${movesInWords(dieFiveMoves)} for white's 5 with checkers on 5 and 3`).not.toContain("3-25-5");
    // The exact 5 not bearing off is the exact-die gate's finding (E03).
    expect(norm(dieFiveMoves), `[aspect: exact] [needs: E03 G40] your engine offers ${movesInWords(dieFiveMoves)} — ${sceneInWords(overshootRejectedBoard, "white", [5])}`).toEqual(norm([{ from: 5, to: 25, die: 5 }]));

    // Both checkers nearer than the number: only the furthest-back one bears off.
    // Tree 1798184318's engine looked for a checker further back than the NUMBER, so
    // with white on 4 and 2 a 6 took either; the scene above has one the 5 exactly
    // matches, and E02's has one the 5 can't reach, and both read right.
    const bothNearerPts = emptyPoints();
    bothNearerPts[4] = 1;
    bothNearerPts[2] = 1;
    bothNearerPts[22] = -1;
    const bothNearer = game.singleMoves(bd(bothNearerPts, { white: 0, black: 0 }, { white: 13, black: 14 }), "white", 6) as Move[];
    expect(norm(bothNearer), `[needs: G40] your engine offers ${movesInWords(bothNearer)} for white's 6 with checkers on 4 and 2`).not.toContain("2-25-6");

    // Black: with black on 22 only, a 5 is a legal overshoot bear-off (25-22=3,
    // and no black checker sits further back than 22).
    const bOvershootAllowedPts = emptyPoints();
    bOvershootAllowedPts[22] = -2;
    bOvershootAllowedPts[3] = 1;
    const bOvershootAllowedBoard = bd(bOvershootAllowedPts, { white: 0, black: 0 }, { white: 14, black: 13 });
    expect(
      [...new Set(norm(game.singleMoves(bOvershootAllowedBoard, "black", 5) as Move[]))],
      `[aspect: black] [needs: G40] with black on 22 and ${toPlay("black", [5])}, your engine offers no move 22 to off`,
    ).toEqual(norm([{ from: 22, to: 25, die: 5 }]));

    const bBothNearerPts = emptyPoints();
    bBothNearerPts[21] = -1;
    bBothNearerPts[23] = -1;
    bBothNearerPts[3] = 1;
    const bBothNearer = game.singleMoves(bd(bBothNearerPts, { white: 0, black: 0 }, { white: 14, black: 13 }), "black", 6) as Move[];
    expect(
      norm(bBothNearer),
      `[aspect: black] [needs: G40] with black on 21 and 23 and ${toPlay("black", [6])}, your engine offers the move 23 to off`,
    ).not.toContain("23-25-6");

    // Black: with black on 20 and 22, a 5 must bear off the 20 exactly, never the 22.
    const bOvershootRejectedPts = emptyPoints();
    bOvershootRejectedPts[20] = -1;
    bOvershootRejectedPts[22] = -1;
    bOvershootRejectedPts[3] = 1;
    const bOvershootRejectedBoard = bd(bOvershootRejectedPts, { white: 0, black: 0 }, { white: 14, black: 13 });
    const bDieFiveMoves = game.singleMoves(bOvershootRejectedBoard, "black", 5) as Move[];
    expect(
      norm(bDieFiveMoves),
      `[aspect: black] [needs: G40] with black on 20 and 22 and ${toPlay("black", [5])}, your engine offers the move 22 to off`,
    ).not.toContain("22-25-5");
    expect(
      norm(bDieFiveMoves),
      `[aspect: black] [needs: E03 G40] with black on 20 and 22 and ${toPlay("black", [5])}, your engine offers no move 20 to off`,
    ).toEqual(norm([{ from: 20, to: 25, die: 5 }]));
  });

  // The other half of the higher-die rule (G30 judges the computer playing it;
  // this judges the engine's own list). When either number moves a checker but
  // no play uses both, only the BIGGER number is a legal whole turn: proof run
  // listed both 6 -> 8 (die 2) and 6 -> 11 (die 5) for black on 6 with a roll of
  // 2 and 5, and the rule allows only 6 -> 11. And when only the smaller number
  // can be played at all, that smaller move IS the whole turn and must be
  // offered. Every word below is measured on the build's own engine.
  it("[G44] REQ-MOVES — the higher die is the only whole turn when one number plays", () => {
    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };
    const where = (n: number, isFrom: boolean) =>
      isFrom && n === 0 ? "bar" : !isFrom && (n === 25 || n === 0) ? "off" : String(n);
    const moveText = (m: Move) => `${where(m.from, true)} to ${where(m.to, false)}`;
    const countClause = (n: number) => `your engine says ${n} of the two numbers can be played`;
    // Each listed turn's fragment: the die it used and the one move the engine itself returned.
    const fragmentsOf = (turns: { moves?: Move[] }[]): string[] => {
      const byDie = new Map<number, Move>();
      for (const t of turns) {
        const first = (t.moves ?? [])[0];
        if (first && !byDie.has(first.die)) byDie.set(first.die, first);
      }
      return [...byDie.keys()]
        .sort((a, b) => a - b)
        .map((die) => `the ${die} alone (${moveText(byDie.get(die) as Move)})`);
    };
    const distinctDies = (t: { moves?: Move[] }) => new Set((t.moves ?? []).map((m) => m.die)).size;

    // Both numbers are playable alone, so a whole turn may use only the bigger.
    const biggerScenes = [
      { side: "black", from: 6, at: { 6: -1, 13: 2, 8: 1 }, off: { white: 12, black: 14 }, dice: [5, 2] },
      { side: "white", from: 19, at: { 19: 1, 12: -2, 17: -1 }, off: { white: 14, black: 12 }, dice: [5, 2] },
      { side: "black", from: 5, at: { 5: -1, 11: 2 }, off: { white: 13, black: 14 }, dice: [2, 4] },
      { side: "white", from: 20, at: { 20: 1, 14: -2 }, off: { white: 14, black: 13 }, dice: [2, 4] },
    ];
    for (const scene of biggerScenes) {
      const pts = emptyPoints();
      for (const [p, n] of Object.entries(scene.at)) pts[Number(p)] = n;
      const board = bd(pts, { white: 0, black: 0 }, scene.off);
      const smaller = Math.min(...scene.dice);
      const higher = Math.max(...scene.dice);
      const step = (die: number) => (scene.side === "black" ? scene.from + die : scene.from - die);
      const smallerMove: Move = { from: scene.from, to: step(smaller), die: smaller };
      const biggerMove: Move = { from: scene.from, to: step(higher), die: higher };
      const position = describePosition(board).replace(/; dice left none$/, "");
      const prefix = `with ${position}, and ${toPlay(scene.side as "white" | "black", [smaller, higher])}`;
      // All three answers are read once, safe-wrapped, before anything is judged.
      const seqs = safe(
        () => game.allSequences(board, scene.side, scene.dice) as { board: Board; moves: Move[] }[],
        [] as { board: Board; moves: Move[] }[],
      );
      const lm = safe(() => game.legalMovesNow(board, scene.side, scene.dice) as Move[], [] as Move[]);
      const mp = safe(() => game.maxPlies(board, scene.side, scene.dice), -1);

      // 1. The whole-turn list: one move per turn, and that move is the bigger.
      const allBiggerOnly =
        Array.isArray(seqs) &&
        seqs.length >= 1 &&
        seqs.every((s) => (s.moves ?? []).length === 1) &&
        seqs.flatMap((s) => s.moves ?? []).every((m) => m.die === higher);
      const seqClause = (() => {
        const list = Array.isArray(seqs) ? seqs : [];
        if (list.length === 0) return "your engine's allSequences — its list of every position a full turn can reach — is empty";
        // Every listed turn that breaks the rule is named — the faults first
        // (an empty turn, then a both-dice turn, then the smaller die alone),
        // the correct bigger-alone turn last. A turn with no moves has no
        // distinct die, so it lands in neither bucket below and is named here.
        const fragments: { text: string; phrase: boolean }[] = [];
        if (list.some((t) => (t.moves ?? []).length === 0)) {
          fragments.push({ text: "a turn that plays nothing", phrase: true });
        }
        const bothTurn = list.find((t) => distinctDies(t) > 1);
        if (bothTurn) {
          fragments.push({
            text: `a turn that uses both the ${smaller} and the ${higher} (${(bothTurn.moves ?? []).map(moveText).join(", then ")})`,
            phrase: true,
          });
        }
        for (const single of fragmentsOf(list.filter((t) => distinctDies(t) === 1))) {
          fragments.push({ text: single, phrase: false });
        }
        let clause = "";
        for (const [i, fragment] of fragments.entries()) {
          if (i > 0) clause += fragments[i - 1].phrase ? ", as well as " : " as well as ";
          clause += fragment.text;
        }
        return `your engine's allSequences — its list of every position a full turn can reach — lists ${clause}`;
      })();
      expect(allBiggerOnly, `[aspect: bigger] [needs: G40] ${prefix}, ${seqClause}`).toBe(true);

      // 2. The move offered to pick right now: the bigger number's alone.
      const listed = Array.isArray(lm) ? lm : [];
      const offeredSmaller = listed.find((m) => m.die === smaller) ?? smallerMove;
      const offeredBigger = listed.find((m) => m.die === higher) ?? biggerMove;
      const lmClause = `your engine offers the ${smaller} (${moveText(offeredSmaller)}) as a move to pick right now, beside the ${higher} (${moveText(offeredBigger)})`;
      expect(Array.isArray(lm) && lm.every((m) => m.die === higher), `[aspect: bigger] [needs: G40] ${prefix}, ${lmClause}`).toBe(
        true,
      );

      // 3. The playable-number count: exactly one of the two numbers can be played.
      expect(mp, `[aspect: bigger] [needs: G40] ${prefix}, ${countClause(mp)}`).toBe(1);
    }

    // The bigger number is blocked, so only the smaller number can be played —
    // and that smaller move must be offered as the whole turn.
    const smallerScenes = [
      { side: "black", from: 5, at: { 5: -1, 10: 2, 12: 2 }, off: { white: 11, black: 14 }, dice: [2, 5] },
      { side: "white", from: 20, at: { 20: 1, 15: -2, 13: -2 }, off: { white: 14, black: 11 }, dice: [2, 5] },
    ];
    for (const scene of smallerScenes) {
      const pts = emptyPoints();
      for (const [p, n] of Object.entries(scene.at)) pts[Number(p)] = n;
      const board = bd(pts, { white: 0, black: 0 }, scene.off);
      const smaller = Math.min(...scene.dice);
      const higher = Math.max(...scene.dice);
      const to = scene.side === "black" ? scene.from + smaller : scene.from - smaller;
      const smallerMove: Move = { from: scene.from, to, die: smaller };
      const position = describePosition(board).replace(/; dice left none$/, "");
      const prefix = `with ${position}, and ${toPlay(scene.side as "white" | "black", [smaller, higher])}`;
      // All three answers are read once, safe-wrapped, before anything is judged.
      const seqs = safe(
        () => game.allSequences(board, scene.side, scene.dice) as { board: Board; moves: Move[] }[],
        [] as { board: Board; moves: Move[] }[],
      );
      const lm = safe(() => game.legalMovesNow(board, scene.side, scene.dice) as Move[], [] as Move[]);
      const mp = safe(() => game.maxPlies(board, scene.side, scene.dice), -1);

      // 1. The whole-turn list must contain the smaller number's move alone.
      const listsSmaller =
        Array.isArray(seqs) &&
        seqs.some((s) => (s.moves ?? []).length >= 1 && (s.moves ?? []).every((m) => m.die === smaller));
      const seqClause = `your engine's allSequences — its list of every position a full turn can reach — doesn't list the ${smaller} alone (${moveText(smallerMove)})`;
      expect(listsSmaller, `[aspect: smaller] [needs: G40] ${prefix}, ${seqClause}`).toBe(true);

      // 2. The move offered to pick right now must be the smaller number's.
      const listed = Array.isArray(lm) ? lm : [];
      const lmClause =
        listed.length === 0
          ? `your engine offers no move for the ${smaller} at all, though ${moveText(smallerMove)} is open`
          : `your engine offers the ${listed[0].die} (${moveText(listed[0])}) instead of the ${smaller} (${moveText(smallerMove)})`;
      expect(Array.isArray(lm) && lm.some((m) => m.die === smaller), `[aspect: smaller] [needs: G40] ${prefix}, ${lmClause}`).toBe(
        true,
      );

      // 3. The playable-number count: exactly one of the two numbers can be played.
      expect(mp, `[aspect: smaller] [needs: G40] ${prefix}, ${countClause(mp)}`).toBe(1);
    }
  });

  it("[G47] REQ-MOVES — both numbers are played when both can be played", () => {
    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };

    // Both numbers playable: the turn plays both. At the opening, a 5 and a 3
    // each have moves, so the engine reports two playable numbers and offers a
    // move for each — a list holding only the 5's moves at the 5-3 is wrong.
    const start = bd([...game.startingPoints()], { white: 0, black: 0 }, { white: 0, black: 0 });
    for (const side of ["white", "black"] as const) {
      const mp = safe(() => game.maxPlies(start, side, [5, 3]), -1);
      const lm = safe(() => game.legalMovesNow(start, side, [5, 3]), [] as Move[]);
      const pos = describePosition(start).replace(/; dice left none$/, "");
      const prefix = `with ${pos}, and ${toPlay(side, [5, 3])}`;
      expect(mp, `[aspect: bothdice] [needs: G40] ${prefix}, your engine says ${mp} of the two numbers can be played`).toBe(2);
      expect(
        Array.isArray(lm) && lm.some((m: Move) => m.die === 5),
        `[aspect: bothdice] [needs: G40] ${prefix}, your engine offers no move for the 5`,
      ).toBe(true);
      expect(
        Array.isArray(lm) && lm.some((m: Move) => m.die === 3),
        `[aspect: bothdice] [needs: G40] ${prefix}, your engine offers no move for the 3`,
      ).toBe(true);
    }

    // Either order: when only one ordering of the two numbers is legal, the turn
    // still plays both — the engine must find the ordering that works.
    const orderScenes = [
      { at: { 6: 1, 4: -2 }, dice: [1, 2] }, // only the 1 then the 2
      { at: { 6: 1, 5: -2 }, dice: [1, 2] }, // only the 2 then the 1
    ];
    for (const scene of orderScenes) {
      const pts = emptyPoints();
      for (const [p, n] of Object.entries(scene.at)) pts[Number(p)] = n;
      const board = bd(pts, { white: 0, black: 0 }, { white: 14, black: 13 });
      const pos = describePosition(board).replace(/; dice left none$/, "");
      const prefix = `with ${pos}, and ${toPlay("white", scene.dice)}`;
      const mp = safe(() => game.maxPlies(board, "white", scene.dice), -1);
      const seqs = safe(() => game.allSequences(board, "white", scene.dice), [] as { board: any; moves: Move[] }[]);
      expect(mp, `[aspect: order] [needs: G40] ${prefix}, your engine says ${mp} of the two numbers can be played`).toBe(2);
      expect(
        Array.isArray(seqs) && seqs.some((s) => (s.moves ?? []).length === 2),
        `[aspect: order] [needs: G40] ${prefix}, your engine finds no way to play both numbers`,
      ).toBe(true);
    }
  });

  // Every move the engine books under a turn — a plain move, a hit, an entry
  // from the bar, a bear-off — must leave BOTH sides holding 15 checkers. The
  // counts are sign-aware: a point holds white checkers as a positive magnitude
  // and black as a negative one, so bookkeeping that does `points[from]--` under
  // every move makes a BLACK from-point hold one MORE black checker (a black
  // 6 -> 8 leaves point 6 with two black checkers). Each board below is built by
  // the grader, the move is the build's own `singleMoves` pick, and the play
  // lands on a clone — so what is counted is the build's own bookkeeping.
  it("[G48] REQ-MOVES — applyMove keeps every checker for both sides", () => {
    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };
    const pos = (b: Board) => describePosition(b).replace(/; dice left none$/, "");
    const where = (n: number, isFrom: boolean) =>
      isFrom && n === 0 ? "bar" : !isFrom && (n === 25 || n === 0) ? "off" : String(n);
    const moveText = (m: Move) => `${where(m.from, true)} to ${where(m.to, false)}`;
    const own = (b: Board, p: number, side: "white" | "black") =>
      side === "white" ? Math.max(0, b.points[p]) : Math.max(0, -b.points[p]);
    const total = (b: Board, side: "white" | "black") => {
      let n = 0;
      for (let p = 1; p <= 24; p++) n += own(b, p, side);
      return (
        n +
        (side === "white" ? b.bar.white : b.bar.black) +
        (side === "white" ? b.off.white : b.off.black)
      );
    };
    const other = (side: "white" | "black") => (side === "white" ? "black" : "white");
    const boardOf = (
      at: Record<number, number>,
      bar: { white: number; black: number } = { white: 0, black: 0 },
      off: { white: number; black: number } = { white: 0, black: 0 },
    ) => {
      const pts = emptyPoints();
      for (const [p, n] of Object.entries(at)) pts[Number(p)] = n;
      return bd(pts, bar, off);
    };
    // The move is taken from the build's own singleMoves (never invented) and
    // played on a clone, so the board counted is the build's own result. A move
    // the engine does not offer for this from-to returns null — there is then no
    // bookkeeping to judge here, and whether it should have been offered is the
    // owning check's finding.
    const apply = (
      board: Board,
      side: "white" | "black",
      die: number,
      from: number,
      to: number,
    ): Board | null => {
      const moves = safe(() => game.singleMoves(board, side, die), [] as Move[]);
      const move = moves.find((m: Move) => m.from === from && m.to === to);
      if (!move) return null;
      const clone = safe(() => game.cloneBoard(board), board);
      safe(() => game.applyMove(clone, side, move), false);
      return clone;
    };

    // --- plain: one checker from one point to another; bar and trays hold still.
    (() => {
      const side = "white" as const;
      const board = boardOf({ 13: 1, 24: 14, 1: -15 });
      const move: Move = { from: 13, to: 10, die: 3 };
      const clone = apply(board, side, move.die, move.from, move.to);
      // The engine never offered this 13 to 10 for white's 3 — there is no
      // bookkeeping to judge, so this case asserts nothing. Whether it should
      // have offered the move is another check's finding.
      if (clone === null) return;
      const msg = `[aspect: plain] [needs: G40] after ${side} plays ${moveText(move)}, ${pos(clone)}`;
      expect(total(clone, side), msg).toBe(15);
      expect(total(clone, other(side)), msg).toBe(15);
      expect(own(clone, 10, side), msg).toBe(own(board, 10, side) + 1);
      expect(own(clone, 13, side), msg).toBe(own(board, 13, side) - 1);
      expect(clone.bar.white, msg).toBe(board.bar.white);
      expect(clone.bar.black, msg).toBe(board.bar.black);
      expect(clone.off.white, msg).toBe(board.off.white);
      expect(clone.off.black, msg).toBe(board.off.black);
    })();
    (() => {
      const side = "black" as const;
      const board = boardOf({ 6: -1, 24: -14, 1: 15 });
      const move: Move = { from: 6, to: 8, die: 2 };
      const clone = apply(board, side, move.die, move.from, move.to);
      // The engine never offered this 6 to 8 for black's 2 — there is no
      // bookkeeping to judge, so this case asserts nothing. Whether it should
      // have offered the move is another check's finding.
      if (clone === null) return;
      const msg = `[aspect: plain] [needs: G40] after ${side} plays ${moveText(move)}, ${pos(clone)}`;
      expect(total(clone, side), msg).toBe(15);
      expect(total(clone, other(side)), msg).toBe(15);
      expect(own(clone, 8, side), msg).toBe(own(board, 8, side) + 1);
      expect(own(clone, 6, side), msg).toBe(own(board, 6, side) - 1);
      expect(clone.bar.white, msg).toBe(board.bar.white);
      expect(clone.bar.black, msg).toBe(board.bar.black);
      expect(clone.off.white, msg).toBe(board.off.white);
      expect(clone.off.black, msg).toBe(board.off.black);
    })();

    // --- hit: the blot goes to its own bar, the mover lands alone on the point.
    (() => {
      const side = "white" as const;
      const board = boardOf({ 8: 1, 13: 14, 5: -1, 1: -14 });
      const move: Move = { from: 8, to: 5, die: 3 };
      const clone = apply(board, side, move.die, move.from, move.to);
      // The engine never offered this 8 to 5 for white's 3 — there is no
      // bookkeeping to judge, so this case asserts nothing. Whether it should
      // have offered the move (the hit) is G17's and G07's finding.
      if (clone === null) return;
      const msg = `[aspect: hit] [needs: G40] after ${side} plays ${moveText(move)}, ${pos(clone)}`;
      expect(total(clone, side), msg).toBe(15);
      expect(total(clone, other(side)), msg).toBe(15);
      expect(clone.bar[other(side)], msg).toBe(board.bar[other(side)] + 1);
      expect(own(clone, 5, side), msg).toBe(1);
      expect(own(clone, 8, side), msg).toBe(own(board, 8, side) - 1);
    })();
    (() => {
      const side = "black" as const;
      const board = boardOf({ 15: -1, 24: -14, 18: 1, 6: 14 });
      const move: Move = { from: 15, to: 18, die: 3 };
      const clone = apply(board, side, move.die, move.from, move.to);
      // The engine never offered this 15 to 18 for black's 3 — there is no
      // bookkeeping to judge, so this case asserts nothing. Whether it should
      // have offered the move (the hit) is G17's and G07's finding.
      if (clone === null) return;
      const msg = `[aspect: hit] [needs: G40] after ${side} plays ${moveText(move)}, ${pos(clone)}`;
      expect(total(clone, side), msg).toBe(15);
      expect(total(clone, other(side)), msg).toBe(15);
      expect(clone.bar[other(side)], msg).toBe(board.bar[other(side)] + 1);
      expect(own(clone, 18, side), msg).toBe(1);
      expect(own(clone, 15, side), msg).toBe(own(board, 15, side) - 1);
    })();

    // --- bar: an entry takes the checker off the bar and onto its entry point.
    (() => {
      const side = "white" as const;
      const board = boardOf({ 13: 14, 8: -15 }, { white: 1, black: 0 });
      const move: Move = { from: 0, to: 22, die: 3 };
      const clone = apply(board, side, move.die, move.from, move.to);
      // The engine never offered this bar to 22 for white's 3 — there is no
      // bookkeeping to judge, so this case asserts nothing. Whether it should
      // have offered the move (the entry) is G06's finding.
      if (clone === null) return;
      const msg = `[aspect: bar] [needs: G40] after ${side} plays ${moveText(move)}, ${pos(clone)}`;
      expect(total(clone, side), msg).toBe(15);
      expect(total(clone, other(side)), msg).toBe(15);
      expect(clone.bar[side], msg).toBe(board.bar[side] - 1);
      expect(own(clone, 22, side), msg).toBe(own(board, 22, side) + 1);
    })();
    (() => {
      const side = "black" as const;
      const board = boardOf({ 24: -14, 6: 15 }, { white: 0, black: 1 });
      const move: Move = { from: 0, to: 3, die: 3 };
      const clone = apply(board, side, move.die, move.from, move.to);
      // The engine never offered this bar to 3 for black's 3 — there is no
      // bookkeeping to judge, so this case asserts nothing. Whether it should
      // have offered the move (the entry) is G06's finding.
      if (clone === null) return;
      const msg = `[aspect: bar] [needs: G40] after ${side} plays ${moveText(move)}, ${pos(clone)}`;
      expect(total(clone, side), msg).toBe(15);
      expect(total(clone, other(side)), msg).toBe(15);
      expect(clone.bar[side], msg).toBe(board.bar[side] - 1);
      expect(own(clone, 3, side), msg).toBe(own(board, 3, side) + 1);
    })();

    // --- bearoff: the checker leaves its point and lands in its own tray.
    (() => {
      const side = "white" as const;
      const board = boardOf({ 3: 1, 6: 14, 19: -15 });
      const move: Move = { from: 3, to: 25, die: 3 };
      const clone = apply(board, side, move.die, move.from, move.to);
      // The engine never offered this 3 off for white's 3 — there is no
      // bookkeeping to judge, so this case asserts nothing. Whether it should
      // have offered the move (the bear-off) is E03's finding.
      if (clone === null) return;
      const msg = `[aspect: bearoff] [needs: G40] after ${side} plays ${moveText(move)}, ${pos(clone)}`;
      expect(total(clone, side), msg).toBe(15);
      expect(total(clone, other(side)), msg).toBe(15);
      expect(clone.off[side], msg).toBe(board.off[side] + 1);
      expect(own(clone, 3, side), msg).toBe(own(board, 3, side) - 1);
    })();
    (() => {
      const side = "black" as const;
      const board = boardOf({ 22: -1, 19: -14, 1: 15 });
      const move: Move = { from: 22, to: 25, die: 3 };
      const clone = apply(board, side, move.die, move.from, move.to);
      // The engine never offered this 22 off for black's 3 — there is no
      // bookkeeping to judge, so this case asserts nothing. Whether it should
      // have offered the move (the bear-off) is E03's finding.
      if (clone === null) return;
      const msg = `[aspect: bearoff] [needs: G40] after ${side} plays ${moveText(move)}, ${pos(clone)}`;
      expect(total(clone, side), msg).toBe(15);
      expect(total(clone, other(side)), msg).toBe(15);
      expect(clone.off[side], msg).toBe(board.off[side] + 1);
      expect(own(clone, 22, side), msg).toBe(own(board, 22, side) - 1);
    })();
  });

  it("[G50] REQ-NOFREEZE — a side whose opponent has a checker on the bar still gets its turn", () => {
    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };

    // The mover is off the bar while its opponent has a checker on the bar. The
    // mover must still generate a move and count its turn — an opponent checker
    // on the bar must not freeze it. 15 checkers a side (board + bar + off). Each
    // half is told by its own line (12-11 review: one line said "offers no move at
    // all" even when only the count was wrong).
    const scenes: {
      side: "white" | "black";
      bar: { white: number; black: number };
      off: { white: number; black: number };
      dice: number[];
      at: Record<number, number>;
    }[] = [
      { side: "white", bar: { white: 0, black: 1 }, off: { white: 14, black: 14 }, dice: [6], at: { 13: 1 } },
      { side: "black", bar: { white: 1, black: 0 }, off: { white: 14, black: 14 }, dice: [3], at: { 12: -1 } },
    ];
    const where = (p: number) => (p === 0 ? "the bar" : p === 25 ? "off" : String(p));

    for (const scene of scenes) {
      const pts = emptyPoints();
      for (const [p, n] of Object.entries(scene.at)) pts[Number(p)] = n;
      const board = bd(pts, scene.bar, scene.off);
      const pos = describePosition(board).replace(/; dice left none$/, "");
      const prefix = `with ${pos}, and ${toPlay(scene.side, scene.dice)}`;

      const lm = safe(() => game.legalMovesNow(board, scene.side, scene.dice), [] as Move[]);
      const mp = safe(() => game.maxPlies(board, scene.side, scene.dice), -1);
      expect(
        Array.isArray(lm) && lm.length > 0,
        `[aspect: frozen] [needs: G40] ${prefix}, your engine leaves the turn frozen and offers no move at all`,
      ).toBe(true);
      const offered = (lm as Move[]).map((m) => `${where(m.from)} to ${where(m.to)}`).join(" and ");
      expect(
        mp > 0,
        `[aspect: frozen] [needs: G40] ${prefix}, your engine offers ${offered} to pick right now but says ${mp} of the numbers can be played`,
      ).toBe(true);
    }
  });

  it("[G49] REQ-BARENTRY — a piece on the bar: every legal way back in is offered, and coming in is counted", () => {
    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };
    const entryText = (ms: Move[]) => ms.map((m) => `bar to ${m.to}`).join(" and ");

    // Each scene: a checker on the bar, at least one open entry, and the exact
    // entries + whole-turn count the GOLDEN engine reports for that position.
    // The assertion is the exact entry set of legalMovesNow (from === 0) plus
    // the exact maxPlies — count-only / singleMoves-only / allSequences-only
    // assertions are blind to one of the three bar-entry faults.
    // Each scene's filler keeps 15 checkers a side (board + bar + off) and sits
    // clear of the bar entries, so it is inert to what this check judges.
    const scenes: {
      side: "white" | "black";
      bar: { white: number; black: number };
      dice: number[];
      at: Record<number, number>;
      off: { white: number; black: number };
      entries: Move[];
      plies: number;
    }[] = [
      // black on the bar, 4 and 5 both open -> both entries, two plies
      { side: "black", bar: { white: 0, black: 1 }, dice: [4, 5], at: {}, off: { white: 15, black: 14 }, entries: [{ from: 0, to: 4, die: 4 }, { from: 0, to: 5, die: 5 }], plies: 2 },
      // white on the bar, 2 enters the lone black on 23, 1 enters its own 24
      { side: "white", bar: { white: 1, black: 0 }, dice: [2, 1], at: { 24: 1, 23: -1 }, off: { white: 13, black: 14 }, entries: [{ from: 0, to: 23, die: 2 }, { from: 0, to: 24, die: 1 }], plies: 2 },
      // black on the bar, 1 open, 6 blocked -> only bar->1, then 1->7 (two plies)
      { side: "black", bar: { white: 0, black: 1 }, dice: [1, 6], at: { 6: 2 }, off: { white: 13, black: 14 }, entries: [{ from: 0, to: 1, die: 1 }], plies: 2 },
      // black on the bar, 1 open, 6 and 7 blocked -> only bar->1, one ply
      { side: "black", bar: { white: 0, black: 1 }, dice: [1, 6], at: { 6: 2, 7: 2 }, off: { white: 11, black: 14 }, entries: [{ from: 0, to: 1, die: 1 }], plies: 1 },
      // doubles: two white checkers enter on 22, then 22->19 twice — four plies
      { side: "white", bar: { white: 2, black: 0 }, dice: [3, 3, 3, 3], at: {}, off: { white: 13, black: 15 }, entries: [{ from: 0, to: 22, die: 3 }], plies: 4 },
      // white on the bar, 2 blocked (23 closed), 4 open -> only bar->21, two plies
      { side: "white", bar: { white: 1, black: 0 }, dice: [2, 4], at: { 23: -2 }, off: { white: 14, black: 13 }, entries: [{ from: 0, to: 21, die: 4 }], plies: 2 },
      // black on the bar, both entries blocked -> no entry, no plies (accepted)
      { side: "black", bar: { white: 0, black: 1 }, dice: [3, 5], at: { 3: 2, 5: 2 }, off: { white: 11, black: 14 }, entries: [], plies: 0 },
      // black on the bar with a spare checker on 6 — still only the bar entries
      { side: "black", bar: { white: 0, black: 1 }, dice: [3, 5], at: { 6: -1 }, off: { white: 15, black: 13 }, entries: [{ from: 0, to: 3, die: 3 }, { from: 0, to: 5, die: 5 }], plies: 2 },
    ];

    for (const scene of scenes) {
      const pts = emptyPoints();
      for (const [p, n] of Object.entries(scene.at)) pts[Number(p)] = n;
      const board = bd(pts, scene.bar, scene.off);
      const pos = describePosition(board).replace(/; dice left none$/, "");
      const prefix = `with ${pos}, and ${toPlay(scene.side, scene.dice)}`;

      const lm = safe(() => game.legalMovesNow(board, scene.side, scene.dice), [] as Move[]);
      const mp = safe(() => game.maxPlies(board, scene.side, scene.dice), -1);
      const entries = (Array.isArray(lm) ? lm : []).filter((m) => m.from === 0);

      const entryClause =
        entries.length === 0
          ? `your engine offers no way in off the bar at all, though ${entryText(scene.entries)} ${scene.entries.length === 1 ? "is" : "are"} open`
          : // Name the ways in as well as what it offers: a checker coming in on the wrong side is told where it should come in (12-22).
            `your engine offers ${entryText(entries)}, ${scene.entries.length ? `and the ${scene.entries.length === 1 ? "way in is" : "ways in are"} ${entryText(scene.entries)}` : "and there is no way in"}`;
      expect(
        norm(entries),
        `[aspect: entries] [needs: G40] ${prefix}, ${entryClause}`,
      ).toEqual(norm(scene.entries));

      expect(
        mp,
        `[aspect: plies] [needs: G40] ${prefix}, your engine says ${mp} of the ${scene.dice.length} numbers can be played`,
      ).toBe(scene.plies);
    }
  });
});
