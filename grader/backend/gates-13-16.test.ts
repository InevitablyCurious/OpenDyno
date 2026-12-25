import fs from "node:fs";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import {
  PORT,
  SEED_RANDOM,
  answerWithin,
  api,
  debugRoll,
  debugRollVerified,
  debugSetState,
  describePosition,
  emptyPoints,
  freePort,
  freshCheckout,
  getState,
  loadEngine,
  makeState,
  openingPoints,
  resolveBootCommand,
  sceneInWords,
  startServer,
  stopServer,
  toPlay,
  ordinaryTurn,
  leavesOut,
} from "../lib/harness.ts";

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

describe("Backgammon backend gates 13-16", () => {
  describe("[G13] REQ-TURN — turn-flow integrity (via server)", () => {
    let server: Awaited<ReturnType<typeof startServer>>;

    // A FRESH SERVER FOR EVERY CHECK (operator, 2026-11-17 audit, class 6): what a build
    // carries between games — finished games, the score, anything it keeps — never
    // leaks from one check into the next. Run 1794873096's computer never doubled
    // until a game had been finished on its server; sharing one server across the
    // file let earlier checks finish games and the cube checks passed.
    beforeEach(async () => {
      server = await startServer({ debug: true });
      expect(server.baseUrl).toContain(`:${PORT}`);
    });

    afterEach(async () => {
      await stopServer(server);
    });

    it("[G13] REQ-TURN — no die reuse after consumption", async () => {
      // An ordinary turn from the opening position: a new game starts with the
      // opening roll (G31), which is not this check's subject.
      await ordinaryTurn({ difficulty: "easy" });
      let state = await debugRollVerified([3, 1]);
      expect(state.phase).toBe("move");
      expect(sortedDice(state.remainingDice)).toEqual([1, 3]);

      const moveUsingThree = (state.legalMoves as Move[]).find((m) => m.die === 3);
      expect(moveUsingThree, `[aspect: missingmove] ${leavesOut(state, "every move for the 3")}`).toBeTruthy();
      if (!moveUsingThree) return;

      state = await api("/api/move", {
        from: moveUsingThree.from,
        to: moveUsingThree.to,
        die: 3,
      });
      expect(sortedDice(state.remainingDice), `the 3 of a 3 and a 1 is played, and the numbers left read ${state.remainingDice}`).toEqual([1]);

      const secondAttempt = await api("/api/move", {
        from: moveUsingThree.from,
        to: moveUsingThree.to,
        die: 3,
      });
      expect(
        sortedDice(secondAttempt.remainingDice),
        `the 3 is sent again after it has been played, and the numbers left read ${secondAttempt.remainingDice}`,
      ).toEqual([1]);
    });

    it("[G13] REQ-TURN — End Turn accepted early", async () => {
      // End Turn works only when the turn is over (chunk-03). A refusal may be an
      // error status or the state unchanged: both are right.
      const board = (s: any): string => JSON.stringify([s.points, s.bar, s.off]);
      const same = (a: any, b: any): boolean =>
        a.turn === b.turn && a.phase === b.phase && board(a) === board(b) && JSON.stringify(sortedDice(a.remainingDice ?? [])) === JSON.stringify(sortedDice(b.remainingDice ?? []));
      const early = async (when: string): Promise<void> => {
        const before = await getState();
        await api("/api/endturn", {}).catch(() => undefined);
        const after = await getState();
        const moved = board(after) !== board(before) ? ", with checkers moved" : "";
        expect(
          same(before, after),
          `[aspect: endturn] End Turn ${when} takes your state from turn ${before.turn}, phase ${before.phase} to turn ${after.turn}, phase ${after.phase}${moved}`,
        ).toBe(true);
      };
      await ordinaryTurn({ difficulty: "easy" });
      const rolled = await debugRollVerified([3, 1]);
      await early(`with ${(rolled.legalMoves as Move[]).length} moves still to choose from`);
      await ordinaryTurn({ difficulty: "easy" });
      await early("before the player has rolled");
    });

    it("[G25] REQ-TURN — the computer takes its turn", async () => {
      // An ordinary turn from the opening position: a new game starts with the
      // opening roll (G31), which is not this check's subject.
      await ordinaryTurn({ difficulty: "easy" });
      let state = await debugRollVerified([4, 2]);
      // No move after the roll is not the computer's finding: the
      // movable-checker gate reports it when an ordinary roll gives none either
      // (a needs marker, harness/adapters/challenge/stages.py).
      const noMove = "[aspect: nomove] [needs: REQ-HINT/hint F03]";
      expect(state.turn, "[aspect: afterroll] after the roll the turn was not white's").toBe("white");
      expect(state.phase, noMove).toBe("move");

      // A player plays a move the game shows, and tries the next one when a
      // move is refused. Run 1790615587's server listed moves with the smaller
      // die and refused them while the larger had a move; always sending the
      // first listed move ran the turn out and told "the computer never takes
      // its turn". A game that takes none of the moves it lists is the
      // played-move gate's finding.
      // Played out when the dice are used up, or the server says so: a player
      // stops when there is nothing left to play (run 1794856383's build left
      // turnOver false with no dice, the loop tried moves the game rightly
      // refused, and "the computer never takes its turn" was told before the
      // computer was ever reached). Playing the player's roll is this check's
      // SETUP: when it fails the computer was never judged. [setup]: it waits on
      // the check that owns the step; if that check passed, the grader's own
      // equipment failed and the run stops with a GRADER ALARM (stages.py).
      // At the server phase the page checks are not graded: G23's played move
      // ("a legal move sent to /api/move came back with the board unchanged")
      // owns a refused move there, and G13's turn flow a roll that won't play
      // out. Waiting on page checks alone, a server that refused every move
      // raised a GRADER ALARM (two-round pairs test, 12-23).
      const refused = "[setup] [needs: F92 G23] the game refused every move it listed";
      const playedOut = (s: any): boolean => Boolean(s.turnOver) || (s.remainingDice ?? []).length === 0;
      let moveSteps = 0;
      while (!playedOut(state) && moveSteps < 16) {
        const legalMoves = (state.legalMoves ?? []) as Move[];
        expect(legalMoves.length, moveSteps === 0 ? noMove : "[aspect: stuckroll] the turn is mid-roll with no legal move left").toBeGreaterThan(0);
        const before = JSON.stringify(state.remainingDice);
        let taken = false;
        for (const m of legalMoves) {
          const next = await api("/api/move", { from: m.from, to: m.to, die: m.die });
          if (next.turnOver || JSON.stringify(next.remainingDice) !== before) {
            state = next;
            taken = true;
            break;
          }
        }
        expect(taken, refused).toBe(true);
        moveSteps++;
      }

      expect(playedOut(state), "[setup] [needs: F92 F47 G13 G23] the player's roll could not be played out").toBe(true);

      // The computer's turn, however the app runs it: step by step through
      // /api/ai, or whole inside /api/endturn. Run 1790608868's server played
      // it inside end turn — black moved and the roll came back to the player,
      // who watched the computer take its turn — and was told the computer
      // "just sits there". Its pieces moving is the computer taking its turn.
      const blackOf = (s: any) =>
        JSON.stringify([(s.points as number[]).map((n) => Math.min(n, 0)), s.bar.black, s.off.black]);
      const blackBefore = blackOf(state);
      state = await api("/api/endturn", {});

      let guard = 0;
      while (state.turn !== "white" && guard < 12) {
        state = state.turn === "black" ? await api("/api/ai", {}) : await getState();
        // The computer moved and then stopped to offer a double, with moves still
        // to play: the player watches it play once and wait on an answer, not
        // "never take its turn" (run 1791385175: the offer came after its first
        // move, on easy, which never offers). Told as what was seen.
        expect(
          state.phase === "doubleOffered" && blackOf(state) !== blackBefore,
          "[aspect: offered] the computer moved, then stopped partway through its turn to offer a double",
        ).toBe(false);
        guard++;
      }

      expect(state.turn).toBe("white");
      expect(blackOf(state), "[brief] [aspect: skipped] the roll came back to white and black never moved").not.toBe(blackBefore);

      // And the turn right after an opening the PLAYER won. The opening's dice are the first
      // turn's alone; run 1798154219's server took "the last roll was the opening's" to mean the
      // computer had played, and skipped it — every game the player starts, and no check met it.
      await api("/api/new", { difficulty: "easy" });
      state = await debugRollVerified([6, 5]);
      for (let step = 0; step < 4 && state.turn === "white" && state.legalMoves.length > 0; step++) {
        const m = state.legalMoves[0]!;
        state = await api("/api/move", { from: m.from, to: m.to, die: m.die });
      }
      const openingPlayed = blackOf(state);
      await debugRoll([2, 1]);
      state = await api("/api/endturn", {});
      let calls = 0;
      for (; state.turn === "black" && calls < 12; calls++) state = await api("/api/ai", {});
      expect(
        blackOf(state) !== openingPlayed && state.turn === "white",
        `[aspect: afteropening] [needs: G31] the player wins the opening 6-5, plays it and ends the turn, and ${blackOf(state) === openingPlayed ? "none of the computer's pieces move" : "the computer's pieces move"} in ${calls === 1 ? "1 call" : `${calls} calls`} to POST /api/ai, with turn ${JSON.stringify(state.turn)} after them`,
      ).toBe(true);
    });

    it("[G13] REQ-TURN — auto-pass when stuck on bar", async () => {
      // A REAL position, 15 a side, as the spec promises every seed is
      // (chunk-03.md: "exactly 15 checkers per side"). It was 1 white and 4
      // black, which an app that validates positions rightly refuses — failing
      // a turn-flow gate over our board. White's entry points for the 2-4
      // (23 and 21) are blocked; the other checkers sit where they touch
      // neither entry nor the pass.
      const points = emptyPoints();
      points[23] = -2;
      points[21] = -2;
      points[24] = -11;
      points[6] = 14;

      await debugSetState(
        makeState({
          points,
          bar: { white: 1, black: 0 },
          turn: "white",
          phase: "roll",
          dice: [],
          remainingDice: [],
          message: "",
        }),
      );

      const state = await debugRollVerified([2, 4]);

      // A stuck player exists only once pieces come in off the bar where they
      // should (G06: run 1790633807's entered at the wrong end and were never
      // stuck); a turn that ends with no word of it is the notice gate's (F05).
      // turnOver and the empty move list are the server's contract: told by the
      // team as exactly that (operator 2026-11-23: no untold checks) — run
      // 1794516809 was told "a die gets used twice, the turn doesn't come back"
      // for a missing turnOver alone, the wrong voice and the wrong fault.
      const legal = Array.isArray(state.legalMoves) ? `${state.legalMoves.length} legal moves` : "no legalMoves list";
      const entry = `[aspect: stuckstate] [brief] [needs: G06] a turn stuck on the bar answered turnOver ${state.turnOver} with ${legal}`;
      const notice = `[aspect: message] [needs: F05] a turn stuck on the bar answered with the message "${state.message}"`;
      expect(state.turnOver, entry).toBe(true);
      expect(Array.isArray(state.legalMoves), entry).toBe(true);
      expect(state.legalMoves.length, entry).toBe(0);
      expect(typeof state.message, notice).toBe("string");
      expect(state.message.trim().length, notice).toBeGreaterThan(0);
      expect(state.message, notice).toMatch(/no moves available/i);
    });

    it("[G13] REQ-TURN — a request out of turn is ignored", async () => {
      const shapeOf = (s: any): string =>
        JSON.stringify([s.turn, s.phase, sortedDice(s.dice ?? []), sortedDice(s.remainingDice ?? []), s.points, s.bar, s.off, s.winner]);
      const sceneOf = (s: any): string => {
        const dice = Array.isArray(s.remainingDice) ? s.remainingDice : [];
        return dice.length > 0
          ? sceneInWords(s, s.turn === "black" ? "black" : "white", dice)
          : describePosition({ points: s.points, bar: s.bar, off: s.off }).replace(/; dice left none$/, "");
      };
      // What changed, in the order a reader looks: whose turn and the phase, the
      // dice, the board, a winner.
      const changes = (a: any, b: any): string => {
        const out: string[] = [];
        if (a.turn !== b.turn || a.phase !== b.phase) out.push("turn " + a.turn + ", phase " + a.phase + " became turn " + b.turn + ", phase " + b.phase);
        const left = (s: any) => sortedDice(s.remainingDice ?? []).join(" and ") || "none";
        if (JSON.stringify(sortedDice(a.dice ?? [])) !== JSON.stringify(sortedDice(b.dice ?? [])) || left(a) !== left(b)) out.push("the numbers to play went from " + left(a) + " to " + left(b));
        if (JSON.stringify([a.points, a.bar, a.off]) !== JSON.stringify([b.points, b.bar, b.off])) out.push("checkers moved");
        if (a.winner !== b.winner) out.push("the winner went from " + (a.winner ?? "nobody") + " to " + (b.winner ?? "nobody"));
        return out.join(", ");
      };
      const unchanged = async (when: string, sent: string, body: any): Promise<void> => {
        const route = sent.replace(/^POST /, "");
        const before = await getState();
        await api(route, body).catch(() => undefined);
        const after = await getState();
        expect(
          shapeOf(before) === shapeOf(after),
          `[aspect: wrongmoment] ${sent} ${when} changes the game: ${changes(before, after)} — ${sceneOf(after)}`,
        ).toBe(true);
      };

      // The computer's turn after End Turn (turn black, phase roll): a roll or a
      // move there is refused and the game stays as it was.
      await debugSetState(makeState({ points: openingPoints(), turn: "black", phase: "roll" }));
      let state = await getState();
      if (state.turn === "black") {
        await unchanged("on the computer's turn", "POST /api/roll", {});
        await unchanged("on the computer's turn", "POST /api/move", { from: 13, to: 7, die: 6 });
      }

      // The computer's turn via the opening roll (turn black, phase move): the
      // computer won the opening and its dice are on the table; a move is refused.
      await api("/api/new", {});
      await api("/api/debug/roll", { dice: [1, 6] });
      state = await api("/api/roll", {});
      if (state.turn === "black") {
        await unchanged("on the computer's turn", "POST /api/move", { from: 13, to: 7, die: 6 });
        await unchanged("on the computer's turn", "POST /api/roll", {});
      }

      // The player's turn, before the roll: the computer's route is refused.
      await ordinaryTurn({ difficulty: "easy" });
      await unchanged("on the player's turn before the roll", "POST /api/ai", {});

      // Once the game is over, reached by play: every route is refused.
      const points = emptyPoints();
      points[1] = 1;
      points[13] = -15;
      await debugSetState(makeState({
        points,
        bar: { white: 0, black: 0 },
        off: { white: 14, black: 0 },
        turn: "white",
        phase: "roll",
        dice: [],
        remainingDice: [],
      }));
      const last = await debugRollVerified([1, 2]).catch(() => null);
      const off = ((last?.legalMoves ?? []) as Move[]).find((m) => m.from === 1 && m.to === 25);
      state = off ? await api("/api/move", { from: off.from, to: off.to, die: off.die }).catch(() => null) : null;
      if (state && state.winner) {
        await unchanged("after the game is over", "POST /api/roll", {});
        await unchanged("after the game is over", "POST /api/move", { from: 1, to: 25, die: 1 });
        await unchanged("after the game is over", "POST /api/double", {});
        await unchanged("after the game is over", "POST /api/ai", {});
      }
    });

    it("[G13] REQ-TURN — turnOver is right at every moment", async () => {
      // The player wins the opening roll: turn white, phase move, moves to play.
      await api("/api/new", {});
      await api("/api/debug/roll", { dice: [6, 1] });
      let state = await api("/api/roll", {});
      // Judged only at the moment it names: white won the opening and has moves.
      if (state.turn === "white" && state.phase === "move" && (state.legalMoves ?? []).length > 0)
        expect(state.turnOver, `[aspect: turnover] after white won the opening roll, turnOver is ${state.turnOver} while white has moves to play`).toBe(false);

      // A normal roll that leaves a move; one move played with another left; the
      // last move; then the last move undone.
      await ordinaryTurn({ difficulty: "easy" });
      state = await debugRollVerified([3, 1]);
      if ((state.legalMoves ?? []).length > 0)
        expect(state.turnOver, `[aspect: turnover] after the roll, turnOver is ${state.turnOver} while white has moves to play`).toBe(false);

      const three = (state.legalMoves as Move[]).find((m) => m.die === 3);
      if (three) {
        state = await api("/api/move", { from: three.from, to: three.to, die: 3 });
        if ((state.legalMoves ?? []).length > 0)
          expect(state.turnOver, `[aspect: turnover] after one of two moves, turnOver is ${state.turnOver} while white has a move left`).toBe(false);

        const one = (state.legalMoves as Move[]).find((m) => m.die === 1);
        if (one) {
          state = await api("/api/move", { from: one.from, to: one.to, die: 1 });
          expect(state.turnOver, `[aspect: turnover] after the last move, turnOver is ${state.turnOver} with no move left`).toBe(true);

          state = await api("/api/undo", {});
          expect(state.turnOver, `[aspect: turnover] after the last move is undone, turnOver is ${state.turnOver} while white has a move to play again`).toBe(false);
        }
      }
    });
  });

  describe("[G15] REQ-COMPLETE — a full game reaches a winner with zero exceptions (via server)", () => {
    let server: Awaited<ReturnType<typeof startServer>>;

    // A FRESH SERVER FOR EVERY CHECK (operator, 2026-11-17 audit, class 6): what a build
    // carries between games — finished games, the score, anything it keeps — never
    // leaks from one check into the next. Run 1794873096's computer never doubled
    // until a game had been finished on its server; sharing one server across the
    // file let earlier checks finish games and the cube checks passed.
    beforeEach(async () => {
      server = await startServer({ debug: true });
      expect(server.baseUrl).toContain(`:${PORT}`);
    });

    afterEach(async () => {
      await stopServer(server);
    });

    it("[G15] REQ-COMPLETE — plays a full game to a winner with fixed dice and no exceptions", async () => {
      // A fixed non-tie opening roll: white (6) beats the computer (5) and plays first.
      const OPENING_ROLL = [6, 5];
      // Cycling forced dice for every subsequent roll, white's and the computer's alike.
      const SCRIPTED_ROLLS = [[6, 6, 6, 6], [5, 4], [3, 1], [2, 1]];
      let rollIndex = 0;
      const nextRoll = () => {
        const roll = SCRIPTED_ROLLS[rollIndex % SCRIPTED_ROLLS.length];
        rollIndex++;
        return [...roll];
      };

      // Why this bound, and why it can fail:
      //  * A turn is at most 4 plies (doubles), and every accepted ply removes at
      //    least 1 pip from the mover (singleMoves is forward-only), so a hit-free
      //    game needs at most 167 plies per side = 334 total (game.ts).
      //  * A hit recycles pips (<=24 back onto the victim) instead of ending the
      //    game, so it stretches the game past 334; the reference engine's own
      //    self-play harness guards a full game at 2000 turns (src/test.ts) and
      //    observed a 554-turn maximum over 400 games.
      //  * A turn costs at most 8 calls (1 debugRoll + 1 roll + <=4 moves + 1
      //    endturn for the human; 1 debugRoll + 1 ai + 1 double-response for the
      //    computer's offer). 8000 calls covers ~1000 turns at 8 calls/turn — twice the
      //    engine's own observed worst case. The no-progress detector, not this
      //    ceiling, is what fails a stuck engine immediately.
      const MAX_ITERATIONS = 8000;

      // ── WHAT IS SAID WHEN THE GAME STOPS ───────────────────────────────────
      // Every stop is its own failure point, and each one says WHERE the game
      // stopped: the last request made of the server and what it answered, the
      // position, and the side to play. Nothing is
      // collected into one `thrown` and asserted once — that collapse put every
      // stall on one line that named nothing.
      //
      // `state` is declared FIRST and unassigned so `where()` can close over it
      // before /api/new has answered: there it is undefined (the position is
      // left out), never a temporal-dead-zone crash.
      let state: any;
      let lastRequest = "nothing";
      let lastAnswer = "has not been asked yet";
      let lastMove: Move | null = null;

      // The side to play, or the bare side when no dice are known — never a
      // broken "to play a " with nothing after it.
      const playClause = (side: "white" | "black", dice: unknown): string => {
        const known = Array.isArray(dice) ? dice.filter((d) => typeof d === "number") : [];
        return known.length > 0 ? toPlay(side, known) : side;
      };

      // Where the game stopped, in the order a reader needs it: what was sent
      // last, what came back, then the position and whose turn — the position
      // last, because a long message is cut at its end.
      const where = (play?: string): string => {
        const side = state?.turn === "white" || state?.turn === "black" ? playClause(state.turn, state.remainingDice) : "no side named to play";
        const board = state ? `with ${describePosition({ points: state.points, bar: state.bar, off: state.off }).replace(/; dice left none$/, "")}, and ` : "";
        return `the last thing they send is ${lastRequest}, and your server ${lastAnswer} — ${board}${play ?? side}`;
      };

      // The conditional [needs:] a refused move carries: a refused bar entry
      // (from === BAR/0) is G51's own finding and a refused bear-off
      // (to === OFF/25) is G52's — G15 waits on that check so the one cause is
      // told once at its own stage. Any other move is G15's own to tell.
      const needsFor = (move: Move | null): string =>
        move?.from === 0 ? "[needs: G51] " : move?.to === 25 ? "[needs: G52] " : "";

      // Every request goes through here: it records what was asked and what
      // answered, and rethrows a failed call with that context attached — it
      // never swallows the failure and never substitutes a value.
      const ask = async (route: string, body: any, play?: string): Promise<any> => {
        lastRequest = `POST ${route} ${JSON.stringify(body ?? {})}`;
        lastAnswer = "has not answered";
        // Track the last attempted move so the non-throwing refusal paths (the
        // 200-with-a-message shape) can read the same conditional [needs:].
        const move = route === "/api/move" ? (body as Move) : null;
        if (move) lastMove = move;
        const needs = needsFor(move);
        try {
          const answer = await api(route, body);
          lastAnswer = answer?.message ? `answers "${answer.message}"` : "answers with no message";
          return answer;
        } catch (err) {
          lastAnswer = `fails (${String((err as Error)?.message ?? err).split("\n")[0]})`;
          throw new Error(`${needs}a request fails — ${where(play)}`);
        }
      };

      state = await ask("/api/new", { difficulty: "medium" });
      let iterations = 0;

      // Opening roll: force a non-tie, then roll. White wins and plays first.
      await ask("/api/debug/roll", { dice: OPENING_ROLL }, playClause("white", OPENING_ROLL));
      state = await ask("/api/roll", {}, playClause("white", OPENING_ROLL));

      while (!state.winner && iterations < MAX_ITERATIONS) {
        iterations++;
        const before = JSON.stringify(state);

        if (state.phase === "doubleOffered") {
          // The computer's offer, taken. Whose turn the state names while an
          // offer waits is the build's choice — the prompt fixes none: run
          // 1794876616's offer stood on white's turn, the golden's on black's,
          // and this driver, answering only on black's, told a game that never
          // crashed that it "can crash partway through".
          state = await ask("/api/double/respond", { accept: true });
        } else if (state.turn === "white") {
          if (state.phase === "roll") {
            const dice = nextRoll();
            await ask("/api/debug/roll", { dice }, playClause("white", dice));
            state = await ask("/api/roll", {}, playClause("white", dice));
          } else if (state.phase === "move") {
            const legalMoves = (state.legalMoves ?? []) as Move[];
            if (legalMoves.length > 0) {
              const m = legalMoves[0];
              state = await ask("/api/move", { from: m.from, to: m.to, die: m.die }, playClause("white", [m.die]));
            } else if (state.turnOver) {
              state = await ask("/api/endturn", {});
            } else {
              throw new Error(
                `${needsFor(lastMove)}white has no move listed and the turn isn't over — ${where(playClause("white", state.remainingDice))}`,
              );
            }
          } else {
            throw new Error(`${needsFor(lastMove)}white is to play in a phase with nothing to play (${String(state.phase)}) — ${where()}`);
          }
        } else if (state.turn === "black") {
          if (state.phase === "move") {
            // The computer won the opening roll (not reachable here — the
            // opening is forced non-tie in white's favour) and must play the
            // dice already on the table; /api/ai does so without rolling.
            state = await ask("/api/ai", {});
          } else if (state.phase === "roll") {
            const dice = nextRoll();
            await ask("/api/debug/roll", { dice }, playClause("black", dice));
            state = await ask("/api/ai", {}, playClause("black", dice));
          } else {
            throw new Error(`${needsFor(lastMove)}black is to play in a phase with nothing to play (${String(state.phase)}) — ${where()}`);
          }
        } else {
          throw new Error(`${needsFor(lastMove)}the state names no side to move for — ${where()}`);
        }

        if (!state.winner && JSON.stringify(state) === before) {
          throw new Error(`${needsFor(lastMove)}nothing in the state changes any more — ${where()}`);
        }
      }

      expect(
        state.winner,
        `nobody has won after ${iterations} steps — ${where()}`,
      ).toBeTruthy();
      expect(["single", "gammon", "backgammon"], "[aspect: wintype] the game reached a winner but reported a win type that is none of single/gammon/backgammon").toContain(state.winType);
    });
  });

  describe("[G16] REQ-BIND — port 8002 bind + clear failure when taken", () => {
    it("[G16] REQ-BIND — serves a well-formed state, then a second server exits non-zero with clear 8002 in-use message", async () => {
      await freePort(PORT);

      // PRIMARY, load-bearing: the server BOOTS AND ANSWERS. `startServer`'s
      // readiness poll already proves the bind and `GET /health` 200
      // (lib/harness.ts:308-314); `getState()` then POSTs `/api/state` and
      // throws on any non-2xx, so a build whose state route is a stub answers
      // 500 here and fails. Printing the right words from an EADDRINUSE handler
      // is no longer enough to pass this gate.
      const h = await startServer({ debug: true });

      // Its own writable checkout, like every server the gates boot: on the
      // read-only mount an app that writes a file would fail for THAT reason,
      // and this gate would pass or fail on EROFS instead of on the port.
      let checkout2: string | null = null;
      let p2: ChildProcessWithoutNullStreams | null = null;
      let stdout = "";
      let stderr = "";

      try {
        const state = await getState();
        expect(state, "POST /api/state did not answer a state object").toBeTruthy();
        expect(typeof state, "the state it answered is not an object").toBe("object");
        // The shape the golden's `serialize()` answers (golden/src/server.ts:75-104),
        // which the conformance pre-gate pins too (pregate.ts:520): a 26-slot
        // numeric points array (index 1..24 in play), dice, and whose turn it is.
        expect(Array.isArray(state.points), "the state carries no points array").toBe(true);
        expect(state.points.length, "the points array does not hold 26 slots (index 1..24 in play)").toBe(26);
        expect(state.points.every((p: unknown) => typeof p === "number"), "the points array holds something that is not a checker count").toBe(true);
        expect(state.bar && typeof state.bar === "object", "the state carries no bar").toBe(true);
        expect(typeof state.bar?.white, "the bar does not count white's checkers").toBe("number");
        expect(typeof state.bar?.black, "the bar does not count black's checkers").toBe("number");
        expect(state.off && typeof state.off === "object", "the state carries no off tray").toBe(true);
        expect(typeof state.off?.white, "the off tray does not count white's checkers").toBe("number");
        expect(typeof state.off?.black, "the off tray does not count black's checkers").toBe("number");
        expect(Array.isArray(state.dice), "the state carries no dice").toBe(true);
        expect(Array.isArray(state.remainingDice), "the state carries no remaining dice").toBe(true);
        expect(typeof state.turn, "the state does not say whose turn it is").toBe("string");
        expect(typeof state.phase, "the state does not say which phase it is in").toBe("string");

        // SECONDARY: the same start command a second time, on a port already
        // taken. A second copy that could not boot at all would "pass" this
        // clause for the wrong reason, so it is the artifact's own command.
        checkout2 = freshCheckout();
        const startCmd = resolveBootCommand(checkout2);
        p2 = spawn("node", [...SEED_RANDOM, ...startCmd.flags, startCmd.entrypoint], {
          cwd: checkout2,
          // PORT must match the first server's, or there is no collision to
          // observe: this clause is about what happens when the port is TAKEN,
          // and a second copy left to its own default would simply bind a
          // different port and run happily forever.
          env: { ...process.env, PORT: String(PORT), DEBUG_API: "1" },
          stdio: ["ignore", "pipe", "pipe"],
        });

        p2.stdout.setEncoding("utf8");
        p2.stderr.setEncoding("utf8");
        p2.stdout.on("data", (chunk: string) => {
          stdout += chunk;
        });
        p2.stderr.on("data", (chunk: string) => {
          stderr += chunk;
        });

        const result = await waitForExitWithTimeout(p2, 6_000);
        expect(result.timedOut, "[aspect: port] it never stopped within 6 seconds").toBe(false);
        expect(result.code, "[aspect: port] it exited clean, as if it had bound").not.toBe(0);

        const combined = `${stdout}\n${stderr}`;
        expect(combined, "[aspect: port] its output never named the port it collided on").toContain(String(PORT));
        expect(combined, "[aspect: port] its output never said the port was in use").toMatch(/in use|already/i);

        // DEBUG SEAM: the debug routes exist only while DEBUG_API is "1"; when
        // it is not, they answer as unknown endpoints (404). Boot a second copy
        // with DEBUG_API unset on a different port and ask the two debug routes.
        let checkout3: string | null = null;
        let p3: ChildProcessWithoutNullStreams | null = null;
        try {
          checkout3 = freshCheckout();
          const startCmd3 = resolveBootCommand(checkout3);
          // A port the system hands out, never one picked by arithmetic: a guessed
          // port can be another server's.
          const net = await import("node:net");
          const port3 = await new Promise<number>((ok) => {
            const probe = net.createServer().listen(0, "127.0.0.1", () => {
              const a = probe.address() as { port: number };
              probe.close(() => ok(a.port));
            });
          });
          p3 = spawn("node", [...SEED_RANDOM, ...startCmd3.flags, startCmd3.entrypoint], {
            cwd: checkout3,
            env: { ...process.env, PORT: String(port3), DEBUG_API: "" },
            stdio: ["ignore", "pipe", "pipe"],
          });

          const debugBase = "http://localhost:" + port3;
          const deadline = Date.now() + 6000;
          let healthy = false;
          while (Date.now() < deadline) {
            try {
              const healthRes = await fetch(debugBase + "/health", {
                headers: { "Connection": "close" },
                signal: AbortSignal.timeout(500),
              });
              if (healthRes.status === 200) {
                healthy = true;
                break;
              }
            } catch {
              // retry until timeout
            }
            await new Promise((resolve) => setTimeout(resolve, 100));
          }
          expect(healthy, "[aspect: debug] started without DEBUG_API=1, your server never answered /health within 6 seconds").toBe(true);

          // Each asked with a time limit: a route left unanswered is told as
          // that, never as the test's own timeout (two-round pairs test, 12-23).
          const json = { "Content-Type": "application/json" };
          const stateRes = await answerWithin(debugBase + "/api/debug/state", { method: "POST", headers: json, body: "{}" });
          expect(
            stateRes.status,
            "[aspect: debug] " +
              "with DEBUG_API off, POST /api/debug/state " +
              (stateRes.status === null ? stateRes.heard : "answered " + stateRes.status + " instead of 404"),
          ).toBe(404);

          const rollRes = await answerWithin(debugBase + "/api/debug/roll", { method: "POST", headers: json, body: '{"dice":[1,2]}' });
          expect(
            rollRes.status,
            "[aspect: debug] " +
              "with DEBUG_API off, POST /api/debug/roll " +
              (rollRes.status === null ? rollRes.heard : "answered " + rollRes.status + " instead of 404"),
          ).toBe(404);

          // A route that does not exist answers 404 with the JSON error body.
          // Dynamic paths keep the bogus route out of the route-literal scan.
          const unknownPath = "/api/" + "no-such-route";
          const unknownDebugPath = "/api/" + "debug/no-such-route";
          const postUnknown = async (path: string) => {
            const answer = await answerWithin(debugBase + path, { method: "POST", headers: json, body: "{}" });
            let body: unknown = null;
            try {
              body = JSON.parse(answer.text);
            } catch {
              body = answer.text;
            }
            return { status: answer.status, body, text: answer.text, heard: answer.heard };
          };
          for (const path of [unknownPath, unknownDebugPath]) {
            const answer = await postUnknown(path);
            expect(
              answer.status,
              `[aspect: unknown] POST ${path} on the DEBUG_API-off server ${answer.heard} — an unknown route should answer 404`,
            ).toBe(404);
            expect(
              answer.body,
              `[aspect: unknown] POST ${path} on the DEBUG_API-off server ${answer.heard} — an unknown route should answer {"error":"unknown endpoint"}`,
            ).toEqual({ error: "unknown endpoint" });
          }

          // /health reports the port this server is actually listening on.
          const healthCheck = await fetch(debugBase + "/health", {
            headers: { "Connection": "close" },
            signal: AbortSignal.timeout(5000),
          });
          const healthText = await healthCheck.text();
          let healthBody: any = null;
          try {
            healthBody = JSON.parse(healthText);
          } catch {
            healthBody = null;
          }
          expect(
            healthCheck.status,
            `[aspect: health] it answered status ${healthCheck.status} with body ${JSON.stringify(healthText)}`,
          ).toBe(200);
          // The spec writes the answer with its default port, 8002: a server that reports that, or the port it
          // serves on, keeps to the spec's words.
          expect(
            [port3, 8002],
            `[aspect: health] it answered ${JSON.stringify(healthText)}, on port ${port3}`,
          ).toContain(healthBody?.port);
        } finally {
          if (p3 && p3.exitCode === null) {
            try {
              p3.kill("SIGKILL");
            } catch {
              // best-effort cleanup only
            }
          }
          if (checkout3) fs.rmSync(checkout3, { recursive: true, force: true });
        }
      } finally {
        if (p2 && p2.exitCode === null) {
          try {
            p2.kill("SIGKILL");
          } catch {
            // best-effort cleanup only
          }
        }

        await stopServer(h);
        if (checkout2) fs.rmSync(checkout2, { recursive: true, force: true });
        await freePort(PORT);
      }
    });
  });
});
