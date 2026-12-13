import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, describePosition, emptyPoints, getState, makeState, seedRolled, startServer, stopServer, toPlay } from "../lib/harness.ts";
import * as golden from "../fixtures/golden-game.ts";

type Move = { from: number; to: number; die: number };

// WHY THIS FILE: the server phase used to play one ordinary move and one hit
// and take every other kind on trust. Run 1797111700's server listed the way in
// off the bar and refused it every time (`if (!from)`, and BAR is 0); only the
// whole-game check met it, and said the game "stops partway". So every kind of
// move a player makes through the server is played here from the server's own
// list, judged by the reference engine, and taken back.

/** A move as a told line names it: 0 is the bar and 25 is off, never points. */
function moveText(m: Move): string {
  const from = m.from === golden.BAR ? "bar" : String(m.from);
  const to = m.to === golden.OFF ? "off" : String(m.to);
  return `${from} to ${to} with the ${m.die}`;
}

/** The points, the bar and the tray of a server answer, copied. */
function boardOf(state: any): golden.Board {
  return { points: [...state.points], bar: { ...state.bar }, off: { ...state.off } };
}

const key = (b: golden.Board): string =>
  JSON.stringify([b.points, b.bar.white, b.bar.black, b.off.white, b.off.black]);
const inWords = (b: golden.Board): string => describePosition(b).replace(/; dice left none$/, "");

/** A start of turn for white: 15 checkers a side, the dice queued and rolled. */
async function rolledTurn(
  white: Record<number, number>,
  black: Record<number, number>,
  onBar: number,
  off: { white: number; black: number },
  dice: number[],
) {
  const points = emptyPoints();
  for (const [at, n] of Object.entries(white)) points[Number(at)] = n;
  for (const [at, n] of Object.entries(black)) points[Number(at)] = -n;
  await seedRolled(makeState({ points, bar: { white: onBar, black: 0 }, off }), dice);
  const rolled = await getState();
  const before = boardOf(rolled);
  return { rolled, before, scene: `with ${inWords(before)}, and ${toPlay("white", dice)}` };
}
type Turn = Awaited<ReturnType<typeof rolledTurn>>;

/**
 * Plays one listed move and judges it: the board the reference makes of that
 * move, and its number used. The fault comes first in the message and the
 * position last, because a long message is cut at its end.
 */
async function playsIt({ rolled, before, scene }: Turn, move: Move): Promise<void> {
  const after = await api("/api/move", { from: move.from, to: move.to, die: move.die });
  const want = golden.cloneBoard(before);
  golden.applyMove(want, "white", move);
  const said = typeof after.message === "string" && after.message !== "" ? `, answering "${after.message}"` : "";
  const came =
    key(boardOf(after)) === key(before)
      ? `leaves the board as it was when they send it${said}`
      : `makes a different board of it: ${inWords(boardOf(after))}`;
  expect(key(boardOf(after)), `your server lists ${moveText(move)} as a legal move and ${came} — ${scene}`).toBe(key(want));
  expect(
    (after.remainingDice as number[]).length,
    `your server plays ${moveText(move)} and doesn't use up the ${move.die} — ${scene}`,
  ).toBe((rolled.remainingDice as number[]).length - 1);
}

/** Plays one listed move, takes it back, and wants the board it started from. */
async function takesItBack({ before, scene }: Turn, move: Move): Promise<void> {
  await api("/api/move", { from: move.from, to: move.to, die: move.die });
  const undone = boardOf(await api("/api/undo", {}));
  expect(
    key(undone),
    `[aspect: undo] after ${moveText(move)} is played and undone, your server's board reads ${inWords(undone)} — it started ${scene}`,
  ).toBe(key(before));
}

describe("Backgammon backend server move kinds", () => {
  let server: Awaited<ReturnType<typeof startServer>>;

  // A FRESH SERVER FOR EVERY CHECK: what a build carries between games — the
  // score, finished games, its move history — never leaks into the next check.
  beforeEach(async () => {
    server = await startServer({ debug: true });
  });

  afterEach(async () => {
    await stopServer(server);
  });

  // One checker hit on the way round: both entries, 22 and 20, are open.
  const hitOnce = () => rolledTurn({ 13: 5, 8: 4, 6: 5 }, { 12: 5, 17: 5, 19: 5 }, 1, { white: 0, black: 0 }, [3, 5]);
  const entryOf = (turn: Turn): Move => {
    const entry = ((turn.rolled.legalMoves ?? []) as Move[]).find((m) => m.from === golden.BAR);
    expect(entry, `[needs: G06] your server lists no way in for the checker on the bar — ${turn.scene}`).toBeTruthy();
    return entry!;
  };

  it("[G51] REQ-BAR — bar entry over the API", async () => {
    const turn = await hitOnce();
    await playsIt(turn, entryOf(turn));
  });

  it("[G51] REQ-UNDO — bar entry taken back", async () => {
    const turn = await hitOnce();
    await takesItBack(turn, entryOf(turn));
  });

  // Late in a race: white has a checker on each number rolled.
  const exactRace = () => rolledTurn({ 1: 2, 2: 2, 3: 3 }, { 22: 3, 23: 3, 24: 2 }, 0, { white: 8, black: 7 }, [3, 1]);
  // Later still: nothing sits further back than 2, so a 5 takes one off.
  const biggerRace = () => rolledTurn({ 1: 2, 2: 3 }, { 22: 3, 23: 3, 24: 2 }, 0, { white: 10, black: 7 }, [5, 4]);
  const bearOffOf = (turn: Turn, which: (m: Move) => boolean): Move => {
    const off = ((turn.rolled.legalMoves ?? []) as Move[]).find((m) => m.to === golden.OFF && which(m));
    expect(off, `[needs: G08] your server lists no way off the board — ${turn.scene}`).toBeTruthy();
    return off!;
  };

  it("[G52] REQ-BEAROFF — bear-offs over the API", async () => {
    const exact = await exactRace();
    await playsIt(exact, bearOffOf(exact, (m) => m.die === m.from));
    const bigger = await biggerRace();
    await playsIt(bigger, bearOffOf(bigger, (m) => m.die > m.from));
  });

  it("[G52] REQ-UNDO — bear-off taken back", async () => {
    const turn = await exactRace();
    await takesItBack(turn, bearOffOf(turn, () => true));
  });
});
