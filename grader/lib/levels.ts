/**
 * IS ONE LEVEL REALLY STRONGER THAN ANOTHER? (2026-12-28: medium should beat easy, hard should
 * beat medium.) Of twenty saved computers eight missed it, four with a hard that lost most of its games
 * to medium; the check only ever set hard against easy.
 *
 * The spec's number is 55 games in 100. Games are played until the answer is beyond doubt: a level is
 * told only when its share is below the number by more than three times what the dice can do to it, so
 * a computer that keeps the rule is never failed by a run of bad luck. What is still unsure when the
 * games or the time run out passes.
 */
export const AT_LEAST = 0.55;
export const MOST_GAMES = 3000;
export const FEWEST_GAMES = 100;
export const LONGEST_MS = 20_000;
/** How many times the spread of the dice a share must be away from the number. */
const DOUBT = 3;

export type Duel = { won: number; games: number; verdict: "stronger" | "not" | "unsure" };

/**
 * `play(n)` plays game n and says whether the better level won it, or null when the game never ended
 * (another check's finding, counted for neither). Two games in a row share their dice, sides swapped.
 */
export function duel(play: (n: number) => boolean | null, now: () => number = Date.now): Duel {
  const began = now();
  let won = 0;
  let games = 0;
  for (let n = 0; n < MOST_GAMES && now() - began < LONGEST_MS; n++) {
    const result = play(n);
    if (result === null) continue;
    games++;
    if (result) won++;
    if (games < FEWEST_GAMES || games % 50 !== 0) continue;
    const away = won / games - AT_LEAST;
    const dice = DOUBT * Math.sqrt((AT_LEAST * (1 - AT_LEAST)) / games);
    if (away > dice) return { won, games, verdict: "stronger" };
    if (away < -dice) return { won, games, verdict: "not" };
  }
  return { won, games, verdict: "unsure" };
}
