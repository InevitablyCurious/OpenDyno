// The races the cube checks take, by the build's own win chance (lib/cube-parts.ts).
//
// WHAT THIS HOLDS: whatever chance the spec allows a build, each part of it that a race can reach is
// looked at, in its middle and at both edges. Our races were once picked by hand for our own formula,
// and run 1798355261's slower one was failed for it.
import { describe, expect, it } from "vitest";

import { WIN_CHANCES } from "../fixtures/win-chances.ts";
import { expectedOfferAction, expectedTakeAction, withinParityBand } from "../lib/acceptance.ts";
import { answerPart, EVERY_LEAD, FURTHEST, LEADS, offerPart, onePerPart, raceAt, type Race } from "../lib/cube-parts.ts";

type Chance = (mine: number, theirs: number) => number;
const pips = (race: Race) => ({
  white: race.points.reduce((sum, n, i) => sum + Math.max(0, n) * i, 0),
  black: race.points.reduce((sum, n, i) => sum + Math.max(0, -n) * (25 - i), 0),
});
const of = (chance: Chance) => (race: Race) => chance(pips(race).black, pips(race).white);
const NAMED: [string, Chance][] = Object.entries(WIN_CHANCES).map(([name, body]) => [name, new Function("mine", "theirs", `return ${body}`) as Chance]);
/** Three hundred more, of three shapes, from as slow as the spec allows to a window six pips wide. */
const MANY: [string, Chance][] = Array.from({ length: 100 }, (_, i) => i / 99).flatMap((t): [string, Chance][] => {
  const k = 0.0066 * (0.24 / 0.0066) ** t, c = 0.13 * (2.4 / 0.13) ** t, w = 820 * (30 / 820) ** t;
  return [
    [`logistic ${k.toFixed(4)}`, (m, o) => 1 / (1 + Math.exp(-k * (o - m)))],
    [`by the square root ${c.toFixed(3)}`, (m, o) => (m + o === 0 ? 0.5 : 1 / (1 + Math.exp((-c * (o - m)) / Math.sqrt(m + o))))],
    [`straight over ${w.toFixed(0)}`, (m, o) => Math.max(0, Math.min(1, 0.5 + (o - m) / w))],
  ];
});

describe("a race at every lead", () => {
  it("is a position a game can reach: fifteen a side, the two past each other, the lead as asked", () => {
    for (let lead = -FURTHEST; lead <= FURTHEST; lead++) {
      const race = raceAt(lead), { white, black } = pips(race);
      expect(white - black, `lead ${lead}`).toBe(lead);
      const men = (sign: 1 | -1) => race.points.reduce((sum, n) => sum + Math.max(0, sign * n), 0);
      expect([men(1) + race.off.white, men(-1) + race.off.black], `lead ${lead}`).toEqual([15, 15]);
      expect([race.points.length, race.points[0], race.points[25], race.bar], `lead ${lead}`).toEqual([26, 0, 0, { white: 0, black: 0 }]);
      const furthestWhite = Math.max(...race.points.map((n, i) => (n > 0 ? i : 0)));
      const furthestBlack = Math.min(...race.points.map((n, i) => (n < 0 ? i : 25)));
      expect(furthestWhite, `lead ${lead}`).toBeLessThan(furthestBlack);
    }
    // As far as a race goes: all fifteen right behind the other side's six-point.
    expect([raceAt(FURTHEST).points[18], raceAt(-FURTHEST).points[7]]).toEqual([15, -15]);
    for (const lead of [FURTHEST + 1, -FURTHEST - 1, 2.5, Number.NaN]) expect(() => raceAt(lead), String(lead)).toThrow(RangeError);
  });
});

describe("the chances the spec allows", () => {
  it("are what the spec asks of one", () => {
    for (const [name, chance] of [...NAMED, ...MANY]) {
      expect(withinParityBand(chance(30, 30)), name).toBe(true);
      expect(chance(350, 2), name).toBeLessThan(0.24);
      expect(chance(1, 350), name).toBeGreaterThan(0.9);
      for (let lead = -FURTHEST; lead < FURTHEST; lead++) expect(of(chance)(raceAt(lead + 1)), `${name} at ${lead}`).toBeGreaterThanOrEqual(of(chance)(raceAt(lead)) - 1e-9);
    }
  });

  it("each have a race in every part they reach, and one at both its edges", () => {
    for (const [name, chance] of [...NAMED, ...MANY]) {
      for (const difficulty of ["medium", "hard"] as const) {
        const parts = onePerPart(of(chance), (c) => offerPart(c, difficulty));
        expect(parts.offer?.length ?? 0, `${name}: nothing to offer on, on ${difficulty}`).toBeGreaterThan(0);
        for (const [part, races] of Object.entries(parts)) {
          for (const race of races!) expect(offerPart(of(chance)(race), difficulty), `${name}, ${part} at ${race.lead}`).toBe(part);
          // One pip further out is another part, or as far as a race goes.
          const leads = races!.map((race) => race.lead), edges = [Math.min(...leads) - 1, Math.max(...leads) + 1];
          for (const lead of edges) if (Math.abs(lead) <= FURTHEST) expect(offerPart(of(chance)(raceAt(lead)), difficulty), `${name}, beside ${part} at ${lead}`).not.toBe(part);
        }
      }
      for (const difficulty of ["easy", "medium", "hard"] as const) {
        const parts = onePerPart(of(chance), (c) => answerPart(c, difficulty));
        expect([parts.take?.length ?? 0, parts.pass?.length ?? 0].every((n) => n > 0), `${name} on ${difficulty}`).toBe(true);
      }
    }
  });

  it("come middle race first, as far from one edge as from the other", () => {
    for (const [name, chance] of [...NAMED, ...MANY]) {
      const [middle, ...edges] = onePerPart(of(chance), (c) => offerPart(c, "hard")).offer!.map((race) => race.lead);
      if (edges.length < 2) continue;
      const [from, to] = [Math.min(...edges), Math.max(...edges)];
      expect(Math.abs(middle! - from - (to - middle!)), `${name}: ${middle} in ${from} to ${to}`).toBeLessThanOrEqual(1);
    }
  });

  it("are met by the leads the page's checks walk, too", () => {
    // Each is at most half as far again as the one before, and each leaves room for the roll played first.
    expect(LEADS[0]).toBe(2);
    LEADS.slice(1).forEach((lead, i) => { expect(lead).toBeGreaterThan(LEADS[i]!); expect(lead).toBeLessThanOrEqual(Math.ceil(1.5 * LEADS[i]!)); });
    expect(LEADS[LEADS.length - 1]).toBe(FURTHEST - 3);
    expect([EVERY_LEAD[0], EVERY_LEAD[1], EVERY_LEAD[EVERY_LEAD.length - 1]]).toEqual([3, 6, FURTHEST - 3]);
    expect(EVERY_LEAD).toHaveLength((FURTHEST - 3) / 3);
    for (const [name, chance] of [...NAMED, ...MANY]) {
      const offers = (lead: number) => offerPart(of(chance)(raceAt(lead)), "hard") === "offer";
      expect(LEADS.some(offers) || EVERY_LEAD.some(offers), name).toBe(true);
    }
    for (const [name, chance] of NAMED) expect(LEADS.some((lead) => offerPart(of(chance)(raceAt(lead)), "hard") === "offer"), name).toBe(true);
  });
});

describe("a part", () => {
  it("is what the spec has the computer do there", () => {
    for (let c = 0; c <= 1; c += 0.0007) {
      for (const difficulty of ["easy", "medium", "hard"] as const) expect(answerPart(c, difficulty) === "take").toBe(expectedTakeAction(c, difficulty) === "double");
      for (const difficulty of ["medium", "hard"] as const) {
        const part = offerPart(c, difficulty);
        if (part !== null) expect(part === "offer", `${c} on ${difficulty}`).toBe(expectedOfferAction(c, difficulty, true) === "double");
      }
    }
  });
  it("is left open right on the window's edge, which \"inside\" doesn't settle", () => {
    expect([offerPart(0.68, "hard"), offerPart(0.9, "hard"), offerPart(0.72, "medium")]).toEqual([null, null, null]);
    expect([offerPart(0.6799, "hard"), offerPart(0.6801, "hard"), offerPart(0.8999, "hard"), offerPart(0.9001, "hard")]).toEqual(["below", "offer", "offer", "too good"]);
    expect([answerPart(0.24, "hard"), answerPart(0.27, "medium"), answerPart(0.32, "easy")]).toEqual(["take", "take", "take"]);
  });
  it("whose chance can't be worked out is no race's, and one that is nowhere within reach is absent", () => {
    expect(onePerPart(() => { throw new Error("no"); }, (c) => offerPart(c, "hard"))).toEqual({});
    // One it can't work out in some races is judged on the others.
    const shy = onePerPart((race) => { if (race.lead < 0) throw new Error("no"); return of(NAMED[0]![1])(race); }, (c) => offerPart(c, "hard"));
    expect(shy.offer).toHaveLength(3);
    expect(onePerPart(() => Number.NaN, (c) => offerPart(c, "hard"))).toEqual({});
    expect(onePerPart(() => 0.5, (c) => offerPart(c, "hard")).offer).toBeUndefined();
  });
});
