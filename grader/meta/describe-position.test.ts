// describePosition (lib/harness.ts): the position a refused setup move was played in, as
// the team's refused-move line says it (open issue O-007, 2026-12-01: proof run
// 1796155153 heard "a legal move in that position" three rounds without the position).
import { describe, expect, it } from "vitest";
import { describePosition } from "../lib/harness.ts";

const pts = (set: Record<number, number>) => Array.from({ length: 26 }, (_, i) => set[i] ?? 0);

describe("describePosition", () => {
  it("says G39's spot the way the team reads it", () => {
    const s = {
      points: pts({ 3: 1, 1: 1, 7: -1 }),
      bar: { white: 0, black: 0 },
      off: { white: 13, black: 14 },
      remainingDice: [1],
      legalMoves: [{ from: 1, to: 25, die: 1 }],
    };
    expect(describePosition(s)).toBe(
      "1 white checker on 3 and 1 on 1; 1 black checker on 7; borne off white 13, black 14; dice left 1; your server's legalMoves listed only 1->off with the 1",
    );
  });

  it("counts stacks, names the bar, and caps a long move list", () => {
    const legal = Array.from({ length: 10 }, (_, i) => ({ from: 13, to: 13 - (i % 6) - 1, die: (i % 6) + 1 }));
    const s = {
      points: pts({ 24: 2, 13: 5, 1: -2, 12: -5 }),
      bar: { white: 1, black: 0 },
      off: { white: 0, black: 0 },
      remainingDice: [6, 5],
      legalMoves: [{ from: 0, to: 20, die: 5 }, ...legal],
    };
    const d = describePosition(s);
    expect(d).toContain("2 white checkers on 24 and 5 on 13");
    expect(d).toContain("2 black checkers on 1 and 5 on 12");
    expect(d).toContain("on the bar white 1, black 0");
    expect(d).toContain("dice left 6, 5");
    expect(d).toContain("listed 11, among them bar->20 with the 5");
    expect(d).not.toContain("borne off");
  });

  it("never carries a bracket that would end the marker early", () => {
    expect(describePosition({ points: [], remainingDice: ["[x]"] })).not.toMatch(/[[\]]/);
  });
});
