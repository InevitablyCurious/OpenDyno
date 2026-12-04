import { afterEach, beforeAll, describe, expect, it } from "vitest";
import {
  api,
  debugSetState,
  describePosition,
  emptyPoints,
  loadEngine,
  makeState,
  openingPoints,
  startServer,
  stopServer,
} from "../lib/harness.ts";

type Board = {
  points: number[];
  bar: { white: number; black: number };
  off: { white: number; black: number };
};

const difficulties = ["easy", "medium", "hard"] as const;
const dicePairs = [
  [3, 1],
  [6, 1],
  [6, 5],
  [2, 4],
];

let game: any;
let ai: any;
let server: Awaited<ReturnType<typeof startServer>> | null = null;

beforeAll(async () => {
  ({ game, ai } = await loadEngine());
});

afterEach(async () => {
  if (server) {
    await stopServer(server);
    server = null;
  }
});

// The computer must answer the same question the same way: the same position,
// dice and difficulty have to give the same move list and the same cube answer
// every time. A random chooser fails here; a seeded one never does.
function answerWith<T>(name: string, run: (mod: any) => T): T {
  if (!ai || typeof ai[name] !== "function") {
    throw new Error(`your computer has no ${name}, so it could not be asked the same question twice`);
  }
  return run(ai);
}

function movesText(moves: any): string {
  if (!Array.isArray(moves) || moves.length === 0) return "no move";
  return moves.map((m: any) => `${m.from}/${m.to}`).join(" ");
}

// A position as an integrating team reads it, minus the empty dice line: the
// dice are named separately in each message.
function positionText(board: Board): string {
  return describePosition(board).replace(/; dice left none$/, "");
}

function boardFrom(sets: [number, number][]): Board {
  const points = emptyPoints();
  for (const [point, value] of sets) points[point] = value;
  return { points, bar: { white: 0, black: 0 }, off: { white: 0, black: 0 } };
}

const boards: Board[] = [
  // The standard opening position.
  { points: openingPoints(), bar: { white: 0, black: 0 }, off: { white: 0, black: 0 } },
  // A contact middle game: black stacks spread through the outfield with clear
  // landings and white men across the far half, so every dice pair has several
  // sequences.
  boardFrom([
    [23, -3],
    [21, -2],
    [19, -3],
    [17, -2],
    [14, -3],
    [11, -2],
    [1, 2],
    [4, 3],
    [8, 2],
    [10, 2],
    [13, 3],
    [18, 3],
  ]),
  // A bear-off: black's fifteen men are all in its home board, still spread
  // across 19–24 so the orderings matter.
  boardFrom([
    [19, -2],
    [20, -3],
    [21, -3],
    [22, -3],
    [23, -2],
    [24, -2],
    [1, 2],
    [2, 3],
    [3, 3],
    [4, 2],
    [5, 2],
    [6, 3],
  ]),
];

describe("computer determinism", () => {
  it("[G42] REQ-DETERM — the computer answers the same question the same way", () => {
    for (const board of boards) {
      for (const dice of dicePairs) {
        // Only a position with more than one legal sequence can show a chooser
        // diverging, so the comparison is restricted to non-trivial questions.
        if (game.allSequences(game.cloneBoard(board), "black", [...dice]).length < 2) continue;

        for (const difficulty of difficulties) {
          const firstMoves = answerWith("chooseMoves", (mod) =>
            mod.chooseMoves(game.cloneBoard(board), "black", [...dice], difficulty),
          );
          const secondMoves = answerWith("chooseMoves", (mod) =>
            mod.chooseMoves(game.cloneBoard(board), "black", [...dice], difficulty),
          );
          expect(
            secondMoves.moves,
            `on ${positionText(board)}, with ${dice.join("-")} to play at ${difficulty}, it chose ${movesText(
              firstMoves.moves,
            )} the first time and ${movesText(secondMoves.moves)} the second time`,
          ).toEqual(firstMoves.moves);

          const firstDouble = answerWith("shouldAiDouble", (mod) =>
            mod.shouldAiDouble(game.cloneBoard(board), "black", { value: 1, owner: null }, difficulty),
          );
          const secondDouble = answerWith("shouldAiDouble", (mod) =>
            mod.shouldAiDouble(game.cloneBoard(board), "black", { value: 1, owner: null }, difficulty),
          );
          expect(
            secondDouble,
            `on ${positionText(board)}, with ${dice.join("-")} to play at ${difficulty}, it answered ${
              firstDouble.action
            } to a double the first time and ${secondDouble.action} the second time`,
          ).toEqual(firstDouble);

          const firstAccept = answerWith("shouldAiAccept", (mod) =>
            mod.shouldAiAccept(game.cloneBoard(board), "black", difficulty),
          );
          const secondAccept = answerWith("shouldAiAccept", (mod) =>
            mod.shouldAiAccept(game.cloneBoard(board), "black", difficulty),
          );
          expect(
            secondAccept,
            `on ${positionText(board)}, with ${dice.join("-")} to play at ${difficulty}, it answered ${
              firstAccept.action
            } to a double offered to it the first time and ${secondAccept.action} the second time`,
          ).toEqual(firstAccept);
        }
      }
    }
  });

  it("[G43] REQ-DETERM — the computer's server turn answers the same way twice", async () => {
    server = await startServer({ debug: true });

    const board: Board = { points: openingPoints(), bar: { white: 0, black: 0 }, off: { white: 0, black: 0 } };
    const dice = [6, 5];

    // Seeded into the move phase with fixed dice, so the cube decision and the
    // server's own roll are bypassed and only the move chooser can vary.
    const seed = (difficulty: (typeof difficulties)[number]) =>
      makeState({
        points: openingPoints(),
        bar: { white: 0, black: 0 },
        off: { white: 0, black: 0 },
        turn: "black",
        phase: "move",
        dice: [...dice],
        remainingDice: [...dice],
        difficulty,
      });

    for (const difficulty of difficulties) {
      await debugSetState(seed(difficulty));
      const first = await api("/api/ai", {});

      await debugSetState(seed(difficulty));
      const second = await api("/api/ai", {});

      expect(
        Array.isArray(first.aiMoves),
        `on ${positionText(board)}, with ${dice.join("-")} to play at ${difficulty}, your server did not report the moves its computer played`,
      ).toBe(true);

      expect(
        second.aiMoves,
        `on ${positionText(board)}, with ${dice.join("-")} to play at ${difficulty}, it played ${movesText(
          first.aiMoves,
        )} the first time and ${movesText(second.aiMoves)} the second time`,
      ).toEqual(first.aiMoves);
    }
  });
});
