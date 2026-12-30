import fs from "node:fs";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import {
  PORT,
  api,
  debugRollVerified,
  debugSetState,
  describePosition,
  emptyPoints,
  freePort,
  freshCheckout,
  getState,
  loadEngine,
  makeState,
  movesInWords,
  openingPoints,
  startServer,
  stopServer,
  ordinaryTurn,
  toPlay,
} from "../lib/harness.ts";
import * as golden from "../fixtures/golden-game.ts";
import { duel } from "../lib/levels.ts";

type Player = "white" | "black";
type Difficulty = "easy" | "medium" | "hard";
type Move = { from: number; to: number; die: number };
type Board = {
  points: number[];
  bar: { white: number; black: number };
  off: { white: number; black: number };
};

const DIFFICULTIES: Difficulty[] = ["easy", "medium", "hard"];

const sortedDice = (dice: number[]) => [...dice].sort((a, b) => a - b);

function sameMove(a: Move, b: Move): boolean {
  return a.from === b.from && a.to === b.to && a.die === b.die;
}

function moveText(m: Move): string {
  const from = m.from === 0 ? "bar" : String(m.from);
  const to = m.to === 25 ? "off" : String(m.to);
  return `${from} to ${to}`;
}

function isMove(m: unknown): m is Move {
  return (
    typeof m === "object" &&
    m !== null &&
    Number.isFinite((m as Move).from) &&
    Number.isFinite((m as Move).to) &&
    Number.isFinite((m as Move).die)
  );
}

function removeDie(remaining: number[], die: number): void {
  const idx = remaining.indexOf(die);
  expect(idx).toBeGreaterThanOrEqual(0);
  if (idx >= 0) {
    remaining.splice(idx, 1);
  }
}

function cloneBoardFromState(state: any): Board {
  return {
    points: [...state.points],
    bar: { ...state.bar },
    off: { ...state.off },
  };
}

function mulberry32(seed: number): () => number {
  let t = seed >>> 0;
  return () => {
    t += 0x6d2b79f5;
    let r = Math.imul(t ^ (t >>> 15), 1 | t);
    r ^= r + Math.imul(r ^ (r >>> 7), 61 | r);
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
  };
}

function rollDice(rng: () => number): number[] {
  const d1 = 1 + Math.floor(rng() * 6);
  const d2 = 1 + Math.floor(rng() * 6);
  return d1 === d2 ? [d1, d1, d1, d1] : [d1, d2];
}

function waitForExitWithTimeout(
  proc: ChildProcessWithoutNullStreams,
  timeoutMs: number,
): Promise<{ code: number | null; signal: NodeJS.Signals | null; timedOut: boolean }> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      try {
        proc.kill("SIGKILL");
      } catch {
        // best-effort cleanup only
      }
      resolve({ code: proc.exitCode, signal: proc.signalCode, timedOut: true });
    }, timeoutMs);

    // `close`, not `exit`: `exit` can fire before the piped stdout/stderr are
    // drained, so the port-in-use message the gate reads could still be in
    // flight — a correct app failing on a partial read (lib/harness.ts waits
    // on `close` for the same reason).
    proc.once("close", (code, signal) => {
      clearTimeout(timer);
      resolve({ code, signal, timedOut: false });
    });
  });
}

describe("Backgammon backend gates 14-30 (the computer's engine)", () => {
  describe("[G14] REQ-AILEGAL — AI legality + hard beats easy (seeded self-play)", () => {
    let game: any;
    let ai: any;
    const originalRandom = Math.random;

    function randomReachablePosition(rng: () => number): { board: Board; player: Player } {
      let board: Board = {
        points: [...game.startingPoints()],
        bar: { white: 0, black: 0 },
        off: { white: 0, black: 0 },
      };
      let player: Player = "white";

      const prepHalfTurns = 1 + Math.floor(rng() * 7);
      for (let i = 0; i < prepHalfTurns; i++) {
        const dice = rollDice(rng);
        const remaining = [...dice];

        while (remaining.length > 0) {
          const legal = game.legalMovesNow(board, player, remaining) as Move[];
          if (legal.length === 0) break;

          const pick = legal[Math.floor(rng() * legal.length)];
          game.applyMove(board, player, pick);
          removeDie(remaining, pick.die);
        }

        const win = game.checkWin(board, player);
        if (win.won) {
          board = {
            points: [...game.startingPoints()],
            bar: { white: 0, black: 0 },
            off: { white: 0, black: 0 },
          };
          player = "white";
          continue;
        }

        player = game.opponent(player);
      }

      return { board: game.cloneBoard(board), player };
    }

    function replayAndAssertLegal(
      startBoard: Board,
      player: Player,
      dice: number[],
      moves: Move[],
    ): { board: Board; indeterminate: boolean } {
      // Replay in GOLDEN state for the legality judgement, so a wrong build
      // engine never corrupts it. The build's own engine is replayed in
      // parallel only to decide the discrimination below (did the build's
      // engine itself offer the move the AI picked?).
      const goldenBoard = golden.cloneBoard(startBoard);
      const goldenRemaining = [...dice];
      const buildBoard = game.cloneBoard(startBoard);
      const buildRemaining = [...dice];

      for (const move of moves) {
        if (!isMove(move)) {
          // Cannot be mapped to a from/to/die — do not accuse, report
          // INDETERMINATE for this game.
          return { board: buildBoard, indeterminate: true };
        }

        const goldenLegal = golden.legalMovesNow(goldenBoard, player, goldenRemaining) as Move[];
        const legal = goldenLegal.some((candidate) => sameMove(candidate, move));
        if (!legal) {
          const buildLegal = game.legalMovesNow(buildBoard, player, buildRemaining) as Move[];
          const buildOffered = buildLegal.some((candidate) => sameMove(candidate, move));
          if (buildOffered) {
            // The ENGINE lied: it offered a move the rules forbid, and the
            // chooser picked it. Never told as AI illegality.
            expect(
              false,
              `[aspect: engine] [needs: G40] with ${describePosition(startBoard).replace(/; dice left none$/, "")}, and ${toPlay(player, dice)}, your engine offered ${moveText(move)} as a legal move, and the move-chooser picked it`,
            ).toBe(true);
            return { board: buildBoard, indeterminate: false };
          }
          // Truly illegal per the golden oracle, and not offered by the build's
          // engine either — the AI's own fault (falls to G14's general line).
          expect(legal, "[needs: G40] your move-chooser's moves are not legal").toBe(true);
          return { board: buildBoard, indeterminate: false };
        }

        golden.applyMove(goldenBoard, player, move);
        removeDie(goldenRemaining, move.die);
        game.applyMove(buildBoard, player, move);
        removeDie(buildRemaining, move.die);
      }

      return { board: buildBoard, indeterminate: false };
    }

    beforeAll(async () => {
      ({ game, ai } = await loadEngine());
    });

    afterAll(() => {
      Math.random = originalRandom;
    });

    // The computer's choice, as a check reaches it: a chooser that throws has
    // no move to judge, and its crash is G38's finding, not G14's (run
    // 1794856383 round 1: hard's chooseMoves threw on a no-move position in
    // self-play, and G14 told a player "the skill setting doesn't seem to
    // change anything" — the build's server never asks it with no move).
    function choose(board: Board, player: Player, dice: number[], difficulty: Difficulty) {
      try {
        return ai.chooseMoves(game.cloneBoard(board), player, [...dice], difficulty) as {
          moves: Move[];
          board: Board;
        };
      } catch (err) {
        throw new Error(`[aspect: throws] [needs: G38 G40] chooseMoves threw at ${difficulty}: ${(err as Error).message}`);
      }
    }

    // A position with no legal move for black: its one piece on 18, outside its
    // home board, and every point from 19 to 24 held by two white pieces.
    it("[G38] REQ-AILEGAL — the computer's chooser answers a turn with no move", () => {
      const points = new Array(26).fill(0);
      points[18] = -1;
      for (let p = 19; p <= 24; p++) points[p] = 2;
      const board: Board = { points, bar: { white: 0, black: 0 }, off: { white: 3, black: 14 } };
      for (const difficulty of DIFFICULTIES) {
        const before = JSON.stringify(board);
        let result: { moves: Move[]; board: Board } | null = null;
        let threw: string | null = null;
        try {
          result = ai.chooseMoves(game.cloneBoard(board), "black", [6, 5], difficulty);
        } catch (err) {
          threw = (err as Error).message;
        }
        expect(threw, `[brief] [aspect: throws] [needs: G40] chooseMoves threw at ${difficulty} with no legal move: ${threw}`).toBeNull();
        expect(result?.moves ?? null, `[brief] [needs: G40] ${Array.isArray(result?.moves) ? "[aspect: moves] " : ""}on the ${difficulty} setting, ${movesInWords(Array.isArray(result?.moves) ? result.moves : [])}`).toEqual([]);
        expect(JSON.stringify(result?.board), `[brief] [aspect: board] [needs: G40] on the ${difficulty} setting`).toBe(before);
      }
    });

    it("[G14] REQ-AILEGAL — chooseMoves always returns legal move sequences", () => {
      const seed = 0x13a4b6c8;
      Math.random = mulberry32(seed);

      const samples = 200;
      let indeterminate = 0;
      for (let i = 0; i < samples; i++) {
        const { board, player } = randomReachablePosition(Math.random);
        const dice = rollDice(Math.random);

        let positionIndeterminate = false;
        for (const difficulty of DIFFICULTIES) {
          const start = game.cloneBoard(board);
          const result = choose(board, player, dice, difficulty);

          const replayed = replayAndAssertLegal(start, player, [...dice], result.moves);
          if (replayed.indeterminate) {
            positionIndeterminate = true;
            break;
          }
          expect(result.board, "[aspect: board] [needs: G40]").toEqual(replayed.board);

          // The brief: the board handed in is unchanged afterward. Asked on a copy
          // of its own, so a chooser that writes on it spoils no other judgement.
          const given = game.cloneBoard(board);
          const before = JSON.stringify(given);
          ai.chooseMoves(given, player, [...dice], difficulty);
          expect(
            JSON.stringify(given) === before,
            `[aspect: given] [needs: G40] with ${describePosition(start).replace(/; dice left none$/, "")}, and ${toPlay(player, dice)} at ${difficulty}, the board handed to the move-chooser was changed by it`,
          ).toBe(true);
        }
        if (positionIndeterminate) indeterminate++;
      }
      expect(
        indeterminate,
        `[aspect: indeterminate] [needs: G40] ${indeterminate} of ${samples} positions returned a move that could not be read as a from-point, a to-point and a die, so those games were not judged`,
      ).toBe(0);
    });

    it("[G14] REQ-AISTRENGTH — hard(black) wins more than easy(white) in seeded self-play", () => {
      const seed = 0x5eed1337;
      Math.random = mulberry32(seed);

      const games = 25;
      let hardWins = 0;
      let easyWins = 0;
      let noResult = 0;
      // Unfinished games whose checkers no longer add up to 15 a side (on the points, the bar
      // and borne off): proof run 1796155153's engine dropped checkers while bearing off, so its
      // games stopped with an empty board and white 14, black 11 borne off — every later turn a
      // pass. The line says so; "19 were still going" alone was told twice without a change.
      const uncounted: { white: number; black: number }[] = [];

      for (let g = 0; g < games; g++) {
        const start = game.createGame("medium");
        const board = cloneBoardFromState(start);
        let player: Player = "white";
        let winner: Player | null = null;

        for (let halfTurns = 0; halfTurns < 400; halfTurns++) {
          const dice = rollDice(Math.random);
          const difficulty: Difficulty = player === "black" ? "hard" : "easy";
          const choice = choose(board, player, dice, difficulty);
          board.points = [...choice.board.points];
          board.bar = { ...choice.board.bar };
          board.off = { ...choice.board.off };

          const win = game.checkWin(board, player);
          if (win.won) {
            winner = player;
            break;
          }

          player = game.opponent(player);
        }

        if (winner === "black") hardWins++;
        else if (winner === "white") easyWins++;
        else {
          noResult++;
          const count = (white: boolean) =>
            board.points.reduce((n, v) => n + (white ? Math.max(v, 0) : Math.max(-v, 0)), 0) +
            (white ? board.bar.white + board.off.white : board.bar.black + board.off.black);
          const tally = { white: count(true), black: count(false) };
          if (tally.white !== 15 || tally.black !== 15) uncounted.push(tally);
        }
      }

      // Most games still going is the finding, not who won the few that ended (proof run 1796155153, 2026-12-01:
      // "hard won 0 of 25 games against easy's 4 (21 unfinished)" was told three rounds as strength, while
      // the measured fault was games that never end). Told with the counts, so it is true for any number.
      expect(
        noResult * 2 <= games,
        `[aspect: unfinished] [needs: G40] ${hardWins + easyWins} of ${games} games came to an end; ${noResult} were still going after 200 turns a side${
          uncounted.length
            ? `, and in ${uncounted.length} of those the checkers no longer added up to 15 a side on the points, the bar and borne off (one stopped with white ${uncounted[0].white} and black ${uncounted[0].black})`
            : ""
        }`,
      ).toBe(true);
      expect(hardWins, `[aspect: strength] [needs: G40] hard won ${hardWins} of ${games} games against easy's ${easyWins} (${noResult} unfinished)`).toBeGreaterThan(
        easyWins,
      );
      // Bounded by the runner's deadline for this file (report.mjs
      // runnerBudgetMs), not by vitest's 60 s: the self-play is synchronous, so
      // vitest's timer only fires after it returns — and then fails a skill check
      // that passed. Run 1794897794's hard chooser (p99 0.5 s, max 1.3 s a move)
      // played its 25 games in 119 s, hard winning, and was told "the skill
      // setting doesn't seem to change anything". Code that does not return is
      // stopped by the runner's deadline and comes back not_run, told to no one.
    }, 600_000);

    // Two games a set of dice, sides swapped, each side first as often (lib/levels.ts).
    const levels = (better: Difficulty, worse: Difficulty) =>
      duel((n) => {
        const dice = mulberry32(0x1e7e15 + (n >> 1));
        const side: Player = n % 2 ? "white" : "black";
        const board = cloneBoardFromState(game.createGame("medium"));
        let player: Player = (n >> 1) % 2 ? "white" : "black";
        if (n % 2) player = game.opponent(player);
        for (let halfTurns = 0; halfTurns < 400; halfTurns++) {
          const choice = choose(board, player, rollDice(dice), player === side ? better : worse);
          board.points = [...choice.board.points];
          board.bar = { ...choice.board.bar };
          board.off = { ...choice.board.off };
          if (game.checkWin(board, player).won) return player === side;
          player = game.opponent(player);
        }
        return null;
      });
    const inHundred = (won: number, games: number) => Math.floor((100 * won) / Math.max(1, games));

    it("[G14] REQ-AILEVELS — medium wins at least 55 games in 100 against easy", () => {
      const { won, games, verdict } = levels("medium", "easy");
      expect(verdict, `[aspect: mediumeasy] [needs: G40] medium won ${won} of ${games} games against easy, ${inHundred(won, games)} in 100`).not.toBe("not");
    }, 600_000);

    it("[G14] REQ-AILEVELS — hard wins at least 55 games in 100 against medium", () => {
      const { won, games, verdict } = levels("hard", "medium");
      expect(verdict, `[aspect: hardmedium] [needs: G40] hard won ${won} of ${games} games against medium, ${inHundred(won, games)} in 100`).not.toBe("not");
    }, 600_000);
  });

});
