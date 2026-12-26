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
  // One line: a label read off the page can hold a line break, and a marker is read from one line.
  return `[seen: ${words.replace(/\s+/g, " ").trim().replace(/\]/g, ")")}]`;
}

/** A click that should have moved a piece and didn't, from the check's own two points. */
export function clickedInWords(from: number, to: number): string {
  return seenMarker(`I picked up my piece on point ${from} and clicked point ${to}, and it never got there`);
}

type Men = {
  points?: number[];
  bar?: { white?: number };
  off?: { white?: number };
  legalMoves?: { from: number; to: number }[];
};

/** The move a click played by itself, when the player's pieces changed by exactly one move the
 * game had listed: "I clicked my piece on 12, and a piece went from 17 to 12". Null for anything
 * else: no change, or one the computer had a hand in (a piece it hit is on the bar). `clicked` is
 * the point clicked to pick a piece up, 0 for the bar. */
export function movedByItselfInWords(clicked: number, before: Men, after: Men): string | null {
  if (!before.points || !after.points) return null;
  const on = (n: number): boolean => n >= 1 && n <= 24;
  const mine = (s: Men): Map<string, number> =>
    new Map([
      ...(s.points ?? []).map((n, p): [string, number] => [`${p}`, Math.max(0, n)]).slice(1, 25),
      ["the bar", s.bar?.white ?? 0],
      ["the off tray", s.off?.white ?? 0],
    ]);
  const was = mine(before);
  const changed = [...mine(after)].map(([where, n]) => ({ where, by: n - (was.get(where) ?? 0) })).filter((c) => c.by !== 0);
  const move = (before.legalMoves ?? []).find((m) => {
    const from = on(m.from) ? `${m.from}` : "the bar", to = on(m.to) ? `${m.to}` : "the off tray";
    return changed.length === 2 && changed.some((c) => c.where === from && c.by === -1) && changed.some((c) => c.where === to && c.by === 1);
  });
  if (!move) return null;
  const at = clicked === 0 ? "my piece on the bar" : `my piece on ${clicked}`;
  return `I clicked ${at}, and a piece went from ${on(move.from) ? move.from : "the bar"} to ${on(move.to) ? move.to : "the off tray"}`;
}

/** What a page threw, for the `[threw: …]` marker: the error and where in the page's own code it came
 * from. Null for a request the check's own reload or close cut off: that is ours, not the page's. */
export function thrownInWords(error: { name?: string; message?: string; stack?: string }): string | null {
  const message = (error.message ?? "").replace(/\s+/g, " ").trim().replace(/\]/g, ")").slice(0, 160);
  if (!message || /failed to fetch|networkerror|load failed|aborted|target (page|closed)/i.test(message)) return null;
  const at = /\/([\w.-]+\.m?js):(\d+):\d+/.exec((error.stack ?? "").replace(message, ""));
  const name = error.name && !message.startsWith(error.name) ? `${error.name}: ` : "";
  return `${name}${message}${at ? ` (${at[1]}, line ${at[2]})` : ""}`;
}

/** Points that should show a piece of the player's and don't. */
export function noPieceInWords(points: number[]): string {
  return seenMarker(`there's none of mine on point ${listInWords(points.map(String))}`);
}

/** "A", "A and B", "A, B and C". */
export function listInWords(items: string[]): string {
  return items.length > 1 ? `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}` : items.join("");
}

/** The numbers a player has to play: "a 5 and a 3", "a 6". */
export function diceInWords(dice: number[]): string {
  return listInWords(dice.map((n) => `a ${n}`));
}

type Standing = {
  turn?: string;
  phase?: string;
  dice?: number[];
  remainingDice?: number[];
  turnOver?: boolean;
  doubleOfferedBy?: string | null;
};

/** Where a game that stopped is standing: whose go it is and what it is waiting for. */
export function standsInWords(s: Standing): string {
  if (s.phase === "doubleOffered") {
    return s.doubleOfferedBy === "white"
      ? "my double was still waiting for the computer's answer"
      : "the computer's double was still waiting for my answer";
  }
  const left = s.remainingDice ?? [];
  if (s.turn === "white") {
    if (s.phase === "roll") return "it was waiting for me to roll";
    if (left.length > 0 && !s.turnOver) return `it was my turn, with ${diceInWords(left)} still to play`;
    return "my roll was played, and the turn never went over to the computer";
  }
  if (s.phase === "roll" || (s.dice ?? []).length === 0) return "it was the computer's turn, and it hadn't rolled";
  if (left.length > 0) return `it was the computer's turn, with ${diceInWords(left)} still to play`;
  return "the computer's roll was played, and its turn never ended";
}

/** What a message says that it shouldn't, quoted: the sentences with the wrong words in them, or
 * at most `most` letters around the first of them. */
export function quotedAround(text: string, wrong: RegExp, most = 140): string {
  const said = text.replace(/\s+/g, " ").trim();
  const bad = said.split(/(?<=[.!?])\s+/).filter((sentence) => wrong.test(sentence)).join(" ").replace(/\.$/, "") || said;
  if (bad.length <= most) return `it said "${bad}"`;
  const from = Math.max(0, Math.min(Math.max(0, bad.search(wrong)) - Math.floor(most / 2), bad.length - most));
  return `it said "${from > 0 ? "…" : ""}${bad.slice(from, from + most).trim()}${from + most < bad.length ? "…" : ""}"`;
}

/** "point 4", "points 4, 6 and 8", "points 1, 2, 3, 4 and 9 more"; every one of the 24 is "every point". */
export function pointsInWords(nums: number[]): string {
  const all = [...new Set(nums)].sort((a, b) => a - b);
  if (all.length === 24) return "every point";
  if (all.length === 1) return `point ${all[0]}`;
  if (all.length <= 6) return `points ${listInWords(all.map(String))}`;
  return `points ${all.slice(0, 4).join(", ")} and ${all.length - 4} more`;
}

/** Where pieces sit, from their data-loc values: the points, then the bar and the off tray. */
export function placesInWords(locs: string[]): string {
  const nums = locs.filter((l) => /^\d+$/.test(l)).map(Number);
  const points = nums.filter((n) => n >= 1 && n <= 24);
  const out = points.length ? [pointsInWords(points)] : [];
  if (locs.some((l) => /bar/i.test(l))) out.push("the bar");
  if (locs.some((l) => /off/i.test(l))) out.push("the off tray");
  return out.length ? listInWords(out) : "the board";
}

/** "with my window 1280 by 800", from a check's own "1280×800". */
export function windowInWords(size: string): string {
  return `with my window ${size.replace("×", " by ")}`;
}

/** How big one thing is against another: "half as wide", "1.6 times as wide". */
export function timesInWords(ratio: number, asWhat: string): string {
  if (ratio >= 0.95 && ratio <= 1.05) return `about as ${asWhat}`;
  return ratio < 0.95 ? `about ${shareInWords(ratio)} as ${asWhat}` : `about ${ratio.toFixed(1)} times as ${asWhat}`;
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
