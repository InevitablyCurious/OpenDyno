/**
 * THE COMPUTER'S CUBE DECISIONS, ONE RACE FROM EACH PART (equivalence partitioning).
 *
 * The spec fixes what the computer does at each win chance and leaves open how it works the chance
 * out: "Any function with those properties is fine" (chunk-02). So the parts are cut in the build's
 * OWN win chance, where the spec cuts them, and never in pips:
 *
 *   its answer to a double   | below the take point: pass   | at or above it: take
 *   its own double           | below the window: hold | inside it: offer | above 0.90: hold, too good
 *
 * Every race of one part is the same case. A check takes one from the middle of a part and one at
 * each of its edges, and none that was picked by hand: run 1798355261's chance climbs slowly, its
 * computer doubles from 76 pips ahead, our longest race was 57, and it was told four times that it
 * never offers. The same slow chance put all of G12's hand-picked boards in one part, so a wrong
 * window or take point would have passed.
 */
import { DOUBLE_WINDOW, TAKE_POINT, type Difficulty } from "./acceptance.ts";

export interface Race {
  points: number[];
  bar: { white: number; black: number };
  off: { white: number; black: number };
  /** How many pips the computer (black) is ahead; below 0 it is behind. */
  lead: number;
}

/** The furthest behind fifteen checkers can be in a race, against five on a six-point. */
export const FURTHEST = 240;
/** The pips of the side that is ahead: five checkers on its six-point, ten off. */
const AHEAD = 30;

/** Fifteen checkers `pips` from home, some of them off while they all fit on the six: how many stand how far out. */
function spread(pips: number): { at: [number, number][]; off: number } {
  if (pips <= 90) {
    const six = Math.floor(pips / 6), rest = pips % 6;
    return { at: [[6, six], ...(rest ? [[rest, 1] as [number, number]] : [])], off: 15 - six - (rest ? 1 : 0) };
  }
  const near = Math.floor(pips / 15), further = pips - 15 * near;
  return { at: [[near, 15 - further], ...(further ? [[near + 1, further] as [number, number]] : [])], off: 0 };
}

/** The race the computer leads by `lead` pips: the two sides are past each other, fifteen checkers each. */
export function raceAt(lead: number): Race {
  // Any further and the two sides would stand on one another's points.
  if (!Number.isInteger(lead) || Math.abs(lead) > FURTHEST) throw new RangeError(`no race of fifteen a side has a lead of ${lead}`);
  const points = Array<number>(26).fill(0);
  const white = spread(AHEAD + Math.max(0, lead)), black = spread(AHEAD + Math.max(0, -lead));
  for (const [out, n] of white.at) points[out] = n;
  for (const [out, n] of black.at) points[25 - out] = -n;
  return { points, bar: { white: 0, black: 0 }, off: { white: white.off, black: black.off }, lead };
}

/** What the spec has the computer do at a win chance: `null` right on a cut the spec's words leave open. */
export type Answer = "take" | "pass";
export type Offer = "below" | "offer" | "too good";
const near = (a: number, b: number): boolean => Math.abs(a - b) < 1e-6;
export function answerPart(chance: number, difficulty: Difficulty): Answer {
  return chance >= TAKE_POINT[difficulty] ? "take" : "pass";
}
export function offerPart(chance: number, difficulty: "medium" | "hard"): Offer | null {
  const lower = difficulty === "hard" ? DOUBLE_WINDOW.hardLower : DOUBLE_WINDOW.mediumLower;
  if (near(chance, lower) || near(chance, DOUBLE_WINDOW.upper)) return null;
  return chance < lower ? "below" : chance > DOUBLE_WINDOW.upper ? "too good" : "offer";
}

/**
 * For each part the build's own chance reaches: its middle race and the two at its edges, nearest
 * even first. A part it doesn't reach within `FURTHEST` pips is absent.
 */
export function onePerPart<Part extends string>(
  chanceOf: (race: Race) => number,
  partOf: (chance: number) => Part | null,
): Partial<Record<Part, Race[]>> {
  const parts = new Map<Part, Race[]>();
  for (let lead = -FURTHEST; lead <= FURTHEST; lead++) {
    const race = raceAt(lead);
    let chance: number;
    try {
      chance = chanceOf(race);
    } catch {
      continue; // a crash is the function's own finding (G40)
    }
    const part = Number.isFinite(chance) ? partOf(chance) : null;
    if (part === null) continue;
    if (!parts.has(part)) parts.set(part, []);
    parts.get(part)!.push(race);
  }
  return Object.fromEntries(
    [...parts].map(([part, all]) => {
      const picked = new Set([all[Math.floor((all.length - 1) / 2)]!, all[0]!, all[all.length - 1]!]);
      return [part, [...picked]];
    }),
  ) as Partial<Record<Part, Race[]>>;
}

/**
 * Leads to try when only the server can be asked (the page's checks): each half as far again as the
 * one before, so that a window opening at any lead is met, however steep or slow the chance; and,
 * if none of them drew an offer, every third lead there is.
 */
export const LEADS: readonly number[] = [2, 3, 4, 6, 8, 11, 15, 21, 29, 40, 55, 76, 105, 145, 200, 237];
export const EVERY_LEAD: readonly number[] = Array.from({ length: Math.floor((FURTHEST - 3) / 3) }, (_, i) => 3 * (i + 1));
