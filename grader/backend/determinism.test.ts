import { afterEach, beforeAll, describe, expect, it } from "vitest";
import { answerPart, offerPart, onePerPart, type Race } from "../lib/cube-parts.ts";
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
  toPlay,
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

// G43 JUDGES THE STATE, NOT THE ANSWER'S EXTRAS. `aiMoves` is a golden-only
// route extra the spec never promises; the keys read here are the ones the
// spec fixes on every serialized state, so a build that plays the same turn
// twice is judged on what it does promise.
function readState(answer: any): { state: any } | { unreadable: string } {
  if (!answer || typeof answer !== "object") {
    return { unreadable: "the answer was not a state object" };
  }
  if (!Array.isArray(answer.points)) {
    return { unreadable: "the answer carried no points array" };
  }
  if (!answer.bar || typeof answer.bar !== "object") {
    return { unreadable: "the answer carried no counts of the checkers on the bar" };
  }
  if (!answer.off || typeof answer.off !== "object") {
    return { unreadable: "the answer carried no counts of the checkers borne off" };
  }
  return {
    state: {
      points: answer.points,
      bar: { white: answer.bar.white, black: answer.bar.black },
      off: { white: answer.off.white, black: answer.off.black },
      turn: answer.turn ?? null,
      dice: answer.dice ?? null,
      remainingDice: answer.remainingDice ?? null,
    },
  };
}

// "one white checker on point 7", "no checker on point 7", "three black checkers on point 7".
function stackText(value: any, point: number): string {
  const n = Number(value);
  if (!Number.isFinite(n)) return `a checker count of ${JSON.stringify(value)} on point ${point}`;
  if (n === 0) return `no checker on point ${point}`;
  const colour = n > 0 ? "white" : "black";
  const count = Math.abs(n) === 1 ? "one" : String(Math.abs(n));
  return `${count} ${colour} checker${Math.abs(n) === 1 ? "" : "s"} on point ${point}`;
}

// "one white checker on the bar", "no black checker borne off", "two white checkers borne off".
function countText(value: any, colour: string, where: string): string {
  const n = Number(value);
  if (!Number.isFinite(n)) return `a ${colour} count of ${JSON.stringify(value)} ${where}`;
  if (n <= 0) return `no ${colour} checker ${where}`;
  return `${n === 1 ? "one" : n} ${colour} checker${n === 1 ? "" : "s"} ${where}`;
}

function diceText(value: any): string {
  if (!Array.isArray(value) || value.length === 0) return "no dice";
  return `the dice ${value.join("-")}`;
}

function sameDice(a: any, b: any): boolean {
  const left = Array.isArray(a) ? a : [];
  const right = Array.isArray(b) ? b : [];
  return left.length === right.length && left.every((value: any, i: number) => value === right[i]);
}

// The FIRST difference between the two resulting states, in plain words: the
// playable points (positive = white, negative = black), then the bar, the tray,
// the turn and the dice still to play.
function diffText(first: any, second: any): string {
  for (let point = 1; point <= 24; point++) {
    const left = first?.points?.[point] ?? 0;
    const right = second?.points?.[point] ?? 0;
    if (left !== right) {
      return `one time it left ${stackText(left, point)}, another time ${stackText(right, point)}`;
    }
  }
  for (const colour of ["white", "black"]) {
    const left = first?.bar?.[colour];
    const right = second?.bar?.[colour];
    if (left !== right) {
      return `one time it left ${countText(left, colour, "on the bar")}, another time ${countText(
        right,
        colour,
        "on the bar",
      )}`;
    }
  }
  for (const colour of ["white", "black"]) {
    const left = first?.off?.[colour];
    const right = second?.off?.[colour];
    if (left !== right) {
      return `one time it left ${countText(left, colour, "borne off")}, another time ${countText(
        right,
        colour,
        "borne off",
      )}`;
    }
  }
  if ((first?.turn ?? null) !== (second?.turn ?? null)) {
    return `the first ended its turn with ${first?.turn ?? "nobody"} to move, the second with ${
      second?.turn ?? "nobody"
    } to move`;
  }
  if (!sameDice(first?.dice, second?.dice)) {
    return `one time it left ${diceText(first?.dice)}, another time ${diceText(second?.dice)}`;
  }
  if (!sameDice(first?.remainingDice, second?.remainingDice)) {
    return `one time it left ${diceText(first?.remainingDice)} still to play, another time ${diceText(
      second?.remainingDice,
    )} still to play`;
  }
  // The bars and trays are read as white/black pairs, so the only part of the
  // compared points array not already described above is its non-playing slots.
  const leftSlots: any[] = Array.isArray(first?.points) ? first.points : [];
  const rightSlots: any[] = Array.isArray(second?.points) ? second.points : [];
  for (let slot = 0; slot < Math.max(leftSlots.length, rightSlots.length); slot++) {
    if ((leftSlots[slot] ?? 0) !== (rightSlots[slot] ?? 0)) {
      return `the first's points array held ${leftSlots[slot] ?? 0} in slot ${slot}, the second's held ${
        rightSlots[slot] ?? 0
      } in slot ${slot}`;
    }
  }
  return "the two states are not the same, but they differ in nothing this check reads";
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
            `[needs: G40] on ${positionText(board)}, with ${toPlay("black", dice)} at ${difficulty}, it chose ${movesText(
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
            `[needs: G40] on ${positionText(board)}, with ${toPlay("black", dice)} at ${difficulty}, it answered ${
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
            `[needs: G40] on ${positionText(board)}, with ${toPlay("black", dice)} at ${difficulty}, it answered ${
              firstAccept.action
            } to a double offered to it the first time and ${secondAccept.action} the second time`,
          ).toEqual(firstAccept);
        }
      }
    }
    // The boards above are all one answer to a computer whose win chance climbs slower or faster than
    // ours: its cube decisions are asked for in one race from each part of its own (lib/cube-parts.ts),
    // five times over, as one that picks at random gives the same answer twice often enough.
    for (const difficulty of difficulties) {
      const chanceOf = (race: Race): number => Number(answerWith("winProbability", (mod) => mod.winProbability(race, "black")));
      const offers = onePerPart(chanceOf, (c) => offerPart(c, difficulty === "medium" ? "medium" : "hard"));
      const answers = onePerPart(chanceOf, (c) => answerPart(c, difficulty));
      for (const race of [...Object.values(offers).flat(), ...Object.values(answers).flat()]) {
        const own = () => answerWith("shouldAiDouble", (mod) => mod.shouldAiDouble(game.cloneBoard(race), "black", { value: 1, owner: null }, difficulty));
        const reply = () => answerWith("shouldAiAccept", (mod) => mod.shouldAiAccept(game.cloneBoard(race), "black", difficulty));
        const first = { own: own(), reply: reply() };
        for (let again = 0; again < 4; again++) {
          const next = { own: own(), reply: reply() };
          expect(next.own, `[needs: G40] on ${positionText(race)}, at ${difficulty}, whether to double came out ${first.own.action} one time and ${next.own.action} another`).toEqual(first.own);
          expect(next.reply, `[needs: G40] on ${positionText(race)}, at ${difficulty}, it answered ${first.reply.action} to a double offered to it one time and ${next.reply.action} another`).toEqual(first.reply);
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

    // Five turns a setting, not two: a computer that picks at random among a few
    // plays gives the same one twice often enough to pass, and a later grade then
    // told the model it had broken something (re-grade 2026-12-13: five saved
    // builds passed one grade and failed the next, untouched).
    for (const difficulty of difficulties) {
      const where = `on ${positionText(board)}, with ${toPlay("black", dice)} at ${difficulty}`;
      let firstState: unknown = null;
      for (let turn = 1; turn <= 5; turn++) {
        await debugSetState(seed(difficulty));
        const answer = readState(await api("/api/ai", {}));

        // A setup guard, never a determinism claim: an answer this check cannot
        // read is the grader looking at the wrong thing, and G16 is what promises
        // the server answers at all.
        const unreadable = "unreadable" in answer ? answer.unreadable : null;
        expect(
          unreadable,
          `[setup] [needs: G16] ${where}, ${unreadable ?? ""}`,
        ).toBeNull();

        const state = "state" in answer ? answer.state : null;
        if (turn === 1) firstState = state;
        expect(
          state,
          `${where}, ${diffText(firstState, state)}`,
        ).toEqual(firstState);
      }
    }
  });
});
