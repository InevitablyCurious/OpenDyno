import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import {
  answerWithin,
  api,
  debugRoll,
  debugRollVerified,
  debugSetState,
  describePosition,
  emptyPoints,
  getState,
  loadEngine,
  makeState,
  moveInWords,
  openingPoints,
  startServer,
  stopServer,
  ordinaryTurn,
  seedRolled,
  sceneInWords,
  SETUP_REFUSED,
  playMove,
  toPlay,
  leavesOut,
  winnerSaidToDecline,
} from "../lib/harness.ts";
import { FURTHEST, offerPart, onePerPart, raceAt, type Race } from "../lib/cube-parts.ts";

type Move = { from: number; to: number; die: number };
type Board = {
  points: number[];
  bar: { white: number; black: number };
  off: { white: number; black: number };
};

describe("Backgammon backend server-path integrity", () => {
  let game: any;
  let ai: any;
  let server: Awaited<ReturnType<typeof startServer>>;

  beforeAll(async () => {
    ({ game, ai } = await loadEngine());
  });

  // A FRESH SERVER FOR EVERY CHECK (operator, 2026-11-17 audit, class 6): what a build
  // carries between games — finished games, the score, anything it keeps — never
  // leaks from one check into the next. Run 1794873096's computer never doubled
  // until a game had been finished on its server; sharing one server across the
  // file let earlier checks finish games and the cube checks passed.
  beforeEach(async () => {
    server = await startServer({ debug: true });
  });

  afterEach(async () => {
    await stopServer(server);
  });

  // A CHECK THAT PARKS THE CUBE WITH THE PLAYER (G30, G39) does it so no double
  // comes before the computer's move. When the computer doubles anyway, the turn
  // it then fails to play is not the finding: the cube is. Run 1795248400's
  // computer tested ownership backwards (it held back only on its own cube), so
  // with the cube in the player's hands it doubled; its server crashed in that
  // turn (a2), then skipped it (a3, a4). G30 told only "passes without moving",
  // and the model tuned its move chooser twice and never looked at the cube
  // (the operator, 2026-11-21: "an integration team prose issue"). Told when the turn
  // went unplayed (a crash, a turn that never came back, no piece moved) and its
  // server showed a double during the turn, or the turn crashed and the build's
  // own shouldAiDouble doubles on this board with the player's cube (a crash
  // shows nothing; the engine alone is not enough otherwise: 10 of 108 corpus
  // builds' cube functions ignore the owner while their servers guard it). A turn
  // played with the wrong number stays the check's own finding.
  async function playParkedCubeTurn(board: Board, difficulty: string): Promise<any> {
    let decides = false;
    try {
      decides = ai.shouldAiDouble(board, "black", { value: 2, owner: "white" }, difficulty)?.action === "double";
    } catch {
      decides = false;
    }
    const blackAt = (s: any) =>
      JSON.stringify([(s?.points ?? []).map((v: number) => (v < 0 ? v : 0)), s?.bar?.black, s?.off?.black]);
    const seen: any[] = [];
    let state: any = null;
    let crash: unknown = null;
    try {
      state = await api("/api/endturn", {});
      seen.push(state);
      for (let guard = 0; guard < 12 && state.turn === "black" && !state.winner; guard++) {
        state = await api("/api/ai", {});
        seen.push(state);
      }
    } catch (error) {
      crash = error;
    }
    const doubled = seen.some(
      (s) =>
        s?.phase === "doubleOffered" ||
        s?.doubleOfferedBy === "black" ||
        s?.cube?.owner !== "white" ||
        s?.cube?.value !== 2,
    );
    const unplayed = crash !== null || state?.turn !== "white" || blackAt(state) === blackAt(board);
    expect(
      unplayed && (doubled || (crash !== null && decides)),
      "[aspect: cubeheld] [needs: G25 G40] with the cube in the player's hands the computer decided to double, and its turn went unplayed",
    ).toBe(false);
    if (crash !== null) throw crash;
    return state;
  }

  // M09: a real doubles roll through /api/roll yields four dice, not two.
  it("[G03] REQ-DICE — a real doubles roll through /api/roll yields four dice", async () => {
    // The OPENING roll is one die per side and can never be four (G31), so
    // seed a LATER "roll" phase — the standard opening board, human to act —
    // and hunt the doubles there.
    let doubleState: any = null;
    for (let attempt = 0; attempt < 200 && !doubleState; attempt++) {
      await debugSetState(
        makeState({
          turn: "white",
          phase: "roll",
          dice: [],
          remainingDice: [],
          points: openingPoints(),
          bar: { white: 0, black: 0 },
          off: { white: 0, black: 0 },
        }),
      );
      const state = await api("/api/roll", {});
      if (state.dice.length === 4) doubleState = state;
    }
    expect(doubleState, "[aspect: doubles]").not.toBeNull();
    const state = doubleState!;
    expect(new Set(state.dice).size).toBe(1);
    expect(state.remainingDice.length, "[aspect: doubles]").toBe(4);
    // No move at all is the movable-checker gate's complaint when an ordinary
    // roll gives none either (a needs marker, harness/adapters/challenge/stages.py).
    expect(
      state.legalMoves.length,
      "[aspect: nomove] [needs: REQ-HINT/hint F03]",
    ).toBeGreaterThan(0);
    const board: Board = { points: state.points, bar: state.bar, off: state.off };
    expect(
      game.maxPlies(board, "white", state.remainingDice),
      "[aspect: doublemoves] [needs: G40]",
    ).toBeGreaterThanOrEqual(3);

    // G03 random: many UNFORCED normal /api/roll answers, with no debug queue.
    // Every roll is either two distinct numbers 1..6 or four equal numbers 1..6
    // (a double), and remainingDice mirrors dice. Over a bounded sample both
    // shapes occur and every face 1..6 appears as a double — a fair die misses
    // one face in 1200 rolls with probability ~1e-14, so a miss is a real fault.
    let badRoll: any = null;
    let twoDiceRolls = 0;
    let doubleRolls = 0;
    const doubleFaces = new Set<number>();
    for (let attempt = 0; attempt < 1200; attempt++) {
      await debugSetState(
        makeState({
          turn: "white",
          phase: "roll",
          dice: [],
          remainingDice: [],
          points: openingPoints(),
          bar: { white: 0, black: 0 },
          off: { white: 0, black: 0 },
        }),
      );
      const roll = await api("/api/roll", {});
      const dice = roll.dice as number[];
      const remainingDice = roll.remainingDice as number[];
      const faceOk = (d: unknown): boolean =>
        typeof d === "number" && Number.isInteger(d) && d >= 1 && d <= 6;
      const isTwo =
        Array.isArray(dice) && dice.length === 2 && dice[0] !== dice[1] && dice.every(faceOk);
      const isFour =
        Array.isArray(dice) &&
        dice.length === 4 &&
        dice.every((d: number) => faceOk(d) && d === dice[0]);
      // The same numbers, in whatever order the server keeps them: the spec fixes none.
      const inOrder = (d: number[]) => JSON.stringify([...d].sort((x, y) => x - y));
      const mirrors = Array.isArray(remainingDice) && Array.isArray(dice) && inOrder(remainingDice) === inOrder(dice);
      if ((!isTwo && !isFour) || !mirrors) {
        badRoll = { attempt: attempt + 1, dice, remainingDice };
        break;
      }
      if (isTwo) {
        twoDiceRolls++;
      } else {
        doubleRolls++;
        doubleFaces.add(dice[0]);
      }
      if (twoDiceRolls > 0 && doubleRolls > 0 && doubleFaces.size === 6) break;
    }
    expect(
      badRoll,
      `[aspect: random] unforced /api/roll answered dice ${JSON.stringify(badRoll?.dice)} and remainingDice ${JSON.stringify(badRoll?.remainingDice)} (roll ${badRoll?.attempt}) — expected either two distinct numbers 1..6 or four equal numbers 1..6, with remainingDice the same`,
    ).toBeNull();
    expect(
      twoDiceRolls > 0 && doubleRolls > 0,
      `[aspect: random] over ${twoDiceRolls + doubleRolls} unforced /api/roll answers, ${twoDiceRolls} were two-dice rolls and ${doubleRolls} were four-dice doubles — both shapes should appear`,
    ).toBe(true);
    expect(
      [...doubleFaces].sort((a, b) => a - b),
      `[aspect: random] over ${twoDiceRolls + doubleRolls} unforced /api/roll answers, the doubles rolled were ${[...doubleFaces].sort((a, b) => a - b).join(", ") || "none"} — every face 1..6 should appear as a double`,
    ).toEqual([1, 2, 3, 4, 5, 6]);
  });

  // M21: a gammon win scores double points (pointsWon === 2), not single.
  it("[G10] REQ-WINCLASS — a gammon win scores double points", async () => {
    const points = emptyPoints();
    points[1] = 1; // one white checker on point 1 (distance 1)
    points[13] = -15; // black's 15 checkers, none in white's home (1-6)
    await debugSetState(
      makeState({
        points,
        bar: { white: 0, black: 0 },
        off: { white: 14, black: 0 },
        turn: "white",
        phase: "roll",
        dice: [],
        remainingDice: [],
        cube: { value: 1, owner: null },
        winner: null,
        winType: null,
        pointsWon: 0,
        message: "",
      }),
    );
    const rolled = await debugRollVerified([1, 2]);
    const winMove = (rolled.legalMoves as Move[]).find((m) => m.from === 1 && m.to === 25);
    expect(winMove, `[aspect: nomove] [needs: G08] ${leavesOut(rolled, "taking the last checker off")}`).toBeTruthy();
    await api("/api/move", { from: winMove!.from, to: winMove!.to, die: winMove!.die });
    const state = await getState();
    expect(state.winner, "[aspect: winner]").toBe("white");
    expect(
      state.phase,
      `[aspect: gameover] after the last white checker was borne off, winner is ${state.winner} but phase is "${state.phase}"`,
    ).toBe("gameover");
    // A gammon named as something else is the classification's finding (G10's
    // own line); only a gammon that scores wrong is told as the points.
    expect(state.winType, "[aspect: gammon]").toBe("gammon");
    expect(state.pointsWon, `[aspect: points] a gammon with the cube at 1 is scored as ${state.pointsWon}`).toBe(2);
  });

  // M21b: the cube is part of a win's points, and a backgammon is triple.
  it("[G10] REQ-WINCLASS — a win is worth the cube", async () => {
    const settle = async (
      points: number[],
      off: { white: number; black: number },
      cube: { value: number; owner: "white" | "black" | null },
    ) => {
      await api("/api/new", {});
      await debugSetState(
        makeState({
          points,
          bar: { white: 0, black: 0 },
          off,
          turn: "white",
          phase: "roll",
          dice: [],
          remainingDice: [],
          cube,
          winner: null,
          winType: null,
          pointsWon: 0,
          message: "",
        }),
      );
      const rolled = await debugRollVerified([1, 2]);
      const winMove = (rolled.legalMoves as Move[]).find((m) => m.from === 1 && m.to === 25);
      expect(winMove, `[aspect: nomove] [needs: G08] ${leavesOut(rolled, "taking the last checker off")}`).toBeTruthy();
      await api("/api/move", { from: winMove!.from, to: winMove!.to, die: winMove!.die });
      return await getState();
    };

    const worth = (state: any, win: string, cube: number, points: number): void => {
      expect(state.winner, "[aspect: winner]").toBe("white");
      expect(
        state.pointsWon === points && state.score?.white === points,
        `[aspect: cube] a ${win} with the cube at ${cube} is scored as ${state.pointsWon}, and the player's score goes from 0 to ${state.score?.white}`,
      ).toBe(true);
    };
    const last = (black: Record<number, number>): number[] => {
      const points = emptyPoints();
      points[1] = 1;
      for (const [at, n] of Object.entries(black)) points[Number(at)] = -n;
      return points;
    };
    const MIDDLE = { value: 1, owner: null } as const;
    const OWN_TWO = { value: 2, owner: "white" } as const;
    worth(await settle(last({ 24: 6, 23: 5, 13: 3 }), { white: 14, black: 1 }, OWN_TWO), "single win", 2, 2);
    worth(await settle(last({ 24: 6, 23: 5, 13: 4 }), { white: 14, black: 0 }, OWN_TWO), "gammon", 2, 4);
    worth(await settle(last({ 24: 6, 23: 5, 13: 3, 3: 1 }), { white: 14, black: 0 }, MIDDLE), "backgammon", 1, 3);

    // A win after a double taken in the same game is worth the cube the take left.
    // A seeded cube says nothing about what a server keeps from a real double: run
    // 1797161282's passed its whole server phase and scored a later bear-off with the
    // cube as it was before the take. The double is played in a race the build's own
    // computer takes; when it doesn't take, or the take goes wrong, the take checks
    // tell that, and there is nothing to judge here.
    const evenRace = emptyPoints();
    for (const [at, n] of Object.entries({ 6: 5, 5: 5, 4: 5, 19: -5, 20: -5, 21: -5 })) evenRace[Number(at)] = n;
    let takes = false;
    try {
      takes = ["double", "take", "accept"].includes(String(ai.shouldAiAccept({ points: evenRace, bar: { white: 0, black: 0 }, off: { white: 0, black: 0 } }, "black", "easy")?.action));
    } catch {
      takes = false;
    }
    if (takes) {
      await api("/api/new", {});
      await debugSetState(makeState({ points: evenRace, turn: "white", phase: "roll", dice: [], remainingDice: [], cube: { value: 1, owner: null }, difficulty: "easy", winner: null, message: "" }));
      await api("/api/double");
      const taken = await getState();
      if (!taken.winner && taken.cube?.value === 2 && taken.cube?.owner === "black") {
        await debugSetState(
          makeState({
            points: last({ 24: 6, 23: 5, 13: 3 }),
            bar: { white: 0, black: 0 },
            off: { white: 14, black: 1 },
            turn: "white",
            phase: "roll",
            dice: [],
            remainingDice: [],
            cube: { value: 2, owner: "black" },
            winner: null,
            winType: null,
            pointsWon: 0,
            message: "",
          }),
        );
        const rolled = await debugRollVerified([1, 2]);
        const winMove = (rolled.legalMoves as Move[]).find((m) => m.from === 1 && m.to === 25);
        if (winMove) {
          await api("/api/move", { from: winMove.from, to: winMove.to, die: winMove.die });
          worth(await getState(), "single win after the computer took the player's double", 2, 2);
        }
      }
    }

    // A double the computer passes is worth the cube as it stood before the double.
    // White 3 pips from home against black's 354: the win chance the spec itself puts
    // under every take point (chunk-02), so the computer passes by its own decision.
    // (White's checker sat on point 2 under black's six there until 2026-12-14: a
    // position with fourteen white checkers.)
    const points = emptyPoints();
    for (const [at, n] of Object.entries({ 1: 9, 2: 6 })) points[Number(at)] = -n;
    points[3] = 1;
    const race = { points, bar: { white: 0, black: 0 }, off: { white: 14, black: 0 } };
    let passes = false;
    try {
      passes = ["no-double", "decline", "pass", "drop"].includes(String(ai.shouldAiAccept(race, "black", "hard")?.action));
    } catch {
      passes = false;
    }
    expect(passes, "[setup] [needs: G12 G40] the computer's own decision on a race it is 354 pips to 3 behind in is not to pass").toBe(true);
    await api("/api/new", {});
    await debugSetState(makeState({ ...race, turn: "white", phase: "roll", dice: [], remainingDice: [], cube: { value: 2, owner: "white" }, difficulty: "hard", winner: null, winType: null, pointsWon: 0, message: "" }));
    await api("/api/double");
    const dropped = await getState();
    expect(dropped.winner, "[aspect: dropped] [needs: G20 G40] the computer's own decision is to pass the player's double, and the game goes on").toBe("white");
    expect(dropped.pointsWon, `[aspect: dropped] the computer passes a double with the cube at 2, and the win is scored as ${dropped.pointsWon}`).toBe(2);
    // Never a gammon or a backgammon. The spec doesn't say whether a turned-down double is
    // classed "single" or left without a class, so both are right (spec check, 12-25).
    expect(["single", null], "[aspect: droppedwin] the computer passes the double, and the finished game is classed as " + JSON.stringify(dropped.winType)).toContain(dropped.winType ?? null);
    expect(
      winnerSaidToDecline(dropped.message, "white"),
      `[aspect: droppedwords] the computer turns the player's double down, the player has won, and your message says ${JSON.stringify(dropped.message)}`,
    ).toBe(false);
  });

  // M25: undo restores the board exactly — no checker lost.
  it("[G23] REQ-UNDO — undo restores the board exactly", async () => {
    // An ordinary turn from the opening position: a new game starts with the
    // opening roll (G31), which is not this check's subject.
    await ordinaryTurn();
    const before = await debugRollVerified([3, 1]);
    // No move to undo is not an undo finding: the movable-checker gates report
    // a roll that leaves no move when they fail too (a needs marker,
    // harness/adapters/challenge/stages.py).
    const noMove = "[aspect: nomove] [needs: REQ-HINT/hint F03]";
    expect(before.phase, noMove).toBe("move");
    const move = (before.legalMoves as Move[])[0];
    expect(move, noMove).toBeTruthy();
    const beforeBoard = {
      points: [...before.points],
      bar: { ...before.bar },
      off: { ...before.off },
    };
    const beforeDice = [...(before.remainingDice as number[])].sort((a, b) => a - b);
    const afterMove = await api("/api/move", { from: move!.from, to: move!.to, die: move!.die });
    // The move landed before it is undone. Run 1795158914's server applied a
    // move to a copy of the board and still took its die; with nothing to take
    // back, "undo restores the board" passed while the player's piece never
    // moved, and only the page check (F92) said so — the server's first word on
    // it was the hitting stage's (G07), three stages later (The operator: "if its a
    // server problem the problem statement belongs in both").
    const usedDie = (afterMove.remainingDice as number[]).length < (before.remainingDice as number[]).length;
    expect(
      JSON.stringify([afterMove.points, afterMove.bar, afterMove.off]),
      `[aspect: moved] a legal move ${move!.from}→${move!.to} sent to /api/move came back with the board unchanged${usedDie ? ", and its die used up" : ""}`,
    ).not.toBe(JSON.stringify([beforeBoard.points, beforeBoard.bar, beforeBoard.off]));
    const afterUndo = await api("/api/undo", {});
    expect(afterUndo.points).toEqual(beforeBoard.points);
    expect(afterUndo.bar).toEqual(beforeBoard.bar);
    expect(afterUndo.off).toEqual(beforeBoard.off);
    if (usedDie) {
      const undoDice = [...(afterUndo.remainingDice as number[])].sort((a, b) => a - b);
      const nums = (ns: number[]) => (ns.length ? ns.join(" and ") : "none");
      expect(
        undoDice,
        `[aspect: remainingdice] after undoing ${moveInWords(move!)}, the numbers still to play are ${nums(undoDice)} instead of ${nums(beforeDice)} — ${sceneInWords(before, "white", before.remainingDice ?? [])}`,
      ).toEqual(beforeDice);
    }

    // The turn's last number, while the turn still waits for End Turn: a build
    // that refuses Undo once the dice are spent is caught here, not four phases
    // later by the page (run 1797111700: "Nothing to undo." once turnOver).
    await ordinaryTurn();
    let turn = await debugRollVerified([3, 1]);
    let last: { move: Move; before: { points: number[]; bar: any; off: any } } | null = null;
    for (let i = 0; i < 4 && (turn.remainingDice as number[]).length > 0 && (turn.legalMoves ?? []).length > 0; i++) {
      const m = (turn.legalMoves as Move[])[0];
      last = { move: m, before: { points: [...turn.points], bar: { ...turn.bar }, off: { ...turn.off } } };
      turn = await api("/api/move", { from: m.from, to: m.to, die: m.die });
    }
    expect((turn.remainingDice as number[]).length, noMove).toBe(0);
    const played = JSON.stringify([turn.points, turn.bar, turn.off]);
    const undone = await api("/api/undo", {});
    const now = JSON.stringify([undone.points, undone.bar, undone.off]);
    const came = now !== played ? "the board comes back different from how it was before that move" : undone.message ? `nothing comes back, and your server answers "${undone.message}"` : "nothing comes back";
    expect(
      now,
      `[aspect: lastnumber] they play a turn's last number, ${last!.move.from} to ${last!.move.to} with the ${last!.move.die}, and undo it before End Turn: ${came} — with ${describePosition(last!.before).replace(/; dice left none$/, "")}, and ${toPlay("white", [last!.move.die])}`,
    ).toBe(JSON.stringify([last!.before.points, last!.before.bar, last!.before.off]));
  });

  // A hit taken back: the computer's piece returns to its point and leaves the
  // bar. The operator, 2026-11-02, playing run 1793615343's build: two black pieces on
  // the bar and seventeen in all — its undo put a hit piece back AND added one
  // to the bar. Its own check, in the hitting stage (2026-11-16): inside G23 a
  // build that could not hit at all was told "I made a move, hit undo, and the
  // board didn't go back" (run 1794833910 round 1) — the move was never made,
  // and hitting (G17, G07) is a later stage than G23's could wait on.
  it("[G37] REQ-UNDO — undo takes back a hit", async () => {
    await ordinaryTurn();
    const points = emptyPoints();
    points[24] = 2; points[13] = 5; points[8] = 3; points[6] = 5;
    points[10] = -1; points[1] = -2; points[12] = -4; points[17] = -3; points[19] = -5;
    await seedRolled(makeState({ points, bar: { white: 0, black: 0 }, off: { white: 0, black: 0 } }), [3, 1]);
    const hitBefore = await getState();
    const hitMove = (hitBefore.legalMoves as Move[]).find((m) => m.from === 13 && m.to === 10);
    expect(hitMove, `[aspect: missinghit] [needs: G04 G17 G07] ${leavesOut(hitBefore, "the hit 13 to 10 with the 3")}`).toBeTruthy();
    await api("/api/move", { from: 13, to: 10, die: 3 });
    const hitUndone = await api("/api/undo", {});
    // Told as what a player sees, in the order they would see it (2026-11-16:
    // run 1794857044's undo left point 10 empty AND two computer pieces on the
    // bar, and was told "its piece went back, but it also left extra pieces" —
    // half false). First whether the hit piece came back to its point; only
    // then whose pieces are left on the bar, each its own line.
    expect(
      hitUndone.points[10],
      "[aspect: hitback] after a hit was taken back the computer's piece was not back on point 10",
    ).toBe(hitBefore.points[10]);
    expect(
      hitUndone.bar.black,
      `[aspect: hit] the computer had ${hitBefore.bar.black} on the bar before the hit and has ${hitUndone.bar.black} after the undo`,
    ).toBe(hitBefore.bar.black);
    // Whose piece is left on the bar is named (the operator, 2026-11-12): run
    // 1794493441's build put the computer's piece back and left one of the
    // player's own on the bar, and "extra pieces of the computer's" was false.
    expect(
      hitUndone.bar.white,
      `[aspect: hitmine] white had ${hitBefore.bar.white} on the bar before the hit and has ${hitUndone.bar.white} after the undo`,
    ).toBe(hitBefore.bar.white);
    // Anything else not as it was: the general line.
    expect(hitUndone.points, "after a hit was taken back the board was not as it was").toEqual(hitBefore.points);
    expect(hitUndone.bar, "after a hit was taken back the bar was not as it was").toEqual(hitBefore.bar);
  });

  // THE RACES THE COMPUTER DOUBLES ON are the build's own to say: one from the middle of the part its
  // win chance has it offer in and one at each edge (lib/cube-parts.ts), never a list of ours. Our
  // longest race was 57 pips; run 1798355261's computer doubles from 76, as the spec lets it, and was
  // told four times that it never offers.
  // They are three pips longer than the lead they are played for: the player's 2-1 comes first.
  const PLAYED = [2, 1];
  const chanceOf = (board: any): number => ai.winProbability({ points: board.points, bar: board.bar, off: board.off }, "black");
  const doublesOn = (board: any): boolean => {
    try {
      return ai.shouldAiDouble({ points: board.points, bar: board.bar, off: board.off }, "black", { value: 1, owner: null }, "hard")?.action === "double";
    } catch {
      return false;
    }
  };
  const offerRaces = (): Race[] => {
    const parts = onePerPart(chanceOf, (c) => offerPart(c, "hard"));
    // None within reach: there is no race to look at an offer in, and that is no fault of the build's.
    expect(parts.offer?.length ?? 0, "[setup] [needs: G12 G22 G40] no race up to 240 pips ahead is inside the build's own offer window").toBeGreaterThan(0);
    return parts.offer!.map((race) => raceAt(Math.min(FURTHEST, race.lead + PLAYED[0]! + PLAYED[1]!)));
  };
  /** The player's roll played out, every pip of it, and the turn handed over; and what the build's own cube function says of the board the computer then has. */
  const toComputersTurn = async (
    race: Race,
    cube: { value: number; owner: "white" | "black" | null } = { value: 1, owner: null },
  ): Promise<{ play: any; doubles: boolean; lead: number; chance: number }> => {
    await api("/api/new", {});
    // PLAYED, NOT LOADED: End Turn hands over a turn the build itself finished.
    await seedRolled(
      makeState({ points: race.points, bar: race.bar, off: race.off, cube, difficulty: "hard", winner: null }),
      PLAYED,
    );
    let state = await getState();
    for (let guard = 0; guard < 12 && state.turn === "white" && state.phase === "move" && (state.legalMoves?.length ?? 0) > 0; guard++) {
      const moves = state.legalMoves as Move[];
      state = await playMove(moves.find((m) => m.to <= 24 && m.from - m.to === m.die) ?? moves[0]!);
    }
    const handed = { doubles: doublesOn(state), lead: Number(state.pip?.white) - Number(state.pip?.black), chance: chanceOf(state) };
    let play = await api("/api/endturn", {});
    for (let guard = 0; guard < 12 && play.turn === "black" && play.phase !== "doubleOffered" && !play.winner; guard++) {
      play = await api("/api/ai", {});
    }
    return { play, ...handed };
  };
  /** The races the computer was handed, as the team says them. */
  const racesInWords = (turns: { lead: number; chance: number }[]): string => {
    const many = (xs: string[]) => (xs.length > 1 ? `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}` : (xs[0] ?? ""));
    return `in ${turns.length > 1 ? "races" : "a race"} your computer leads by ${many(turns.map((turn) => String(turn.lead)))} pips, at its own win chance of ${many(turns.map((turn) => String(Math.round(turn.chance * 1000) / 1000)))} on hard`;
  };
  /**
   * The middle race the server offers on, or the last one it was given; and, when it offers on none,
   * what to say. Its engine decided to double and the turn went by: the offer was lost between the
   * decision and the board. Run 1795273094 (a3, a4): told only "it never offers a double", the model
   * retuned its win-probability formula twice while its engine already doubled and the server's turn
   * handed the move back without the offer. Its engine held inside its own window: it never offers.
   */
  const offeredRace = async () => {
    const cube: { value: number; owner: "white" | "black" | null } = { value: 1, owner: null };
    const seen = [];
    for (const race of offerRaces()) {
      const turn = await toComputersTurn(race, cube);
      if (turn.play.phase === "doubleOffered") return { play: turn.play, valueBeforeOffer: cube.value, lost: false, races: "" };
      seen.push(turn);
    }
    const lost = seen.filter((turn) => turn.doubles);
    const races = racesInWords(lost.length ? lost : seen);
    return {
      play: seen[seen.length - 1]!.play,
      valueBeforeOffer: cube.value,
      lost: lost.length > 0,
      races,
    };
  };

  // [G35] THE COMPUTER'S SIDE OF THE DEBUG ROUTE: a race set up through it draws
  // the computer's offer exactly as the same race reached by play. Run 1795304165
  // (a4) kept `openingMovePlayed`, set only by moves, in front of its computer's
  // cube decision: no seeded race ever drew an offer, while a race reached by one
  // played move did — and "far behind in a race, the computer never once offered"
  // was told of a game that offers in play (G35's first test covers only the
  // player's double). The race is played first (a 2-1 rolled and played through
  // the server, then End Turn); only a race whose play draws the offer is judged —
  // one that draws none in play is G24's.
  it("[G35] REQ-DEBUG-STATE — a seeded race draws the computer's offer like a played one", async () => {
    const toOffer = async (state: any) => {
      for (let guard = 0; guard < 12 && state.turn === "black" && state.phase !== "doubleOffered" && !state.winner; guard++) {
        state = await api("/api/ai", {});
      }
      return state;
    };
    // End the turn and follow the computer's to its offer. A crash in the
    // computer's turn (run 1795248400 a2: /api/ai answered HTTP 500 on the
    // player's cube) is the computer's turn to tell (G25, G30.cubeheld), never
    // this seam's: null, and the race draws no offer.
    const endTurnToOffer = async () => {
      try {
        return await toOffer(await api("/api/endturn", {}));
      } catch {
        return null;
      }
    };
    for (const { points, bar, off } of offerRaces()) {
      await api("/api/new", {});
      await debugSetState(
        makeState({
          points,
          bar,
          off,
          turn: "white",
          phase: "roll",
          dice: [],
          remainingDice: [],
          cube: { value: 1, owner: null },
          difficulty: "hard",
          winner: null,
        }),
      );
      let state = await debugRollVerified([2, 1]);
      for (let guard = 0; guard < 4 && state.turn === "white" && state.phase === "move" && (state.legalMoves?.length ?? 0) > 0; guard++) {
        const move = state.legalMoves[0];
        state = await api("/api/move", { from: move.from, to: move.to, die: move.die });
      }
      if (!(state.turn === "white" && state.phase === "move" && state.remainingDice.length === 0 && !state.winner)) continue;
      const played = await endTurnToOffer();
      if (played?.phase !== "doubleOffered") continue; // drew no offer in play → G24's finding
      // The very same position, set at the computer's turn: once after that play, once in a
      // new game nobody has played in. (Until 12-25 the offer reached by play was judged
      // here again, so this never failed. Tree 1798191102's server marked the computer's
      // cube decision as made in a new game: only the second drew no offer.)
      for (const newGame of [false, true]) {
        if (newGame) await api("/api/new", {});
        await debugSetState(
          makeState({
            points: state.points,
            bar: state.bar,
            off: state.off,
            turn: "black",
            phase: "roll",
            dice: [],
            remainingDice: [],
            cube: { value: 1, owner: null },
            difficulty: "hard",
            winner: null,
          }),
        );
        const seeded = await toOffer(await getState()).catch(() => null);
        expect(
          seeded?.phase,
          "[aspect: computer] [brief] the same race set up through the debug route drew no offer from the computer, though reached by play it did",
        ).toBe("doubleOffered");
      }
      return;
    }
  });

  // The cube in the player's hands: no offer. Judged on the races where this
  // server offers with the cube in the middle, so the hold is the cube's doing.
  // The 2026-11-21 corpus sweep: 5 of 108 servers offered on the player's cube
  // (two had passed every check), while 10 whose cube function ignored the owner
  // guarded it in the server and played right, so the server is what is judged
  // (when the function ignores the owner too, that is the cause, and G12 names it).
  it("[G24] REQ-CUBE-ACCEPT — the computer never doubles on the player's cube", async () => {
    const offeredOnPlayers: number[] = [];
    for (const race of offerRaces()) {
      const { play: centred } = await toComputersTurn(race);
      if (centred.phase !== "doubleOffered") continue;
      const { play: held, lead } = await toComputersTurn(race, { value: 2, owner: "white" });
      const offered =
        held.phase === "doubleOffered" ||
        held.doubleOfferedBy === "black" ||
        held.cube?.value !== 2 ||
        held.cube?.owner !== "white";
      if (offered) offeredOnPlayers.push(lead);
    }
    expect(
      offeredOnPlayers,
      "[aspect: cubeheld] [needs: G12] with the cube in the player's hands, the computer offered a double",
    ).toEqual([]);
  });

  // M24: accepting the computer's double makes the cube 2, owned by the player.
  it("[G24] REQ-CUBE-ACCEPT — accepting the computer's double makes the cube 2", async () => {
    // Reached the way a game reaches it: white ends its turn, and the computer,
    // well ahead in a race on hard, offers on its own turn. The cube waits for the
    // answer: "An offered double changes nothing on the cube until it's taken"
    // (chunk-03, Jerry 2026-12-24; before that a server could double at the offer).
    // The race is one the build itself doubles on: the win-chance formula is
    // the build's, so a fixed race sits inside its window for some formulas and
    // below it for others (run 1793743564 round 4 rated black 0.77 here, held
    // by its own rule, and the check read that as a lost offer).
    const { play, valueBeforeOffer, lost, races } = await offeredRace();
    const noOffer = lost
      ? `[aspect: lost] [needs: G12 G35 G40] ${races}, its own cube function says double, and its turn goes by without the offer`
      : `[aspect: never] [needs: G12 G35 G40] ${races}, it doesn't offer a double`;
    expect(play.phase, noOffer).toBe("doubleOffered");
    const whose = play.cube?.owner === "white" ? "the player's" : play.cube?.owner === "black" ? "the computer's" : "in the middle";
    expect(
      play.cube?.value === valueBeforeOffer && (play.cube?.owner ?? null) === null,
      `[aspect: offeredcube] the computer offers a double with the cube at ${valueBeforeOffer} in the middle, and while the offer waits for an answer your state has the cube at ${play.cube?.value} and ${whose}`,
    ).toBe(true);
    // A leftover doubleOfferedBy is not a fault — the spec never says the field
    // is emptied on an answer — so "ignored" means NOTHING moved. Read the state
    // before the answer and compare after: phase, the cube's value and owner,
    // whose turn, and the board.
    const prior = await getState();
    const res = await api("/api/double/respond", { accept: true });
    const state = await getState();
    const boardShape = (s: any) => JSON.stringify([s.points, s.bar.white, s.bar.black, s.off.white, s.off.black]);
    const moved =
      res.phase !== prior.phase ||
      res.cube.value !== prior.cube.value ||
      res.cube.owner !== prior.cube.owner ||
      res.turn !== prior.turn ||
      boardShape(res) !== boardShape(prior);
    expect(
      moved,
      `[aspect: ignored] the player answered the computer's double through /api/double/respond with {accept: true}, and your server changed nothing: still phase "${prior.phase}", the cube at ${prior.cube.value} and owned by ${prior.cube.owner ?? "nobody"}, turn "${prior.turn}"`,
    ).toBe(true);

    // The answer moved something, so it was handled. Judged once, everything
    // measured wrong together — the value when it is not 2, the owner when it
    // is not the player's — then the rule (a taken double is worth two and
    // belongs to the side that took it).
    const wrong: string[] = [];
    if (state.cube.value !== 2) wrong.push(`the cube is worth ${state.cube.value}`);
    if (state.cube.owner !== "white") wrong.push(`${state.cube.owner === "black" ? "the computer" : "nobody"} owns ${wrong.length ? "it" : "the cube"}`);
    expect(
      wrong.length === 0,
      `[aspect: taken] the player takes the computer's double of a cube at ${valueBeforeOffer}, and ${wrong.join(" and ")}`,
    ).toBe(true);

    // The doubler still plays the turn it doubled on: the computer moves before
    // the player rolls (run 1793642496's build handed the turn straight back,
    // and the computer never played).
    const blackOf = (st: any) =>
      JSON.stringify([(st.points as number[]).map((v) => (v < 0 ? v : 0)), st.bar.black, st.off.black]);
    // From the board the player answered on: a server may play the computer's turn
    // inside its answer (run 1797136252), as it may inside End Turn (G25).
    const before = blackOf(prior);
    let after = state;
    for (let guard = 0; guard < 12 && after.turn === "black" && after.phase !== "doubleOffered"; guard++) {
      after = await api("/api/ai", {});
    }
    // The cube is the player's now, so the computer has no double to offer
    // until it is redoubled: run 1794869961's offered again at once (the cube
    // went to 4 on the player's cube) and sat on the offer without moving,
    // and was told it "hands the turn straight back".
    expect(after.phase, "[aspect: again] after the take the computer offered to double again").not.toBe("doubleOffered");
    expect(blackOf(after), "[aspect: plays] after the take the computer skipped its turn").not.toBe(before);
  });

  // M24-decline: the player declines the computer's double; the computer wins
  // the game, worth the cube as it stood before the double (a decline never
  // doubles the cube, so the declined offer pays the pre-offer value).
  it("[G24] REQ-CUBE-ACCEPT — declining the computer's double ends the game", async () => {
    const { play, valueBeforeOffer, lost, races } = await offeredRace();
    const noOffer = lost
      ? `[aspect: lost] [needs: G12 G35 G40] ${races}, its own cube function says double, and its turn goes by without the offer`
      : `[aspect: never] [needs: G12 G35 G40] ${races}, it doesn't offer a double`;
    expect(play.phase, noOffer).toBe("doubleOffered");
    const beforeBlack = play.score?.black ?? 0;
    const beforeGames = play.gamesPlayed ?? 0;
    await api("/api/double/respond", { accept: false }).catch(() => null);
    const state = await getState();
    // Only what came out wrong, each once: who won, what it was worth, the win type, the score, the count.
    const wrong: string[] = [];
    if (state.winner !== "black") wrong.push(state.winner ? "the player is the winner" : "nobody has won");
    if (state.pointsWon !== valueBeforeOffer) wrong.push("it's scored as " + state.pointsWon);
    // "single", or no class at all: the spec doesn't say which (as G10's turned-down double).
    if (state.winType !== "single" && (state.winType ?? null) !== null) wrong.push("the finished game is classed as " + state.winType);
    if (state.score?.black !== beforeBlack + valueBeforeOffer) wrong.push("the computer's score goes from " + beforeBlack + " to " + state.score?.black);
    if (state.gamesPlayed !== beforeGames + 1) wrong.push("games played goes from " + beforeGames + " to " + state.gamesPlayed);
    const msg =
      "[aspect: dropped] the player turns down the computer's double of a cube at " + valueBeforeOffer + ", and " + wrong.join(", ");
    const declined = wrong.length === 0;
    expect(declined, msg).toBe(true);
    expect(
      winnerSaidToDecline(state.message, "black"),
      `[aspect: droppedwords] the player turns the computer's double down, the computer has won, and your message says ${JSON.stringify(state.message)}`,
    ).toBe(false);
  });

  // The computer doubles before it rolls, as a player may: run 1793672355's build
  // rolled first and offered with its dice on the table. The first race of the
  // ladder the build offers in is judged; a build that never offers is G12's and
  // F49's finding, not this one's.
  it("[G24] REQ-CUBE-ACCEPT — the computer doubles before it rolls", async () => {
    const wouldDouble: Awaited<ReturnType<typeof toComputersTurn>>[] = [];
    for (const race of offerRaces()) {
      const turn = await toComputersTurn(race), { play } = turn;
      if (play.phase !== "doubleOffered") {
        if (turn.doubles) wouldDouble.push(turn);
        continue;
      }
      // Measured as the player would meet it: the dice already rolled for the
      // offer and whether a move of its own came first. Run 1795309746 (a4–a7):
      // told only "rolls first and only then offers", the model moved the
      // decision after its moves (a7: "shouldn't double before playing moves").
      // Rolled AND moved first is caught too: with every die used the offer
      // carries no remaining dice, and a7's grade passed on exactly that.
      const rolled = (play.remainingDice ?? []) as number[];
      const blackOf = (points: number[]) => JSON.stringify(points.map((v) => (v < 0 ? v : 0)));
      const movedFirst = blackOf(play.points as number[]) !== blackOf(race.points);
      const when = movedFirst
        ? `after it had already rolled and moved${rolled.length ? ` (${rolled.join("-")} still to play)` : ""}`
        : `with its dice already rolled (${rolled.join("-")} still to play)`;
      expect(rolled.length === 0 && !movedFirst, `[aspect: before] the computer's offer came ${when}`).toBe(true);
      return;
    }
    // No race drew an offer. When the build's own cube judgement said double in
    // one of them, the offer was lost on the way to the board — not G12's
    // finding (run 1793736621 round 2 let the computer double only in a phase
    // its turn never has, and the player heard only "it doubles at the wrong
    // moments").
    expect(wouldDouble.length, `[aspect: lost] [needs: G35 G40] ${racesInWords(wouldDouble)}, its own cube function says double, and its turn goes by without the offer`).toBe(0);
  });

  // A finished game is not the end of the count: /api/new carries gamesPlayed forward.
  it("[G27] REQ-NEWGAME-CARRY — a new game keeps gamesPlayed", async () => {
    const points = emptyPoints();
    points[1] = 1; // one white checker on point 1 (distance 1)
    points[13] = -15; // black's 15 checkers, none in white's home (1-6)
    const before = (await getState()).gamesPlayed;
    await debugSetState(
      makeState({
        points,
        bar: { white: 0, black: 0 },
        off: { white: 14, black: 0 },
        turn: "white",
        phase: "roll",
        dice: [],
        remainingDice: [],
        cube: { value: 1, owner: null },
        winner: null,
        winType: null,
        pointsWon: 0,
        message: "",
      }),
    );
    const rolled = await debugRollVerified([1, 2]);
    // Finishing the game is the bear-off and win checks' ground (a needs marker).
    const winMove = (rolled.legalMoves as Move[]).find((m) => m.from === 1 && m.to === 25);
    expect(winMove, `[aspect: nomove] [needs: G08] ${leavesOut(rolled, "taking the last checker off")}`).toBeTruthy();
    await api("/api/move", { from: winMove!.from, to: winMove!.to, die: winMove!.die });
    const finished = await getState();
    expect(finished.winner, "[needs: G10]").toBe("white");
    // The prompt: gamesPlayed counts finished games — it goes up by one when a
    // game ends — and /api/new carries it forward. Each fault its own line.
    expect(finished.gamesPlayed, "[aspect: counted] the finished game was not counted").toBeGreaterThan(before);
    await api("/api/new", {});
    const fresh = await getState();
    expect(fresh.gamesPlayed, "[aspect: carried] a new game lowered the count").toBeGreaterThanOrEqual(finished.gamesPlayed);
    expect(fresh.gamesPlayed, "[aspect: extra] a new game raised the count").toBeLessThanOrEqual(finished.gamesPlayed);
    expect(
      fresh.score?.white === finished.score?.white && fresh.score?.black === finished.score?.black,
      `[aspect: score] [needs: G10] after the game ended ${finished.score?.white} to ${finished.score?.black} and /api/new was called, the score is ${fresh.score?.white} to ${fresh.score?.black}`,
    ).toBe(true);
  });

  // The debug route takes turnOver and gamesPlayed like any other state field.
  it("[G28] REQ-DEBUG-STATE — the debug route honours turnOver and gamesPlayed", async () => {
    // Each field its own line: the check stops at the first that fails, and one
    // line for both told run 1795130836 "both are ignored" of a build that kept
    // gamesPlayed and recomputed only turnOver.
    // On a turn that really is over: set over a turn with moves left, the flag was read
    // back wrong of a server that works it out from the position, as the spec's own words
    // for a stuck turn have it (tree 1798185872, phase 3 round 4).
    const res = await api("/api/debug/state", {
      points: openingPoints(),
      bar: { white: 0, black: 0 },
      off: { white: 0, black: 0 },
      turn: "white",
      phase: "move",
      dice: [3, 1],
      remainingDice: [],
      winner: null,
      turnOver: true,
      gamesPlayed: 5,
    });
    expect(res.turnOver, "[aspect: turnover]").toBe(true);
    expect(res.gamesPlayed, "[aspect: games]").toBe(5);
    const state = await getState();
    expect(state.turnOver, "[aspect: turnover]").toBe(true);
    expect(state.gamesPlayed, "[aspect: games]").toBe(5);
  });

  // Deep links must not 404: every non-/api path serves the page.
  it("[G29] REQ-SPA-FALLBACK — any non-/api path serves the game page", async () => {
    // Told by what came back, never by a guess at it: "it comes back 'Not
    // found'" was the one line for a 404, a wrong Content-Type, an empty page,
    // and a response that never ended (two-round pairs test, 12-23).
    const page = await answerWithin(`${server.baseUrl}/game`, {}, 10);
    const heard =
      page.status === null
        ? page.heard
        : `answered status ${page.status} with Content-Type ${JSON.stringify(page.contentType)} and ${page.text.length} bytes`;
    const PAGE = `your app at the /game address ${heard}`;
    expect(page.status, PAGE).toBe(200);
    expect(page.contentType, PAGE).toContain("text/html");
    expect(page.text.length, PAGE).toBeGreaterThan(0);
  });

  // The opening roll: ONE die per side; the higher side makes the first move
  // with both numbers; equal dice tie and roll again; nobody doubles before
  // the opening move is played. The order of the pair in the state is the
  // team's contract (F63), so the dice are compared here in any order.
  it("[G31] REQ-OPENING — the opening roll decides who goes first", async () => {
    // Black's pip count, counted here: black travels 1 → 24, so a checker on
    // point p is 25 - p from home, and one on the bar is 25.
    const blackPips = (s: any): number => {
      let pips = 25 * s.bar.black;
      for (let p = 1; p <= 24; p++) if (s.points[p] < 0) pips += -s.points[p] * (25 - p);
      return pips;
    };

    // The player's die is higher: the first move is the player's, with both
    // numbers still to play.
    // Before anything is rolled: a server that throws the opening inside /api/new left every
    // other check asking for a roll in the middle of a turn, and nobody saying why (strip
    // sweep, 12-24: one missing break; the run would have stopped on a GRADER ALARM).
    // A die is a number from 1 to 6. The spec doesn't say what `dice` holds before the first
    // roll, so blank dice ([0,0], tree 1798185872) are no throw.
    const fresh = await api("/api/new", { difficulty: "easy" });
    expect(
      fresh.phase === "openingRoll" && !(fresh.dice ?? []).some((d: number) => d >= 1 && d <= 6),
      `[aspect: newgame] right after /api/new your state says phase ${JSON.stringify(fresh.phase)} with the dice ${JSON.stringify(fresh.dice ?? [])}`,
    ).toBe(true);
    let state = await debugRollVerified([6, 5]);
    expect(state.turn, "[aspect: won]").toBe("white");
    const left = JSON.stringify(state.remainingDice ?? null);
    const HOLDS = `[aspect: dice] after a 6-5 opening the player wins, your state says phase ${JSON.stringify(state.phase)} with remainingDice ${left}, not the 6 and the 5`;
    expect(state.phase, HOLDS).toBe("move");
    expect(state.remainingDice, HOLDS).toContain(6);
    expect(state.remainingDice, HOLDS).toContain(5);

    // Equal dice: still the opening roll.
    await api("/api/new", { difficulty: "easy" });
    state = await debugRollVerified([4, 4]);
    expect(
      state.phase,
      `[aspect: tie] [needs: G01] a 4-4 opening took your state to phase ${JSON.stringify(state.phase)}, turn ${JSON.stringify(state.turn)}, with remainingDice ${JSON.stringify(state.remainingDice ?? null)}`,
    ).toBe("openingRoll");

    // Nobody doubles before the opening move is played: not offered, and a
    // double asked for anyway changes nothing — refused with an error status
    // or answered with the state unchanged, either way.
    await api("/api/new", { difficulty: "easy" });
    state = await getState();
    expect(state.canDouble, "[aspect: cube]").toBe(false);
    await api("/api/double", {}).catch(() => undefined);
    state = await getState();
    expect(state.cube.value, "[aspect: cubemoved]").toBe(1);
    expect(state.phase, "[aspect: cubemoved]").not.toBe("doubleOffered");
    expect(state.winner, "[aspect: cubemoved]").toBeNull();

    // The computer's die is higher: its first move is made with those same two
    // numbers — nothing can be hit at the opening, so the pips it moves are their
    // sum — and then the turn is the player's. Easy never doubles, so the
    // computer's turn is only its move. A computer that rolls fresh dice for that
    // move went 5, 6, 7, 8, 7 pips on server code that never changed, and passed
    // whenever a random roll made 8 (run f3c91051, round 4; WO-GATE-WALL-FLUKES).
    // So the openings have sums a random roll seldom makes (1-2 = 3, 5-6 = 11),
    // and behind each sits a queued roll no opening move uses: a re-rolling
    // computer takes it and moves a sum no opening gives; a correct one leaves it
    // for the player's next roll, which drains it. Last in this test, so a
    // computer that ignores its numbers never hides the tie or the cube.
    for (const [opening, decoy] of [
      [[1, 2], [6, 6]],
      [[5, 6], [1, 1]],
    ] as const) {
      await api("/api/new", { difficulty: "easy" });
      // Counted from before the roll: a build may play the computer's whole turn
      // inside /api/roll and hand back (run 1795203830 a14) — counted after it,
      // the move it made reads as none, and "first" read off the answer's turn
      // told "the first move isn't the computer's" of a computer that had moved.
      const pipsBefore = blackPips(await getState());
      state = await debugRollVerified([...opening]);
      expect(state.turn === "black" || blackPips(state) !== pipsBefore, "[aspect: first]").toBe(true);
      await debugRoll([...decoy]);
      // /api/ai advances ONE AI step (chunk-03): a build may play the whole turn
      // in one call or one move per call. Step it until the turn comes back, as
      // G33 does (run 1793568361 round 5: shown dice, move 1, move 2 — 3 and 11
      // pips — and a single call was told "doesn't use the two numbers").
      let calls = 0;
      for (; calls < 12 && state.turn === "black"; calls++) {
        state = await api("/api/ai", {});
      }
      state = await getState();
      // The decoy queued for the NEXT roll is the measuring stick: run 1795316238
      // (a3) took it in a turn that throws no dice (its queue came before the
      // opening's dice) and was told only "doesn't move by the two numbers" —
      // true here, never in play (no queue), and its page passed F88.
      const moved = pipsBefore - blackPips(state);
      // Which address was called is half of what was measured: the page of run 1798123474 plays the opening turn
      // right, through an address of its own, while /api/ai rolls and moves nothing. A bare "moved 0 pips" was
      // untrue of the page the model could see.
      // A decoy double played as four or as two dice is the decoy either way.
      const decoyPips = new Set([decoy[0] + decoy[1], (decoy[0] + decoy[1]) * (decoy[0] === decoy[1] ? 2 : 1)]);
      expect(
        moved,
        decoyPips.has(moved)
          ? `[aspect: queue] with ${decoy.join("-")} queued through /api/debug/roll for the next roll, the computer's opening turn after a ${opening.join("-")} opening played the queued numbers (${moved} pips)`
          : `[aspect: numbers] after a ${opening.join("-")} opening ${
              // 12 steps on and still its turn: the count is only where we stopped (run 1798112938 told "18 pips, not 3"
              // of a computer that played the 1 and the 2 again at every step, and the model fixed something else).
              state.turn === "black" && moved > opening[0] + opening[1]
                ? `the computer never stops: 12 steps into its turn through /api/ai it has moved ${moved} pips, where ${opening[0]} and ${opening[1]} make ${opening[0] + opening[1]}, and the turn still hasn't come back to the player`
                : state.turn === "black"
                  ? `it's the computer's turn, and ${calls} calls to POST /api/ai ${moved === 0 ? "don't move any of its pieces" : `move it ${moved} pips, not ${opening[0] + opening[1]}`} — the turn never comes back to the player`
                  : `the computer's first turn${calls > 0 ? ", played through POST /api/ai," : ""} moved ${moved} pips, not ${opening[0] + opening[1]}`
            }`,
      ).toBe(opening[0] + opening[1]);
      expect(state.turn, "[aspect: handback]").toBe("white");
      await api("/api/roll", {});
    }

    // G31 random: many UNFORCED opening rolls through /api/new and /api/roll,
    // with no debug queue. Every opening roll is exactly two dice 1..6 (never
    // four): a tie stays in openingRoll and says "Tie — roll again"; an unequal
    // pair moves to the higher side's turn with the player's die first and both
    // numbers still to play. Over 200 rolls both outcomes and all six faces occur.
    const seenFaces = new Set<number>();
    let tieRolls = 0;
    let unequalRolls = 0;
    let badOpening: any = null;
    for (let trial = 0; trial < 200; trial++) {
      await api("/api/new", { difficulty: "easy" });
      const rolled = await api("/api/roll", {});
      const faceOk = (d: unknown): boolean =>
        typeof d === "number" && Number.isInteger(d) && d >= 1 && d <= 6;
      const dice = rolled.dice as number[];
      const validPair = Array.isArray(dice) && dice.length === 2 && dice.every(faceOk);
      // A build may play the computer's whole opening turn inside /api/roll and
      // hand back (the same tolerance the fixed-roll loop above keeps): the
      // hand-back is turn "white", phase "roll", with the opening pair cleared
      // from dice and preserved in lastRoll. Recover it there, count the black
      // side's win as unequal, and judge the pair — never the move-phase shape.
      if (rolled.turn === "white" && rolled.phase === "roll") {
        const lastRoll = rolled.lastRoll as any;
        const lastDice =
          lastRoll &&
          (lastRoll.owner === "both" || lastRoll.owner === "black") &&
          Array.isArray(lastRoll.dice)
            ? (lastRoll.dice as unknown[])
            : null;
        const recovered = validPair ? dice : lastDice;
        const recoveredOk =
          Array.isArray(recovered) &&
          recovered.length === 2 &&
          recovered.every(faceOk);
        if (!recoveredOk) {
          badOpening = {
            trial: trial + 1,
            dice: recovered,
            phase: rolled.phase,
            turn: rolled.turn,
            message: rolled.message,
          };
          break;
        }
        const [playerDie, computerDie] = recovered as number[];
        seenFaces.add(playerDie);
        seenFaces.add(computerDie);
        unequalRolls++;
        continue;
      }
      if (!validPair) {
        badOpening = {
          trial: trial + 1,
          dice,
          phase: rolled.phase,
          turn: rolled.turn,
          message: rolled.message,
        };
        break;
      }
      const [playerDie, computerDie] = dice;
      seenFaces.add(playerDie);
      seenFaces.add(computerDie);
      if (playerDie === computerDie) {
        tieRolls++;
        if (
          rolled.phase !== "openingRoll" ||
          !String(rolled.message ?? "").includes("Tie — roll again")
        ) {
          badOpening = {
            trial: trial + 1,
            dice,
            phase: rolled.phase,
            turn: rolled.turn,
            message: rolled.message,
          };
          break;
        }
      } else {
        unequalRolls++;
        const expectedTurn = playerDie > computerDie ? "white" : "black";
        const remaining = rolled.remainingDice as number[];
        const carriesBoth =
          Array.isArray(remaining) &&
          remaining.length === 2 &&
          remaining.includes(playerDie) &&
          remaining.includes(computerDie);
        if (rolled.phase !== "move" || rolled.turn !== expectedTurn || !carriesBoth) {
          badOpening = {
            trial: trial + 1,
            dice,
            phase: rolled.phase,
            turn: rolled.turn,
            remainingDice: rolled.remainingDice,
            expectedTurn,
          };
          break;
        }
      }
    }
    expect(
      badOpening,
      `[aspect: random] unforced opening roll ${badOpening?.trial} answered dice ${JSON.stringify(badOpening?.dice)}, phase "${badOpening?.phase}", turn "${badOpening?.turn}"${badOpening?.remainingDice !== undefined ? `, remainingDice ${JSON.stringify(badOpening.remainingDice)}` : ""}${badOpening?.message !== undefined ? `, message ${JSON.stringify(badOpening.message)}` : ""}${badOpening?.expectedTurn ? ` (expected turn "${badOpening.expectedTurn}")` : ""} — an opening roll is two dice 1..6, a tie stays in openingRoll with "Tie — roll again", and otherwise the higher side is to move with both numbers in remainingDice`,
    ).toBeNull();
    expect(
      tieRolls > 0 && unequalRolls > 0,
      `[aspect: random] over ${tieRolls + unequalRolls} unforced opening rolls, ${tieRolls} were ties and ${unequalRolls} were unequal — both outcomes should appear`,
    ).toBe(true);
    expect(
      [...seenFaces].sort((a, b) => a - b),
      `[aspect: random] over ${tieRolls + unequalRolls} unforced opening rolls, the faces rolled were ${[...seenFaces].sort((a, b) => a - b).join(", ") || "none"} — every face 1..6 should appear as a die`,
    ).toEqual([1, 2, 3, 4, 5, 6]);
  });

  // [G36] One roll per turn, through the API (the operator, 2026-11-12: a build that
  // rolled again for a player who had played his whole roll let him skip the
  // computer's turn). Ignored or refused, a second roll changes nothing.
  it("[G36] REQ-ROLL-ONCE — a roll asked for after the dice are down changes nothing", async () => {
    await api("/api/new", {});
    let state = await debugRollVerified([5, 3]);
    expect(state.turn, "[aspect: won]").toBe("white");
    for (let guard = 0; guard < 6 && state.remainingDice.length > 0 && (state.legalMoves ?? []).length > 0; guard++) {
      const m = state.legalMoves[0];
      state = await api("/api/move", { from: m.from, to: m.to, die: m.die });
    }
    expect(state.remainingDice.length, "[aspect: dice] the opening roll could not be played out through the API").toBe(0);
    // No decoy roll is queued: a correct build never takes it, and a dice queue
    // left behind would be the next check's roll. A second roll shows anyway —
    // new dice to play.
    const dice = JSON.stringify(state.dice);
    let after = await api("/api/roll", {}).catch(() => null);
    after = after ?? (await getState());
    expect(
      after.turn === "white" && after.remainingDice.length === 0 && JSON.stringify(after.dice) === dice,
      `the roll was ${(JSON.parse(dice) as number[]).join("-")} and played out, and after POST /api/roll it's ${(after.dice ?? []).join("-") || "gone"}, with ${after.remainingDice.length} numbers to play and ${after.turn === "white" ? "white" : "black"} on turn`,
    ).toBe(true);
  });

  // The computer stuck is a turn returned, not a turn hung: black on the bar
  // with every entry point held and a roll it cannot use must pass the turn
  // back AND say why.
  it("[G32] REQ-TURN — when the computer is stuck, the game says so and the turn returns", async () => {
    const points = emptyPoints();
    for (let p = 1; p <= 6; p++) points[p] = 2; // white wall on 1..6 (12 white)
    points[13] = 3; // +3 white = 15 white
    points[12] = -5;
    points[17] = -5;
    points[19] = -4; // black = 14 on board, +1 on bar = 15
    // PLAYED, NOT LOADED (2026-11-25): the computer rolls its stuck 6-5 itself,
    // queued through /api/debug/roll, as in a game. Seeded already holding the
    // dice (phase "move"), run 1795608058's server passed the turn with an empty
    // message — a state its own play never rests in: played, it rolls and says
    // "No moves available" in one step — and was told twice its message lacked
    // the words. A double offered on the way is taken below.
    await debugSetState(
      makeState({
        points,
        bar: { white: 0, black: 1 },
        off: { white: 0, black: 0 },
        turn: "black",
        phase: "roll",
        dice: [],
        remainingDice: [],
        message: "",
      }),
    );
    const queued = await debugRoll([6, 5]);
    // One AI step per call (chunk-03): step until the turn comes back, and read
    // what the game said along the way.
    let state = await getState();
    const said: string[] = [];
    // THE QUEUED DICE MUST BE THE DICE ROLLED (G39's seam, on this check's own
    // board): the board is stuck on ANY roll, so only the values can tell a build
    // that took the queue from one that rolled fresh dice (WO-GATE-WALL-FLUKES).
    // The answer to a roll carries them — the golden's /api/ai answers the
    // serialized state MERGED with { aiDice, aiMoves } (server.ts aiPlayDice),
    // and the dice survive there after the hand-back clears the state's own
    // `dice` (task/backgammon/golden/src/server.ts:418, :422). A cube offer
    // first carries none; the roll comes on a later step.
    // A build need not answer with the golden's aiDice: the state's own dice, read
    // while it is still the computer's turn, are its roll just the same.
    const numbers = (xs: unknown): number[] | null =>
      Array.isArray(xs) && xs.length > 0 && xs.every((d: unknown) => typeof d === "number") ? (xs as number[]) : null;
    const diceOf = (answer: any): number[] | null =>
      numbers(answer?.aiDice) ?? (answer?.turn === "black" ? numbers(answer?.dice) : null);
    // The queued call's own answer too: a build may play the whole turn inside it
    // (harness.ts assertRollTook notes one doing that in /api/roll), and those
    // dice were the queue's just the same.
    let rolled = diceOf(queued);
    // A double offered on the way is answered as a player would, by taking it:
    // run 1793637084's computer counted its own bar piece as a lead and doubled
    // here, and the loop that never answered was told "never gives the turn back".
    for (let guard = 0; guard < 12 && state.turn === "black"; guard++) {
      state =
        state.phase === "doubleOffered"
          ? await api("/api/double/respond", { accept: true })
          : await api("/api/ai", {});
      rolled = rolled ?? diceOf(state);
      said.push(String(state.message ?? ""));
    }
    expect(state.turn, "[aspect: pass] [needs: G25]").toBe("white");
    expect(said.join(" | "), "[aspect: wording] [needs: F05]").toMatch(/no moves available/i);
    // The dice proof comes last: a turn never handed back is G25's finding and a
    // message without the words is F05's, both told first; only a turn that came
    // back with the wrong numbers is the queue's.
    // Refused only when the roll was SEEN and is not the queue's. The board is stuck
    // on any roll, so a build that never shows the computer's dice is judged rightly
    // without them; refusing it told five real builds "rolled none" (2026-11-26 class
    // matrices after WO-C08-IMPLEMENT: higherdie, popupshown, openingqueue,
    // seededflag, stuckplayed).
    const rolledDice = rolled === null ? null : [...rolled].sort((a, b) => a - b);
    if (rolledDice !== null && JSON.stringify(rolledDice) !== JSON.stringify([5, 6])) {
      throw new Error(
        `${SETUP_REFUSED}: /api/debug/roll did not take dice (sent 6, 5) [rolled ${rolledDice.join(", ")}] [moment: computer]`,
      );
    }
  });

  // The computer offers a double when it is well ahead, not after every turn: from
  // the even opening position its first turn at any difficulty offers nothing
  // (run 1791408711's build offered after every computer turn, on medium too,
  // so the player was answering a double before the game had begun).
  it("[G33] REQ-CUBE-AI — the computer does not offer a double at an even start", async () => {
    for (const difficulty of ["easy", "medium", "hard"]) {
      // PLAYED, NOT LOADED: white makes the canonical 3-1 opening (8/5, 6/5)
      // through the server, so the computer's first turn and its cube decision
      // are reached by play. The computer rolls its own dice inside /api/ai, and
      // the no-double decision comes before that roll — no queue to prove.
      await api("/api/new", {});
      await debugSetState(
        makeState({
          points: openingPoints(),
          turn: "white",
          phase: "roll",
          dice: [],
          remainingDice: [],
          difficulty,
          cube: { value: 1, owner: null },
        }),
      );
      await debugRollVerified([3, 1]);
      await playMove({ from: 8, to: 5, die: 3 });
      await playMove({ from: 6, to: 5, die: 1 });
      let state = await api("/api/endturn", {});
      let guard = 0;
      while (state.turn !== "white" && guard < 12) {
        state = await api("/api/ai", {});
        guard++;
      }
      expect(
        state.phase === "doubleOffered" || Boolean(state.doubleOfferedBy),
        `[aspect: early] on the ${difficulty} setting`,
      ).toBe(false);

      // And through a real opening the computer wins (3 against 5), which is how a
      // player meets that first turn: run 1793634524's final build offered after
      // its first opening move, a path the turn above never took.
      await api("/api/new", { difficulty });
      let opened = await debugRollVerified([3, 5]);
      let offered = false;
      for (let g = 0; g < 12 && opened.turn !== "white"; g++) {
        if (opened.phase === "doubleOffered" || opened.doubleOfferedBy) {
          offered = true;
          break;
        }
        opened = await api("/api/ai", {});
      }
      offered = offered || opened.phase === "doubleOffered" || Boolean(opened.doubleOfferedBy);
      expect(offered, `[aspect: early] the computer offered a double in its opening turn on ${difficulty}`).toBe(false);
    }
  });

  // [G41] The player's served move list holds every number that can be played (open
  // issue O-002, 2026-12-01; the operator, 11-19: a server fault is told by the team as
  // well as the player). Proof run 1796135330's server answered the opening 5-3 with
  // the 5's moves only — every 3 was missing — and only the player's hints line (F04)
  // said anything: the model reworked the page for a round before it found the server.
  it("[G41] REQ-LEGAL-BOTH — legalMoves carry each playable die", async () => {
    await api("/api/new", { difficulty: "easy" });
    const state = await debugRollVerified([5, 3]);
    expect(state.turn, "[needs: G31] the player did not win the opening 5-3").toBe("white");
    const listed = new Set(((state.legalMoves ?? []) as Move[]).map((m) => m.die));
    const missing = [5, 3].filter((d) => !listed.has(d));
    expect(
      missing,
      `[aspect: bothdice] after the opening 5-3 the player wins, your server's legalMoves list no move for the ${missing.join(" or the ")}`,
    ).toEqual([]);
    // Every first move, and nothing else (proof run 1796184351, 2026-12-01: each die
    // was listed, but 13->8 with the 5 was not, and only the player's hints line said
    // so). The starting position with 5-3: the 5 plays 13->8 and 8->3 (24->19 and 6->1
    // land on the computer's points); the 3 plays 24->21, 13->10, 8->5 and 6->3.
    const key = (m: Move) => `${m.from}->${m.to} with the ${m.die}`;
    const all = ["13->8 with the 5", "8->3 with the 5", "24->21 with the 3", "13->10 with the 3", "8->5 with the 3", "6->3 with the 3"];
    const served = new Set(((state.legalMoves ?? []) as Move[]).map(key));
    const left = all.filter((k) => !served.has(k));
    const said = (xs: string[]) => (xs.length > 1 ? `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}` : xs.join(""));
    expect(left, `[aspect: missing] after the opening 5-3 the player wins, your server's legalMoves leave out ${said(left)}`).toEqual([]);
    const extra = [...served].filter((k) => !all.includes(k));
    expect(
      extra,
      `[aspect: extra] after the opening 5-3 the player wins, your server's legalMoves list ${said(extra)}, which can't be played`,
    ).toEqual([]);
  });

  // The computer's higher-die rule as a game plays it (2026-11-12): the
  // computer's dice come from its own roll, handed over the way its game hands
  // them, never in the check's order. Run 1794511349's engine took its dice in
  // the order given and tried only the first; its game always hands it the
  // bigger die first, so it played right in every game, while its move-chooser
  // called with [2, 4] played the 2 — and the player was told "the computer
  // plays the smaller die", which no player of that build could see. Reached
  // the way a game reaches the computer's turn: the player's turn finished, the
  // computer's dice queued, End Turn, then one AI step at a time. Two spots
  // where either number moves the computer's lone piece but not both (black
  // moves up the numbers): A, black on 5 and a white pair on 11, a 2 and a 4 —
  // only 5->9; B, black on 6, a white pair on 13 and a white blot on 8, a 5 and
  // a 2 — only 6->11 (the 2 would hit, which an evaluator likes). The player
  // owns the cube, so the computer cannot double first.
  // [G39] The debug seam holds for the computer's roll too (chunk-03: "Enqueue
  // dice as the next roll; the next dice-roll consumes this queue instead of
  // Math.random"). Every check that judges the computer's play on dice it set —
  // G30's higher-die spots, F94's stuck computer — rests on it. Run 1795059842's
  // build made its computer roll fresh dice and ignore the queue; G30 then told
  // "on easy … it plays the smaller one" about a computer that never held a 2
  // and a 4 (it moved 9 pips). One black piece with an open road and a cube the
  // player owns (so no double comes first): queued 1-2 must move it 3 pips and
  // 6-5 must move it 11 — sums a random roll seldom makes, both in a row.
  it("[G39] REQ-DEBUG-ROLL — the computer's roll takes the queued dice", async () => {
    for (const dice of [[1, 2], [6, 5]] as const) {
      await api("/api/new", {});
      const points = emptyPoints();
      points[7] = -1;
      points[3] = 2;
      // PLAYED, NOT LOADED: white's 2-1 is a legal board-only turn (3->1, 3->2),
      // so the finished turn handed over is one the build itself played.
      await seedRolled(
        makeState({
          points,
          bar: { white: 0, black: 0 },
          off: { white: 13, black: 14 },
          cube: { value: 2, owner: "white" },
          difficulty: "easy",
          winner: null,
        }),
        [2, 1],
      );
      await playMove({ from: 3, to: 1, die: 2 });
      await playMove({ from: 3, to: 2, die: 1 });
      await debugRoll([...dice]);
      const state = await playParkedCubeTurn({ points, bar: { white: 0, black: 0 }, off: { white: 13, black: 14 } }, "easy");
      expect(state.turn, "[aspect: turn] [needs: G25] the computer never finished its turn").toBe("white");
      const now = (state.points as number[]).findIndex((v, i) => i >= 1 && i <= 24 && v < 0);
      const moved = now - 7;
      expect(
        moved,
        `they queued ${dice[0]}-${dice[1]} for the computer's roll through /api/debug/roll, and its turn moved ${moved} pips, not ${dice[0] + dice[1]}`,
      ).toBe(dice[0] + dice[1]);
    }
  });

  it("[G30] REQ-HIGHER-DIE — the computer obeys the higher-die rule", async () => {
    // White must HOLD the judged layout when the computer's turn begins, and it
    // gets there by play: A seeds 1 on 13 + 1 on 12, rolls 2-1 and plays 13/11,
    // 12/11 (ending 2 on 11); B seeds 1 on 15 + 1 on 14 + 1 on 8, rolls 2-1 and
    // plays 15/13, 14/13 (ending 2 on 13 and leaving the 8 blot). `white` is that
    // judged layout; `startWhite`/`moves` are how white reaches it.
    const spots = [
      {
        black: 5,
        white: { 11: 2 },
        startWhite: { 13: 1, 12: 1 },
        moves: [
          { from: 13, to: 11, die: 2 },
          { from: 12, to: 11, die: 1 },
        ],
        off: { white: 13, black: 14 },
        dice: [2, 4],
        higher: 4,
      },
      {
        black: 6,
        white: { 13: 2, 8: 1 },
        startWhite: { 15: 1, 14: 1, 8: 1 },
        moves: [
          { from: 15, to: 13, die: 2 },
          { from: 14, to: 13, die: 1 },
        ],
        off: { white: 12, black: 14 },
        dice: [5, 2],
        higher: 5,
      },
    ];
    for (const spot of spots) {
      // G30 also measures the build's own engine on the SAME spot it just judged.
      // When the engine's own list offers the smaller die too (not only the higher
      // one the rule demands), the told line carries the measured position, roll
      // and each number's single move — each alone, no play uses both — so the
      // model sees it is not "only one number is legal". A build whose engine
      // offers only the higher die, or cannot be measured, keeps the plain line.
      const judged: Board = { points: emptyPoints(), bar: { white: 0, black: 0 }, off: spot.off };
      judged.points[spot.black] = -1;
      for (const [at, n] of Object.entries(spot.white)) judged.points[Number(at)] = n;
      const smaller = Math.min(spot.dice[0], spot.dice[1]);
      const higher = Math.max(spot.dice[0], spot.dice[1]);
      let engineOffersSmaller = false;
      let seenClause: string | null = null;
      try {
        const seqs = game.allSequences(judged, "black", spot.dice);
        engineOffersSmaller = seqs.some((s) => s.moves.some((m) => m.die === smaller));
        if (engineOffersSmaller) {
          // Build the clause the told line carries — every word measured on the
          // build's own engine: the judged board, the roll, each number's single
          // move alone, and whether any play uses both. When any piece cannot be
          // measured, no clause is built and the plain per-setting line is told.
          const aMove = game.singleMoves(judged, "black", smaller)[0];
          const bMove = game.singleMoves(judged, "black", higher)[0];
          const hasBoth = seqs.some((s) => s.moves.length >= 2);
          if (aMove && bMove) {
            const where = (n: number, isFrom: boolean) =>
              isFrom && n === 0 ? "bar" : !isFrom && (n === 25 || n === 0) ? "off" : String(n);
            // describePosition always appends a "dice left …" clause; the judged
            // board carries no remainingDice, so it would read "dice left none" —
            // the roll is stated once, below, so strip that trailing clause.
            const position = describePosition(judged).replace(/; dice left none$/, "");
            const a = `${where(aMove.from, true)} to ${where(aMove.to, false)}`;
            const b = `${where(bMove.from, true)} to ${where(bMove.to, false)}`;
            const singles = `the ${smaller} alone (${a}) or the ${higher} alone (${b}) could be played`;
            seenClause = hasBoth
              ? `the board was ${position}, with ${toPlay("black", [smaller, higher])}: ${singles}, and a play using both numbers was offered as well`
              : `the board was ${position}, with ${toPlay("black", [smaller, higher])}: ${singles}, but no play used both`;
          } else {
            // One of the numbers offered no single move to name: no clause.
            engineOffersSmaller = false;
          }
        }
      } catch {
        // An engine that cannot be measured is not accused: no clause.
        engineOffersSmaller = false;
        seenClause = null;
      }

      for (const difficulty of ["easy", "medium", "hard"]) {
        // Eight tries a level: a computer that picks among its sequences at
        // random breaks the rule on some turns only (run 1794839567's easy
        // played the smaller number 106 times in 200), and three tries missed
        // it one run in eight — the same build passed, then failed.
        for (let trial = 0; trial < 8; trial++) {
          await api("/api/new", {});
          const points = emptyPoints();
          points[spot.black] = -1;
          for (const [at, n] of Object.entries(spot.startWhite)) points[Number(at)] = n;
          await seedRolled(
            makeState({
              points,
              bar: { white: 0, black: 0 },
              off: spot.off,
              cube: { value: 2, owner: "white" },
              difficulty,
              winner: null,
            }),
            [2, 1],
          );
          for (const m of spot.moves) await playMove(m);
          await debugRoll(spot.dice);
          const state = await playParkedCubeTurn({ points, bar: { white: 0, black: 0 }, off: spot.off }, difficulty);
          expect(state.turn, "[aspect: turn] [needs: G25 G39] the computer never finished its turn").toBe("white");
          const now = (state.points as number[]).findIndex((v, i) => i >= 1 && i <= 24 && v < 0);
          expect(now, "[aspect: passed] [needs: G25 G39] the computer rolled and passed without moving its piece").not.toBe(spot.black);
          // Told by the setting it broke on (the operator: name the spot): run
          // 1794900428's easy chooser picked at random among sequences that
          // used either number (about half its turns), while medium and hard
          // preferred the bigger die; told without the setting three rounds
          // running, its model kept tuning the paths that already obeyed.
          const played = now - spot.black;
          const level = engineOffersSmaller && seenClause
            ? {
                easy: `[aspect: easylist] [seen: ${seenClause}]`,
                medium: `[aspect: mediumlist] [seen: ${seenClause}]`,
                hard: `[aspect: hardlist] [seen: ${seenClause}]`,
              }[difficulty]
            : { easy: "[aspect: easy]", medium: "[aspect: medium]", hard: "[aspect: hard]" }[difficulty];
          expect(played, `${level} [needs: G39] the computer played the ${played} when only the ${spot.higher} could be used, on ${difficulty}`).toBe(
            spot.higher,
          );
        }
      }
    }
  });
});
