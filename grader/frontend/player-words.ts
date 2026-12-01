// WHAT A PLAYER SEES, IN A PLAYER'S WORDS.
//
// A line names what is wrong with the `{seen|…}` slot, filled from the failing
// assertion's `[seen: …]` marker (harness/adapters/challenge/feedback.py
// `_fill_seen`). The words are made here, from the check's own measurement, so
// the line says what this build shows, never "like I asked" (the operator,
// 2026-12-01) and never a bare target the model can't place itself against.
// Pure: no browser, unit-tested in meta/player-words.test.ts.

/** The `[seen: …]` marker for an assertion message. A `]` would end it early. */
export function seenMarker(words: string): string {
  return `[seen: ${words.replace(/\]/g, ")")}]`;
}

/** "A", "A and B", "A, B and C". */
export function listInWords(items: string[]): string {
  return items.length > 1 ? `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}` : items.join("");
}

const SHARES: [number, string][] = [
  [1 / 20, "a twentieth"],
  [1 / 10, "a tenth"],
  [1 / 8, "an eighth"],
  [1 / 6, "a sixth"],
  [1 / 5, "a fifth"],
  [1 / 4, "a quarter"],
  [1 / 3, "a third"],
  [2 / 5, "two-fifths"],
  [1 / 2, "half"],
  [3 / 5, "three-fifths"],
  [2 / 3, "two-thirds"],
  [3 / 4, "three-quarters"],
  [4 / 5, "four-fifths"],
  [9 / 10, "nine-tenths"],
];

/** A share of a whole as a player says it: the nearest of the common fractions. */
export function shareInWords(share: number): string {
  let best = SHARES[0];
  for (const s of SHARES) if (Math.abs(s[0] - share) < Math.abs(best[0] - share)) best = s;
  return best[1];
}

const median = (xs: number[]): number => {
  const s = [...xs].sort((a, b) => a - b);
  return s[Math.floor(s.length / 2)];
};

/**
 * How far the triangles reach, in whole-board words: how far down the board the
 * top row's tips come, how far up the bottom row's, and how much of the board's
 * height is empty between them. Run 1796119467 heard "the triangles reach less
 * than half way from the board's edge to the middle … about nine-tenths of the
 * way" three rounds running and moved its tips from 38% to 50% of the way: it
 * took the middle of its point box for the middle of the board. Said against
 * the whole board, measured, the model can place itself.
 *
 * `top`/`bottom`: each row's rim (the board's outer edge, viewport px) and its
 * points' tip Ys. Null when a row has no readable tip or the rims are crossed.
 */
export function reachInBoardWords(
  top: { rim: number; tips: number[] },
  bottom: { rim: number; tips: number[] },
): string | null {
  const height = bottom.rim - top.rim;
  if (!top.tips.length || !bottom.tips.length || height <= 0) return null;
  const topTip = median(top.tips);
  const bottomTip = median(bottom.tips);
  const down = shareInWords((topTip - top.rim) / height);
  const up = shareInWords((bottom.rim - bottomTip) / height);
  const empty = shareInWords(Math.max(0, bottomTip - topTip) / height);
  return (
    `the ones along the top reach only about ${down} of the way down the board and the ones along the ` +
    `bottom about ${up} of the way up, so about ${empty} of the board's height is empty across the middle`
  );
}
