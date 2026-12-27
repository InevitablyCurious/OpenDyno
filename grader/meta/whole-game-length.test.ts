// How long the whole-game player's game lasts (driver/lib/prng.mjs), whatever computer it meets.
//
// The spec leaves the computer's style open. Against one that goes by the race alone, the seed the
// grader plays gave a legal game of 168 turns each, and the check told a correct game that it "went on
// without ever ending". Its clock runs five minutes, at about five seconds for a turn each.
import { describe, expect, it } from "vitest";

import * as ai from "../../task/backgammon/golden/src/ai.ts";
import * as game from "../../task/backgammon/golden/src/game.ts";
import { DiceSource, OWN_THROWS } from "../driver/lib/prng.mjs";

type Move = { from: number; to: number; die: number };
type Board = Parameters<typeof game.cloneBoard>[0];
type Turn = { moves: Move[]; board: Board };
const race = (b: Board): number => game.pipCount(b, "white") - game.pipCount(b, "black");
const furthestBack = (b: Board): number => Math.max(b.bar.black ? 25 : 0, ...b.points.map((n, i) => (n < 0 ? 25 - i : 0)));
const most = (turns: Turn[], worth: (b: Board) => number): Turn | undefined =>
  turns.reduce<Turn | undefined>((best, turn) => (best && worth(best.board) >= worth(turn.board) ? best : turn), undefined);
/** Each one legal, the same every time, and allowed: some play well, some as badly as they can. */
const STYLES: Record<string, (b: Board, dice: number[]) => Turn | undefined> = {
  easy: (b, dice) => ai.chooseMoves(b, "black", dice, "easy"),
  medium: (b, dice) => ai.chooseMoves(b, "black", dice, "medium"),
  hard: (b, dice) => ai.chooseMoves(b, "black", dice, "hard"),
  "the race alone": (b, dice) => most(game.allSequences(b, "black", dice), race),
  "its worst": (b, dice) => most(game.allSequences(b, "black", dice), (x) => -ai.evaluate(x, "black")),
  "the last on its list": (b, dice) => game.allSequences(b, "black", dice).at(-1),
  "its back checkers first": (b, dice) => most(game.allSequences(b, "black", dice), (x) => x.off.black * 100 - furthestBack(x)),
};
/** The driver's own choice (driver/game.mjs pickMove). */
const pick = (b: Board, moves: Move[]): Move =>
  [...moves].sort((x, y) => {
    const score = (m: Move) => (m.to === 25 ? 10_000 + m.from : (m.from - m.to) * 100 + (b.points[m.from] !== 2 ? 1 : 0));
    return score(y) - score(x) || x.from - y.from || x.die - y.die;
  })[0]!;
const thrown = (d: number[]): number[] => (d[0] === d[1] ? [d[0]!, d[0]!, d[0]!, d[0]!] : d);

function throwsToTheEnd(seed: number, style: keyof typeof STYLES): number {
  const source = new DiceSource(seed);
  let board: Board = { points: game.startingPoints(), bar: { white: 0, black: 0 }, off: { white: 0, black: 0 } };
  let dice: number[] = source.nextOpening();
  while (dice[0] === dice[1]) dice = source.nextOpening();
  let turn: "white" | "black" = dice[0]! > dice[1]! ? "white" : "black";
  for (let throws = 1; throws < 1_000; throws++) {
    if (turn === "white") {
      const left = [...dice];
      for (let moves = game.legalMovesNow(board, "white", left); moves.length; moves = game.legalMovesNow(board, "white", left)) {
        const move = pick(board, moves);
        board = game.cloneBoard(board);
        game.applyMove(board, "white", move);
        left.splice(left.indexOf(move.die), 1);
      }
    } else {
      board = STYLES[style]!(board, dice)?.board ?? board;
    }
    if (game.checkWin(board, turn).won) return throws;
    turn = turn === "white" ? "black" : "white";
    dice = thrown(source.nextRoll(turn));
  }
  return Infinity;
}

describe("the whole game the grader plays", () => {
  it("is over within its clock against every style, on the seed it plays", () => {
    for (const style of Object.keys(STYLES)) expect(throwsToTheEnd(12345, style), style).toBeLessThanOrEqual(90);
  });
  it("is over in good time on other seeds, too", () => {
    const longest = Math.max(...Object.keys(STYLES).flatMap((style) => Array.from({ length: 40 }, (_, i) => throwsToTheEnd(i + 1, style))));
    expect(longest).toBeLessThanOrEqual(110);
  });
  it("starts with half a game of the seed's own dice", () => {
    const own = new DiceSource(7), again = new DiceSource(7);
    own.nextOpening(); again.nextOpening();
    const rolls = Array.from({ length: OWN_THROWS + 10 }, (_, i) => own.nextRoll(i % 2 ? "black" : "white"));
    expect(Array.from({ length: OWN_THROWS + 10 }, (_, i) => again.nextRoll(i % 2 ? "black" : "white"))).toEqual(rolls);
    expect(rolls.slice(0, OWN_THROWS).some((d) => d[0] !== d[1])).toBe(true);
    expect(rolls.slice(OWN_THROWS).every((d) => d[0] === d[1] && d[0]! >= 2)).toBe(true);
  });
});
