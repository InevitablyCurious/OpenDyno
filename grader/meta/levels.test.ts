import { describe, expect, it } from "vitest";
import { AT_LEAST, duel, FEWEST_GAMES, LONGEST_MS, MOST_GAMES } from "../lib/levels.ts";

/** Games won with a true share of `p`, from dice seeded by `seed`. */
function luck(p: number, seed: number): (n: number) => boolean {
  let t = seed * 7919 + 1;
  return () => {
    t = (t + 0x6d2b79f5) | 0;
    let r = Math.imul(t ^ (t >>> 15), 1 | t);
    r ^= r + Math.imul(r ^ (r >>> 7), 61 | r);
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296 < p;
  };
}
const told = (p: number, runs: number) =>
  Array.from({ length: runs }, (_, seed) => duel(luck(p, seed), () => 0)).filter((d) => d.verdict === "not").length;

describe("the levels' duel", () => {
  // The parts are cut where the spec cuts them: at 55 in 100, with both edges.
  it("a level that keeps the number is never told, however the dice fall", () => {
    for (const p of [0.58, 0.6, 0.64, 0.8, 0.97, 1]) expect(told(p, 400), `true share ${p}`).toBe(0);
    expect(told(AT_LEAST, 400), "right on the number").toBeLessThanOrEqual(12);
  });
  it("a level that is no better than the other is found out", () => {
    for (const p of [0, 0.015, 0.18, 0.32, 0.45]) expect(told(p, 100), `true share ${p}`).toBe(100);
    expect(told(0.5, 200), "as strong as the other").toBeGreaterThanOrEqual(190);
  });
  it("says so early when it is plain, and stops at the most games when it isn't", () => {
    expect(duel(() => true, () => 0)).toEqual({ won: FEWEST_GAMES, games: FEWEST_GAMES, verdict: "stronger" });
    expect(duel(() => false, () => 0)).toEqual({ won: 0, games: FEWEST_GAMES, verdict: "not" });
    expect(duel((n) => (n * 37) % 100 < 54, () => 0)).toMatchObject({ games: MOST_GAMES, verdict: "unsure" });
  });
  it("a slow computer is judged on the games it got to, and never told on a few", () => {
    let clock = 0;
    const slow = duel(() => ((clock += LONGEST_MS / 60), false), () => clock);
    expect(slow).toMatchObject({ verdict: "unsure" });
    expect(slow.games).toBeLessThan(FEWEST_GAMES);
  });
  it("a game that never ends counts for neither", () => {
    expect(duel((n) => (n % 2 ? null : true), () => 0)).toMatchObject({ won: FEWEST_GAMES, games: FEWEST_GAMES });
    expect(duel(() => null, () => 0)).toEqual({ won: 0, games: 0, verdict: "unsure" });
  });
});
