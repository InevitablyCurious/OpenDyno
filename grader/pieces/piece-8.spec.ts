// Piece 8: the tall stacks, six and seven or more.
// What each check is for, and where its lines lie: checks.json. They are looked at in games of ours (games.ts).

import { TALL, type GameSeen } from "./games.ts";
import { EXACT_PX, RANGE_PX, FRAME_PX, LIMITS } from "./limits.ts";
import { fail, type Rect } from "./look.ts";
import { SCREENS, size, test, type Sight } from "./sight.ts";
import { crooked, mean, misplaced, pieces, stacksOf, steps, type Set } from "./stacks.ts";

/** Each tall stack of our games: the point, how many it holds, and the board it stands on. */
function onEachTall(sight: Sight, judge: (s: Set, n: number, holds: number, game: GameSeen) => void): void {
  for (const i of TALL) {
    const game = sight.games[i];
    if (sight.still) fail("[needs: P112] the board never held still");
    else if (!game) fail("[needs: P611] no game was looked at");
    else if (game.doubt) fail("[needs: P611] " + game.doubt);
    const s = stacksOf(sight.screens[size(SCREENS[0])], game.checkers);
    for (let n = 1; n <= 24; n += 1) if (Math.abs(game.api.points[n]) >= 6) judge(s, n, Math.abs(game.api.points[n]), game);
  }
}
const inside = (a: Rect, b: Rect): boolean => a.x + a.w / 2 > b.x && a.x + a.w / 2 < b.x + b.w && a.y + a.h / 2 > b.y && a.y + a.h / 2 < b.y + b.h;

test("[P801] REQ-SIX — a point draws six checkers at most", ({ sight }) => {
  onEachTall(sight, (_, n, holds, game) => {
    const tagged = (game.checkers ?? []).filter((c) => c.loc === String(n)), shown = pieces(tagged).length;
    if (shown > 6) fail(`[aspect: cap] [needs: P701 P702] [seen: I count ${shown}] point ${n} holds ${holds} and shows ${shown}`);
    if (shown < 6) fail(`[aspect: few] [needs: P701 P702 P709] [seen: point ${n} holds ${holds} and I count ${shown}] point ${n} holds ${holds} and shows ${shown}`);
  });
});

test("[P802] REQ-COUNT — from seven up the top piece carries the total", ({ sight }) => {
  onEachTall(sight, (s, n, holds, game) => {
    if (holds < 7) return;
    const W = "[needs: P701 P702 P801]", stack = s.on(n), p = s.point(n);
    // The badge of this point: the one nearest its middle, in its half of the board.
    const here = (game.counts ?? []).filter((c) => c.drawn && Math.abs(c.drawn.x + c.drawn.w / 2 - p.drawn.x - p.drawn.w / 2) < 0.6 * s.unit && (c.drawn.y + c.drawn.h / 2 < s.b.field.y + s.half) === p.top);
    if (!here.length) fail(`[aspect: count] ${W} [seen: I can't find the number] point ${n} holds ${holds} and no "checkerCount" shows on it`);
    const reads = here.map((c) => c.words.trim());
    if (!reads.some((r) => r === String(holds))) fail(`[aspect: count] ${W} [seen: it reads "${reads[0].slice(0, 12)}" where ${holds} stand] point ${n} holds ${holds} and its count reads "${reads[0].slice(0, 12)}"`);
    const top = stack[stack.length - 1];
    if (top && !here.some((c) => inside(c.drawn!, top.at))) fail(`[aspect: spot] ${W} the count of point ${n}, which holds ${holds}, isn't on the piece at the top of the stack`);
  });
});

test("[P803] REQ-TIGHTER — a stack of six sits a little tighter", ({ sight }) => {
  const loose = stacksOf(sight.screens[size(SCREENS[0])]);
  // The steps the page keeps in its stacks of two to five.
  const usual = mean([1, 6, 8, 12, 13, 17, 19, 24].flatMap((n) => (loose.on(n).length > 1 ? [mean(steps(loose.on(n), loose.d))] : [])));
  const floor = (LIMITS["P803.six"].n as number[])[1];
  onEachTall(sight, (s, n, holds) => {
    const stack = s.on(n), W = "[needs: P701 P702 P705 P706 P801]";
    if (stack.length !== 6) return;
    // In the page's own pixels: the six-stack's step must be at least 0.5 px shorter than the usual step, and no less than its LIMITS floor of a checker's width.
    const step = mean(steps(stack, s.d)), stepPx = step * s.d, usualPx = usual * s.d;
    const say = `the six checkers of point ${n} stand ${stepPx.toFixed(1)} px apart`;
    if (stepPx > usualPx - 0.5) fail(`[aspect: six] ${W} ${say}, and those of a shorter stack ${usualPx.toFixed(1)} px`);
    if (step < floor) fail(`[aspect: six] ${W} ${say} and are ${Math.round(s.d)} px wide`);
    void holds;
  });
});

test("[P804] REQ-PLACE — a tall stack stands on its point", ({ sight }) => {
  onEachTall(sight, (s, n) => {
    const wrong = misplaced(s, n);
    if (wrong) fail(`${wrong.aspect} [needs: P701 P702 P703 P801] [seen: ${wrong.seen}] ${wrong.seen}`);
    const bent = crooked(s, n);
    if (bent?.aspect === "[aspect: cascade]") fail(`${bent.aspect} [needs: P701 P702 P706 P801] ${bent.text}`);
  });
});
