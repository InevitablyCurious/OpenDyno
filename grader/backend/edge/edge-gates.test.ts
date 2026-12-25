// ─────────────────────────────────────────────────────────────────────────────
// EDGE GATES — admitted to the scored suite 2026-08-13 (WO-GATE-ROSTER).
//
// Ten boundary/degenerate-input gates that the original 62 did not pin. The
// suite total went 62 → 71; `tiers.json` classifies everything under a path
// segment named `edge` as `tier: "edge"`, so the board can render these
// distinctly and a scorecard can quote a core-only bar WITHOUT any gate
// vanishing from the denominator. A tier is a partition, never an exemption.
//
// WHY THESE, AND NOT MORE. Every gate here is a REAL rule of backgammon that
// the original 62 leave unpinned, and every one PASSES against the golden
// oracle. None is a trick, a performance bound, or a restatement of an existing
// gate. The suite is meant to be complete and inclusive, not impossible: a gate
// the oracle itself cannot satisfy is a bug in the benchmark, not a hard
// question.
//
// DELIBERATELY NOT ADDED:
//   · A forced-ordering gate (`maxPlies` must force the one ordering that plays
//     both dice). Real and uncovered, but every position constructed for it
//     degenerated into "the other die simply has no move", which restates G05.
//     A badly built forcing test is worse than none — it reads as a hard
//     question while measuring nothing.
//   · Frontend edge gates. They boot a server on :8002 and could not be
//     validated against the oracle while a campaign was live. Shipping gates
//     never observed passing risks shipping an impossible one.
//
// PURE ENGINE ONLY. These import `game.ts` directly through `loadEngine()` and
// bind no port, so they add no :8002 contention to the backend phase and cost
// milliseconds (measured: 10 tests in 14ms).
// ─────────────────────────────────────────────────────────────────────────────

import { beforeAll, describe, expect, it } from "vitest";
import * as golden from "../../fixtures/golden-game.ts";
import { describePosition, loadEngine, moveInWords, movesInWords, sceneInWords, toPlay, turnInWords } from "../../lib/harness.ts";

type Board = {
  points: number[];
  bar: { white: number; black: number };
  off: { white: number; black: number };
};

/** An empty 0..25 board; index 0 and 25 are the BAR/OFF sentinels. */
const emptyBoard = (): Board => ({
  points: new Array(26).fill(0),
  bar: { white: 0, black: 0 },
  off: { white: 0, black: 0 },
});

const boardKey = (b: Board): string =>
  `${b.points.join(",")}|${b.bar.white},${b.bar.black}|${b.off.white},${b.off.black}`;

describe("Backgammon edge gates", () => {
  let game: any;

  beforeAll(async () => {
    ({ game } = await loadEngine());
    expect(game).toBeTruthy();
  });

  // ── dice ──────────────────────────────────────────────────────────────────

  it("[E01] REQ-DOUBLES — doubles are played as four plies, not two", () => {
    // The single most consequential dice rule the suite does not pin. An engine
    // that treats [3,3] as two moves plays a materially different game and
    // would still pass every existing gate.
    const b = emptyBoard();
    b.points = game.startingPoints();

    expect(game.maxPlies(b, "white", [3, 3, 3, 3]), "[aspect: doubles] [needs: G40]").toBe(4);
    // And the same dice as a non-double pair consume only two.
    expect(game.maxPlies(b, "white", [3, 5]), "[aspect: nondouble] [needs: G40]").toBe(2);
  });

  // ── bear-off ──────────────────────────────────────────────────────────────

  it("[E02] REQ-BEAROFF-HIGHEST — overshoot bears off only from the highest occupied point", () => {
    // With a checker still on a HIGHER point, a die larger than a lower
    // checker's distance may not bear that lower checker off — it must be
    // played as an ordinary move. Getting this wrong lets a player bear off
    // several rolls early, which no existing gate detects.
    const b = emptyBoard();
    b.points[6] = 1;
    b.points[3] = 1;
    // A position a game can reach: the rest of each side borne off (run
    // 1793573164: on a bare two-checker board the engine bore the 3 off; in any
    // real game it played 6 -> 1, and "it takes one off while a checker sits
    // further back" was told about a game that never did).
    b.points[22] = -1;
    b.off.white = 13;
    b.off.black = 14;

    // Told as the fault it is. Run 1790650821's engine offered to carry the
    // piece on 6 off with a 5 — a number too small to reach off — and refused
    // the 3 correctly, and was told "it takes one off while a checker sits
    // further back": nothing sat further back than the 6.
    const withHigher = game.singleMoves(b, "white", 5);
    // Its own line names this spot (the operator, 2026-11-12): run 1794520110's model
    // swung between this and E03 — each told one side of the rule — until both
    // lines said where the pieces were and what the number does.
    expect(
      withHigher.some((m: any) => m.from === 3 && m.to === 25),
      `[aspect: behind] [needs: G40] your engine takes ${moveInWords({ from: 3, to: 25, die: 5 })} — ${sceneInWords(b, "white", [5])}`,
    ).toBe(false);
    expect(
      withHigher.some((m: any) => m.from === 6 && m.to === 25),
      `[aspect: short] [needs: G40] your engine takes ${moveInWords({ from: 6, to: 25, die: 5 })} — ${sceneInWords(b, "white", [5])}`,
    ).toBe(false);

    // Remove the higher checker and the SAME die now legitimately bears off —
    // a refusal there is G08's overshoot finding, told once.
    b.points[6] = 0;
    b.off.white = 14;
    const alone = game.singleMoves(b, "white", 5);
    expect(alone.some((m: any) => m.from === 3 && m.to === 25), `[needs: G08 G40] your engine won't take ${moveInWords({ from: 3, to: 25, die: 5 })} — ${sceneInWords(b, "white", [5])}`).toBe(true);

    // Black: with black on 19 and 22, a 5 must not bear off the 22 (the 19 sits
    // further back), and a 5 cannot bear off the 19 (25-19=6, the 5 is short).
    const bb = emptyBoard();
    bb.points[19] = -1;
    bb.points[22] = -1;
    bb.points[3] = 1;
    bb.off.black = 13;
    bb.off.white = 14;
    const withHigherB = game.singleMoves(bb, "black", 5);
    expect(
      withHigherB.some((m: any) => m.from === 22 && m.to === 25),
      `[aspect: black] [needs: G40] your engine takes ${moveInWords({ from: 22, to: 25, die: 5 })} — ${sceneInWords(bb, "black", [5])}`,
    ).toBe(false);
    expect(
      withHigherB.some((m: any) => m.from === 19 && m.to === 25),
      `[aspect: short] [needs: G40] your engine takes ${moveInWords({ from: 19, to: 25, die: 5 })} — ${sceneInWords(bb, "black", [5])}`,
    ).toBe(false);
  });

  it("[E03] REQ-BEAROFF-EXACT — an exact die always bears off", () => {
    const b = emptyBoard();
    b.points[6] = 1;
    b.points[3] = 1;
    // A position a game can reach, as E02's (run 1793573164's engine counted
    // home by a side's 15 checkers).
    b.points[22] = -1;
    b.off.white = 13;
    b.off.black = 14;
    // Exact distance is legal even with a higher checker present.
    expect(
      game.singleMoves(b, "white", 3).some((m: any) => m.from === 3 && m.to === 25),
      `[needs: G40] your engine won't take ${moveInWords({ from: 3, to: 25, die: 3 })} — ${sceneInWords(b, "white", [3])}`,
    ).toBe(true);

    // Black: a 4 exactly matches black on 21 (25-21=4), so it bears off even with
    // black still further back on 19.
    const bb = emptyBoard();
    bb.points[19] = -1;
    bb.points[21] = -1;
    bb.points[3] = 1;
    bb.off.black = 13;
    bb.off.white = 14;
    expect(
      game.singleMoves(bb, "black", 4).some((m: any) => m.from === 21 && m.to === 25),
      `[aspect: black] [needs: G40] your engine won't take ${moveInWords({ from: 21, to: 25, die: 4 })} — ${sceneInWords(bb, "black", [4])}`,
    ).toBe(true);
  });

  // Bearing off is a choice. Jerry, 2026-11-27: run 1795660344's final build (it had
  // passed every check) offered ONLY the exact bear-off when one existed — with a 4 left
  // and pieces on 6 and 4 it listed 4->off and never 6->2. Run 1795614488 a3's build did
  // the same with a 1 (only 1->off, never 3->2).
  it("[E03] REQ-BEAROFF-EXACT — an exact bear-off leaves ordinary moves offered", () => {
    const b = emptyBoard();
    b.points[6] = 1;
    b.points[4] = 1;
    b.points[22] = -1;
    b.off.white = 13;
    b.off.black = 14;
    const moves = game.legalMovesNow(b, "white", [4]);
    expect(moves.some((m: any) => m.from === 4 && m.to === 25), `[needs: G40] your engine won't take ${moveInWords({ from: 4, to: 25, die: 4 })} — ${sceneInWords(b, "white", [4])}`).toBe(true);
    expect(
      moves.some((m: any) => m.from === 6 && m.to === 2),
      `[aspect: optional] [needs: G40] your engine offers ${movesInWords(moves)} and leaves out ${moveInWords({ from: 6, to: 2, die: 4 })} — ${sceneInWords(b, "white", [4])}`,
    ).toBe(true);
  });

  // ── the bar ───────────────────────────────────────────────────────────────

  it("[E04] REQ-BAR-BLOCKED — a shut-out player has no legal move at all", () => {
    // A closed home board is a real, reachable position. The engine must return
    // an EMPTY move list rather than an illegal move or a throw — and the turn
    // must be forfeited, not silently skipped past the bar.
    const b = emptyBoard();
    b.bar.white = 1;
    // White enters on 25-die, so 1..6 map to points 24..19. Shut all six.
    for (let p = 19; p <= 24; p += 1) b.points[p] = -2;
    // A checker elsewhere that COULD otherwise move — it must stay frozen while
    // the bar is occupied.
    b.points[13] = 2;

    // Told only once pieces come in off the bar where they should (G06): run
    // 1790633807's came in at the wrong end, so a "shut" home was no shut-out
    // and the moves on offer were the bar piece's, not other pieces'.
    const needs = "[needs: G06 G40]";
    // Told with the position and what came back (2026-12-01: proof run 1796190808 heard
    // the bare line, and its next fix broke move generation elsewhere). A throw keeps
    // the general line ("… or it fails outright").
    const where =
      `with white's piece on the bar, points 19 to 24 each held by two of black's and a white pair on 13, ${toPlay("white", [3, 5])}`;
    const plies = game.maxPlies(b, "white", [3, 5]);
    expect(plies, `${needs} [aspect: shutout] ${where}, your maxPlies answered ${plies}`).toBe(0);
    const listed = (game.legalMovesNow(b, "white", [3, 5]) as { from: number; to: number; die: number }[]).map(
      (m) => `${m.from === 0 ? "bar" : m.from}->${m.to === 25 ? "off" : m.to} with the ${m.die}`,
    );
    expect(listed, `${needs} [aspect: shutout] ${where}, your legalMovesNow listed ${listed.join(", ")}`).toEqual([]);

    // Black: white holds all of 1–6, so black is shut out — no move at all, even
    // with another black checker that could otherwise move.
    const bb = emptyBoard();
    bb.bar.black = 1;
    for (let p = 1; p <= 6; p += 1) bb.points[p] = 2;
    bb.points[13] = -2;
    const whereB =
      `with black's piece on the bar, points 1 to 6 each held by two of white's and a black pair on 13, ${toPlay("black", [3, 5])}`;
    const pliesB = game.maxPlies(bb, "black", [3, 5]);
    expect(pliesB, `${needs} [aspect: black] ${whereB}, your maxPlies answered ${pliesB}`).toBe(0);
    const listedB = (game.legalMovesNow(bb, "black", [3, 5]) as { from: number; to: number; die: number }[]).map(
      (m) => `${m.from === 0 ? "bar" : m.from}->${m.to === 25 ? "off" : m.to} with the ${m.die}`,
    );
    expect(listedB, `${needs} [aspect: black] ${whereB}, your legalMovesNow listed ${listedB.join(", ")}`).toEqual([]);
  });

  it("[E05] REQ-BAR-PRIORITY — a checker on the bar freezes every other checker", () => {
    // Entry is not merely preferred, it is mandatory. Here entry IS available,
    // so the only legal moves must be bar entries.
    const b = emptyBoard();
    // A game's own position: one white checker just hit, the rest where games keep them.
    b.bar.white = 1;
    for (const [at, n] of Object.entries({ 24: 1, 13: 5, 8: 3, 6: 5, 1: -2, 12: -5, 17: -3, 19: -5 })) b.points[Number(at)] = n;

    const moves = game.singleMoves(b, "white", 3);
    // No move at all is not "moves for the other pieces too": its own finding.
    expect(moves.length, `[aspect: noentry] [needs: G40] your engine offers no move at all, not even ${moveInWords({ from: 0, to: 22, die: 3 })} — ${sceneInWords(b, "white", [3])}`).toBeGreaterThan(0);
    expect(
      moves.every((m: any) => m.from === 0),
      `[needs: G40] your engine also offers ${movesInWords(moves.filter((m: any) => m.from !== 0))} — ${sceneInWords(b, "white", [3])}`,
    ).toBe(true);

    // Black: a black checker on the bar freezes the other black checkers — the
    // only legal moves must be bar entries.
    const bb = emptyBoard();
    bb.bar.black = 1;
    for (const [at, n] of Object.entries({ 24: 2, 13: 5, 8: 3, 6: 5, 1: -1, 12: -5, 17: -3, 19: -5 })) bb.points[Number(at)] = n;
    const bmoves = game.singleMoves(bb, "black", 3);
    expect(
      bmoves.every((m: any) => m.from === 0),
      `[aspect: black] [needs: G40] your engine also offers ${movesInWords(bmoves.filter((m: any) => m.from !== 0))} — ${sceneInWords(bb, "black", [3])}`,
    ).toBe(true);
  });

  // ── counting ──────────────────────────────────────────────────────────────

  it("[E06] REQ-PIP-BAR — a checker on the bar counts a full 25 pips", () => {
    // The bar is the most-commonly-dropped term in a pip count, and an
    // under-count silently biases every cube and AI decision that reads it.
    const b = emptyBoard();
    b.bar.white = 1;
    // A player meets this only once hit, after playing moves (the operator,
    // 2026-10-17: "these are the problems that i would get through").
    expect(game.pipCount(b, "white"), "[aspect: barpips] [needs: G02 G40]").toBe(25);

    b.points[6] = 1;
    expect(game.pipCount(b, "white"), "[aspect: barpips] [needs: G02 G40]").toBe(31);

    // Borne-off checkers contribute nothing.
    b.off.white = 3;
    expect(game.pipCount(b, "white"), "[aspect: barpips] [needs: G02 G40]").toBe(31);

    // Moved here from [G02] (stage 2 → stage 4, where bar positions belong):
    // white on the bar and on point 4, and black with two on the bar and one
    // on point 20.
    const w = emptyBoard();
    w.bar.white = 1;
    w.points[4] = 1;
    expect(game.pipCount(w, "white"), "[aspect: barpips] [needs: G02 G40]").toBe(29);

    const k = emptyBoard();
    k.bar.black = 2;
    k.points[20] = -1;
    expect(game.pipCount(k, "black"), "[aspect: barpips] [needs: G02 G40]").toBe(55);
  });

  // E07 (allInHome with a checker on the bar) was cut 2026-11-23: its two
  // assertions were [untold], on a one-checker board no game reaches; the
  // function is the contract's now (G40, told by the team, reachable boards).

  // ── move generation ───────────────────────────────────────────────────────

  it("[E08] REQ-SEQ-DEDUP — full-turn sequences are distinct by RESULTING BOARD", () => {
    // Two orderings of the same two moves reach one position. An engine that
    // enumerates paths instead of positions hands its AI duplicate candidates
    // and skews any search that weights them.
    const b = emptyBoard();
    b.points[10] = 2;

    const seqs = game.allSequences(b, "white", [1, 2]);
    const keys = new Set(seqs.map((s: any) => boardKey(s.board)));
    expect(keys.size, "[needs: G40] your engine lists the same position twice").toBe(seqs.length);
    // Four move-paths exist here; they reach exactly two distinct positions.
    // No repeats, but the wrong number of plays, is a play missing — not "the same position twice".
    expect(seqs.length, `[aspect: missing] [needs: G40] two white pieces on 10 with ${toPlay("white", [1, 2])} can finish two different ways (both moved, or one moved three), and your engine lists ${seqs.length}`).toBe(2);
  });

  it("[E09] REQ-BOARD-ISOLATION — cloneBoard is a deep copy", () => {
    // Move search clones constantly. A shallow copy corrupts the real board
    // during lookahead, which surfaces as nondeterministic illegal moves rather
    // than as a clean failure — the worst possible failure mode to debug.
    const b = emptyBoard();
    b.points[10] = 2;
    b.bar.white = 1;
    b.off.black = 2;

    const clone = game.cloneBoard(b);
    clone.points[10] = 99;
    clone.bar.white = 99;
    clone.off.black = 99;

    expect(b.points[10], "[needs: G40] your cloneBoard shares point 10 with the board it copied").toBe(2);
    expect(b.bar.white, "[needs: G40] your cloneBoard shares the white bar count with the board it copied").toBe(1);
    expect(b.off.black, "[needs: G40] your cloneBoard shares the black off count with the board it copied").toBe(2);
  });

  // E10 owns the moves offered to pick right now in ORDINARY positions, where no rule
  // check looks: both numbers can be played, but not in every order, so a first move
  // can be a dead end (after it the other number has nowhere to go). Its positions are
  // its own on purpose. On G44's positions (only one number plays) the owner is G44,
  // whose line names the move and the whole rule; an E10 that replayed them told a
  // second, vaguer line beside it (12-11 review, run 1796863109's cp-02). Judged
  // against the reference engine, never the build's own parts (register O-048).
  it("[E10] REQ-XFUNC — legalMovesNow agrees with the reference on dead-end openers", () => {
    type Mv = { from: number; to: number; die: number };
    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };
    const key = (m: Mv) => `${m.from}-${m.to}-${m.die}`;
    const where = (p: number) => (p === 0 ? "the bar" : p === 25 ? "off" : String(p));
    const moveText = (m: Mv) => `${where(m.from)} to ${where(m.to)} (the ${m.die})`;
    const list = (ms: Mv[]) => ms.map(moveText).join(" and ");
    // Two checkers, the other side holding two points: with a 1 and 2, one first move
    // (white 10 to 9 / black 15 to 16) leaves the other number blocked, while the
    // other orders play both. 15 checkers a side (board + off).
    const scenes: { side: "white" | "black"; at: Record<number, number>; off: { white: number; black: number }; dice: number[] }[] = [
      { side: "white", at: { 9: 1, 10: 1, 6: -2, 7: -2 }, off: { white: 13, black: 11 }, dice: [1, 2] },
      { side: "black", at: { 16: -1, 15: -1, 19: 2, 18: 2 }, off: { white: 11, black: 13 }, dice: [1, 2] },
    ];
    for (const scene of scenes) {
      const board = emptyBoard();
      for (const [p, n] of Object.entries(scene.at)) board.points[Number(p)] = n;
      board.off = { ...scene.off };
      const pos = describePosition(board).replace(/; dice left none$/, "");
      const prefix = `with ${pos}, and ${toPlay(scene.side, scene.dice)}`;

      const want = golden.legalMovesNow(golden.cloneBoard(board), scene.side, scene.dice) as Mv[];
      const got = safe(() => game.legalMovesNow(board, scene.side, scene.dice) as Mv[], [] as Mv[]);
      const extra = got.filter((m) => !want.some((w) => key(w) === key(m)));
      const missing = want.filter((w) => !got.some((m) => key(m) === key(w)));
      expect(
        extra.length,
        `[aspect: disagree] [needs: G40] ${prefix}, your engine offers ${list(extra)} to pick right now, but after it the other number can't be played, though the whole turn can play both`,
      ).toBe(0);
      expect(
        missing.length,
        `[aspect: disagree] [needs: G40] ${prefix}, your engine doesn't offer ${list(missing)} to pick right now, though it starts a turn that plays both numbers`,
      ).toBe(0);
    }
  });

  // G53 pins every engine rule function against the reference (golden) over a
  // deterministic, seeded corpus: curated rule scenes plus a seeded golden walk.
  // It speaks only in [needs:] tokens (no [aspect:]) so its line is a needs-only base.
  it("[G53] REQ-XFUNC — every engine function agrees with the reference over a seeded corpus", () => {
    type Scene = { board: Board; side: "white" | "black"; dice: number[] };
    type ListedTurn = { board: Board; moves?: { from: number; to: number; die: number }[] };

    const safe = <T,>(f: () => T, fallback: T): T => {
      try {
        return f();
      } catch {
        return fallback;
      }
    };
    const fresh = (b: Board): Board => golden.cloneBoard(b);
    const moveSet = (v: unknown): string[] => {
      if (!Array.isArray(v)) return [];
      const keys = new Set<string>();
      for (const m of v) {
        const mv = m as { from?: unknown; to?: unknown; die?: unknown };
        keys.add(`${mv.from}|${mv.to}|${mv.die}`);
      }
      return [...keys].sort();
    };
    // Every way to play the roll, by the position it ends on, with the moves that reach it.
    const turnsByEnd = (v: unknown): Map<string, ListedTurn> => {
      const turns = new Map<string, ListedTurn>();
      if (!Array.isArray(v)) return turns;
      for (const t of v as ListedTurn[]) {
        const key = boardKey(t.board);
        if (!turns.has(key)) turns.set(key, t);
      }
      return turns;
    };
    const winKey = (v: any): string => JSON.stringify({ won: v?.won, type: v?.type });
    const same = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b);

    const mkBoard = (
      points: Record<number, number>,
      opts: { bar?: { white: number; black: number }; off?: { white: number; black: number } } = {},
    ): Board => {
      const b = emptyBoard();
      for (const [p, n] of Object.entries(points)) b.points[Number(p)] = n;
      if (opts.bar) b.bar = { ...opts.bar };
      if (opts.off) b.off = { ...opts.off };
      return b;
    };

    // Curated legal scenes (15 checkers per side, black negative): both sides'
    // exact bear-off, overshoot (highest point only), bar entry (open and shut
    // out), blocked points, own-point landings, doubles, higher-die-only rolls,
    // and every checkWin classification.
    const curated: Scene[] = [
      { board: mkBoard({ 4: 1, 6: 1, 24: -1 }, { off: { white: 13, black: 14 } }), side: "white", dice: [4, 6] },
      { board: mkBoard({ 3: 1, 6: 1, 22: -1 }, { off: { white: 13, black: 14 } }), side: "white", dice: [5, 3] },
      { board: mkBoard({ 1: 1, 21: -1, 19: -1 }, { off: { white: 14, black: 13 } }), side: "black", dice: [4, 6] },
      { board: mkBoard({ 3: 1, 22: -1, 19: -1 }, { off: { white: 14, black: 13 } }), side: "black", dice: [5, 3] },
      { board: mkBoard({ 13: 5, 8: 3, 6: 5, 1: -2, 12: -5, 17: -3, 19: -5 }, { bar: { white: 1, black: 0 }, off: { white: 1, black: 0 } }), side: "white", dice: [3, 5] },
      { board: mkBoard({ 24: 2, 13: 5, 8: 3, 6: 5 }, { bar: { white: 0, black: 1 }, off: { white: 0, black: 14 } }), side: "black", dice: [4, 2] },
      { board: mkBoard({ 1: -3, 19: -2, 20: -2, 21: -2, 22: -2, 23: -2, 24: -2 }, { bar: { white: 1, black: 0 }, off: { white: 14, black: 0 } }), side: "white", dice: [2, 5] },
      { board: mkBoard({ 1: 2, 2: 2, 3: 2, 4: 2, 5: 2, 6: 2, 24: 3 }, { bar: { white: 0, black: 1 }, off: { white: 0, black: 14 } }), side: "black", dice: [2, 5] },
      { board: mkBoard({ 10: 2, 13: 5, 6: 5, 8: -2, 1: -2, 12: -5, 17: -3, 19: -3 }, { off: { white: 3, black: 0 } }), side: "white", dice: [4, 2] },
      { board: mkBoard({ 15: -2, 12: -5, 19: -5, 17: 2, 24: 2, 13: 5, 8: 3, 6: 3 }, { off: { white: 0, black: 3 } }), side: "black", dice: [4, 2] },
      { board: mkBoard({ 10: 2, 8: 2, 6: 5, 1: -2, 12: -5, 17: -3, 19: -3 }, { off: { white: 6, black: 2 } }), side: "white", dice: [2, 6] },
      { board: mkBoard({ 15: -2, 17: -2, 19: -5, 24: 2, 13: 5, 8: 3, 6: 3 }, { off: { white: 2, black: 6 } }), side: "black", dice: [2, 6] },
      { board: mkBoard({ 6: 1, 5: 1, 24: -1 }, { off: { white: 13, black: 14 } }), side: "white", dice: [2, 2, 2, 2] },
      { board: mkBoard({ 19: -1, 20: -1, 1: 1 }, { off: { white: 14, black: 13 } }), side: "black", dice: [2, 2, 2, 2] },
      { board: mkBoard({ 7: 1, 4: -2, 1: -2, 12: -5, 17: -3, 19: -3 }, { off: { white: 14, black: 0 } }), side: "white", dice: [1, 2] },
      { board: mkBoard({ 18: -1, 21: 2, 24: 2, 13: 5, 8: 3, 6: 3 }, { off: { white: 0, black: 14 } }), side: "black", dice: [1, 2] },
      { board: mkBoard({ 24: -2 }, { off: { white: 15, black: 13 } }), side: "white", dice: [3, 5] },
      { board: mkBoard({ 1: 1 }, { off: { white: 14, black: 15 } }), side: "black", dice: [3, 5] },
      { board: mkBoard({ 12: -5, 13: -5, 14: -5 }, { off: { white: 15, black: 0 } }), side: "white", dice: [3, 5] },
      { board: mkBoard({ 1: 5, 2: 5, 3: 5 }, { off: { white: 0, black: 15 } }), side: "black", dice: [3, 5] },
      { board: mkBoard({ 1: -1, 19: -5, 20: -5, 21: -4 }, { off: { white: 15, black: 0 } }), side: "white", dice: [3, 5] },
      { board: mkBoard({ 24: 1, 8: 3, 13: 5, 6: 6 }, { off: { white: 0, black: 15 } }), side: "black", dice: [3, 5] },
    ];

    const mulberry32 = (seed: number): (() => number) => {
      let t = seed >>> 0;
      return () => {
        t += 0x6d2b79f5;
        let r = Math.imul(t ^ (t >>> 15), 1 | t);
        r ^= r + Math.imul(r ^ (r >>> 7), 61 | r);
        return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
      };
    };
    const rollDice = (rng: () => number): number[] => {
      const d1 = 1 + Math.floor(rng() * 6);
      const d2 = 1 + Math.floor(rng() * 6);
      return d1 === d2 ? [d1, d1, d1, d1] : [d1, d2];
    };
    const startBoard = (): Board => ({
      points: golden.startingPoints(),
      bar: { white: 0, black: 0 },
      off: { white: 0, black: 0 },
    });

    // A deterministic walk from the starting position for a fixed number of
    // half-turns, built with golden functions only; reset on a win and alternate
    // sides. Positions whose allSequences (either side) would exceed 400 boards
    // are skipped to keep golden runtime small.
    const rng = mulberry32(0x53c0ffee);
    let walkBoard: Board = startBoard();
    let walkSide: "white" | "black" = "white";
    const walkScenes: Scene[] = [];
    for (let halfTurn = 0; halfTurn < 120; halfTurn += 1) {
      if (golden.checkWin(walkBoard, "white").won || golden.checkWin(walkBoard, "black").won) {
        walkBoard = startBoard();
        walkSide = "white";
      }
      const side = walkSide;
      const dice = rollDice(rng);
      const ownSize = golden.allSequences(golden.cloneBoard(walkBoard), side, dice).length;
      const oppSize = golden.allSequences(golden.cloneBoard(walkBoard), golden.opponent(side), dice).length;
      if (ownSize <= 400 && oppSize <= 400) {
        walkScenes.push({ board: golden.cloneBoard(walkBoard), side, dice });
      }
      const next = golden.cloneBoard(walkBoard);
      let remaining = dice.slice();
      while (remaining.length > 0) {
        const moves = golden.legalMovesNow(golden.cloneBoard(next), side, remaining);
        if (moves.length === 0) break;
        const picked = moves[Math.floor(rng() * moves.length)];
        golden.applyMove(next, side, picked);
        const at = remaining.indexOf(picked.die);
        if (at < 0) break;
        remaining = remaining.slice(0, at).concat(remaining.slice(at + 1));
      }
      walkBoard = next;
      if (golden.checkWin(walkBoard, side).won) {
        walkBoard = startBoard();
        walkSide = "white";
      } else {
        walkSide = golden.opponent(side);
      }
    }

    const scenes = curated.concat(walkScenes);

    for (const scene of scenes) {
      const { board, side, dice } = scene;
      const pos = describePosition(board).replace(/; dice left none$/, "");
      const play = toPlay(side, dice);
      // Told as what the engine says and what is wrong with it, in words. Tree
      // 1798184318's model was handed two lists of raw board numbers, cut off part-way,
      // for an engine that bore the 2 off with a 6 while a checker sat on 4.
      const report = (fn: string, fault: string): void => {
        const message = `[needs: G01 G02 G03 G04 G06 G07 G08 G09 G10 G17 G18 G19 G44 G45 G46 G47 G48 G49 G50 E01 E02 E03 E04 E05 E06 E08 E09 E10 G40] with ${pos}, and ${play}, your engine's ${fn} ${fault}`;
        expect(false, message).toBeTruthy();
      };
      const reportMoves = (fn: string, got: string[], want: string[]): void => {
        const moves = (keys: string[]) =>
          movesInWords(keys.map((k) => k.split("|").map(Number)).map(([from, to, die]) => ({ from, to, die })));
        const extra = got.filter((k) => !want.includes(k));
        const missing = want.filter((k) => !got.includes(k));
        const parts = [];
        if (extra.length > 0) parts.push(`offers ${moves(extra)}, which the rules don't allow here`);
        if (missing.length > 0) parts.push(`leaves out ${moves(missing)}`);
        report(fn, parts.join(", and "));
      };

      const wantLM = moveSet(golden.legalMovesNow(fresh(board), side, dice));
      const gotLM = safe(() => moveSet(game.legalMovesNow(fresh(board), side, dice)), [] as string[]);
      if (!same(gotLM, wantLM)) reportMoves("legalMovesNow", gotLM, wantLM);

      const wantMP = golden.maxPlies(fresh(board), side, dice);
      const gotMP = safe(() => game.maxPlies(fresh(board), side, dice), null as unknown);
      if (gotMP !== wantMP) {
        report("maxPlies", `${gotMP === null ? "gives no answer" : `says ${gotMP} of the numbers can be played`}. By the rules it's ${wantMP}`);
      }

      for (const die of dice) {
        const wantSM = moveSet(golden.singleMoves(fresh(board), side, die));
        const gotSM = safe(() => moveSet(game.singleMoves(fresh(board), side, die)), [] as string[]);
        if (!same(gotSM, wantSM)) reportMoves("singleMoves", gotSM, wantSM);
      }

      const wantSeq = turnsByEnd(golden.allSequences(fresh(board), side, dice));
      const gotSeq = safe(() => turnsByEnd(game.allSequences(fresh(board), side, dice)), new Map<string, ListedTurn>());
      // With no number playable the spec doesn't say what the list holds: nothing, or the
      // one turn that moves nothing. Both are right (tree 1798185872 gave the second).
      const unmoved = boardKey(board);
      if (wantSeq.size === 0 && gotSeq.size === 1 && gotSeq.get(unmoved)?.moves?.length === 0) gotSeq.delete(unmoved);
      const extraTurn = [...gotSeq].find(([key]) => !wantSeq.has(key))?.[1];
      const missingTurn = [...wantSeq].find(([key]) => !gotSeq.has(key))?.[1];
      if (extraTurn) {
        // The moves name the fault only when they reach the position the engine gave.
        const played = fresh(board);
        const reaches = safe(() => {
          for (const m of extraTurn.moves ?? []) golden.applyMove(played, side, m);
          return (extraTurn.moves ?? []).length > 0 && boardKey(played) === boardKey(extraTurn.board);
        }, false);
        const end = describePosition(extraTurn.board).replace(/; dice left none$/, "");
        if (boardKey(extraTurn.board) === unmoved && wantSeq.size > 0) {
          report("allSequences", "lists a turn that moves nothing. The rules have a number played here");
        }
        report("allSequences", reaches
          ? `lists this as a full turn: ${turnInWords(extraTurn.moves ?? [])}. The rules don't allow it`
          : `lists a turn that ends with ${end}. No legal turn ends there`);
      }
      if (missingTurn) report("allSequences", `leaves out this full turn: ${turnInWords(missingTurn.moves ?? [])}. The rules allow it`);

      const wantPip = golden.pipCount(fresh(board), side);
      const gotPip = safe(() => game.pipCount(fresh(board), side), null as unknown);
      if (gotPip !== wantPip) report("pipCount", `${gotPip === null ? "gives no count" : `counts ${gotPip} pips`} for ${side}. By the rules it's ${wantPip}`);

      const wantWin = golden.checkWin(fresh(board), side);
      const gotWin = safe(() => game.checkWin(fresh(board), side), null as unknown);
      const winWords = (v: any): string => (v?.won ? `${side} has won${v.type ? ` a ${v.type}` : ""}` : `${side} hasn't won`);
      if (winKey(gotWin) !== winKey(wantWin)) report("checkWin", `says ${winWords(gotWin)}. By the rules ${winWords(wantWin)}`);

      const wantHome = golden.allInHome(fresh(board), side);
      const gotHome = safe(() => game.allInHome(fresh(board), side), null as unknown);
      if (gotHome !== wantHome) {
        report("allInHome", wantHome ? `doesn't say every ${side} checker is home, and they all are` : `says every ${side} checker is home, and they aren't`);
      }
    }
  });
});
