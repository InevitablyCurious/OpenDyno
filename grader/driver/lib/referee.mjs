// Pure verification: rolls, moves, and board-consistency. No I/O.
//
// State objects are the golden's serialized state (`POST /api/state`):
//   points   — 26-slot signed array (positive = white, negative = black,
//              only indices 1..24 are playable)
//   bar      — { white, black }
//   off      — { white, black }
//   dice / remainingDice / lastRoll / turn / phase as serialized by the app.
//
// Every function either returns a value or throws a descriptive Error naming
// exactly what differed.

export function sortedNumbers(a) {
  return [...a].sort((x, y) => x - y);
}

// Multiset equality (order-independent).
export function multisetEq(a, b) {
  return JSON.stringify(sortedNumbers(a)) === JSON.stringify(sortedNumbers(b));
}

function fail(scope, detail) {
  throw new Error(`${scope}: ${detail}`);
}

function check(scope, label, actual, expected) {
  if (actual !== expected) {
    fail(scope, `${label} is ${JSON.stringify(actual)}, expected ${JSON.stringify(expected)}`);
  }
}

function eqDice(scope, label, actual, expected) {
  const a = actual ?? [];
  const e = expected ?? [];
  if (!multisetEq(a, e)) {
    fail(scope, `${label} is [${a.join(",")}], expected [${e.join(",")}] (order-independent)`);
  }
}

// Verify the OPENING roll took. `sent` = [playerDie, computerDie] (the queued
// opening pair, as sent). `after` = state returned after /api/roll consumed it.
// Mirrors task/backgammon/golden/src/server.ts actionRoll (opening branch):
//   - lastRoll, when the build serializes it, is { owner: "both", dice: [playerDie, computerDie] }
//     (a build predating lastRoll omits it; the roll is still verified below)
//   - tie: phase stays "openingRoll", turn "white", remainingDice [], dice = sent
//   - white higher: turn "white", phase "move", dice and remainingDice = sent
//     (the higher side plays BOTH numbers immediately — no separate re-roll)
//   - black higher: turn "black", phase "move", dice and remainingDice = sent
export function verifyOpeningRoll(sent, after) {
  const scope = "verifyOpeningRoll";
  if (!Array.isArray(sent) || sent.length !== 2) {
    fail(scope, `sent must be [playerDie, computerDie], got ${JSON.stringify(sent)}`);
  }
  if (!after) {
    fail(scope, "after state is missing");
  }
  // `lastRoll` is a contract key graded by REQ-STATE/state.lastRoll, not a
  // precondition for playing: behave the same for a build that predates it.
  // When present it must still agree with the roll we sent.
  if (after.lastRoll) {
    check(scope, "after.lastRoll.owner", after.lastRoll.owner, "both");
    eqDice(scope, "after.lastRoll.dice", after.lastRoll.dice, sent);
  }

  const [playerDie, computerDie] = sent;
  if (playerDie === computerDie) {
    check(scope, "tie: after.phase", after.phase, "openingRoll");
    check(scope, "tie: after.turn", after.turn, "white");
    if (!Array.isArray(after.remainingDice) || after.remainingDice.length !== 0) {
      fail(scope, `tie: after.remainingDice is ${JSON.stringify(after.remainingDice)}, expected []`);
    }
    eqDice(scope, "tie: after.dice", after.dice, sent);
    return;
  }

  if (playerDie > computerDie) {
    check(scope, "white-won: after.turn", after.turn, "white");
    check(scope, "white-won: after.phase", after.phase, "move");
    eqDice(scope, "white-won: after.dice", after.dice, sent);
    eqDice(scope, "white-won: after.remainingDice", after.remainingDice, sent);
    return;
  }

  check(scope, "black-won: after.turn", after.turn, "black");
  check(scope, "black-won: after.phase", after.phase, "move");
  eqDice(scope, "black-won: after.dice", after.dice, sent);
  eqDice(scope, "black-won: after.remainingDice", after.remainingDice, sent);
}

// Verify a NORMAL white roll took. `queued` = the expanded dice array actually
// sent to /api/debug/roll (a double is sent as four copies; non-double as the
// sorted pair). `after` = state after /api/roll.
export function verifyNormalRoll(queued, after) {
  const scope = "verifyNormalRoll";
  if (!Array.isArray(queued) || queued.length === 0) {
    fail(scope, `queued must be a non-empty dice array, got ${JSON.stringify(queued)}`);
  }
  if (!after) {
    fail(scope, "after state is missing");
  }
  check(scope, "after.turn", after.turn, "white");
  check(scope, "after.phase", after.phase, "move");
  eqDice(scope, "after.dice", after.dice, queued);
  eqDice(scope, "after.remainingDice", after.remainingDice, queued);
  // `lastRoll` is optional (see verifyOpeningRoll); a present value must agree.
  if (after.lastRoll) {
    check(scope, "after.lastRoll.owner", after.lastRoll.owner, "white");
    eqDice(scope, "after.lastRoll.dice", after.lastRoll.dice, queued);
  }
}

// Predict the exact board result of applying a WHITE move m={from,to,die} to
// (points, bar, off). Mirrors task/backgammon/golden/src/game.ts applyMove:
//   white sign = +1; from===0 (BAR) removes from bar.white, else points[from]--;
//   to===25 (OFF) -> off.white++; else a lone black blot (points[to]===-1) is
//   sent to the bar (points[to]=0, bar.black++, hit=true) then points[to] += 1.
// Returns NEW objects; the inputs are never mutated.
export function applyMovePrediction(points, bar, off, m) {
  const nextPoints = points.slice();
  const nextBar = { white: bar.white, black: bar.black };
  const nextOff = { white: off.white, black: off.black };

  if (m.from === 0) {
    nextBar.white -= 1;
  } else {
    nextPoints[m.from] -= 1;
  }

  let hit = false;
  if (m.to === 25) {
    nextOff.white += 1;
  } else {
    const oppBlockCount = nextPoints[m.to] < 0 ? -nextPoints[m.to] : 0;
    if (oppBlockCount === 1) {
      nextPoints[m.to] = 0;
      nextBar.black += 1;
      hit = true;
    }
    nextPoints[m.to] += 1;
  }

  return { points: nextPoints, bar: nextBar, off: nextOff, hit };
}

// Verify a white move took. `before`/`after` = full serialized states;
// `m` = {from,to,die} the expected move. Asserts (1) exactly one m.die was
// consumed from remainingDice and (2) the board delta matches the prediction.
// Turn/phase are NOT asserted here (a win may hand over mid-turn).
export function assertMoveTook(before, after, m) {
  const scope = "assertMoveTook";
  if (!before || !after) {
    fail(scope, "before/after state is missing");
  }
  if (!m || !Array.isArray(before.remainingDice)) {
    fail(scope, "move or before.remainingDice is missing");
  }

  const expectedRemaining = before.remainingDice.slice();
  const idx = expectedRemaining.indexOf(m.die);
  if (idx === -1) {
    fail(scope, `before.remainingDice [${before.remainingDice.join(",")}] does not contain die ${m.die}`);
  }
  expectedRemaining.splice(idx, 1);
  eqDice(scope, "after.remainingDice (one die consumed)", after.remainingDice, expectedRemaining);

  const pred = applyMovePrediction(before.points, before.bar, before.off, m);
  if (JSON.stringify(after.points) !== JSON.stringify(pred.points)) {
    const diffs = [];
    const n = Math.max(after.points.length, pred.points.length);
    for (let i = 0; i < n; i++) {
      if (after.points[i] !== pred.points[i]) {
        diffs.push(`points[${i}] is ${JSON.stringify(after.points[i])}, predicted ${JSON.stringify(pred.points[i])}`);
      }
    }
    fail(scope, `board points differ from the move prediction (${diffs.join("; ") || "array length differs"})`);
  }

  for (const color of ["white", "black"]) {
    if (after.bar[color] !== pred.bar[color]) {
      fail(
        scope,
        `after.bar.${color} is ${JSON.stringify(after.bar[color])}, predicted ${JSON.stringify(pred.bar[color])}` +
          ` (before.bar.${color}=${before.bar[color]}, hit=${pred.hit})`,
      );
    }
  }
  for (const color of ["white", "black"]) {
    if (after.off[color] !== pred.off[color]) {
      fail(
        scope,
        `after.off.${color} is ${JSON.stringify(after.off[color])}, predicted ${JSON.stringify(pred.off[color])}`,
      );
    }
  }
}

// Compare drawn DOM board counts to server state.
// domCounts = { white: { loc: count }, black: { loc: count } } where loc is a
// STRING: "1".."24", "bar", "off". Points 1..24 and the bar are verified; the
// off tray is skipped (borne-off renders as a badge, not per-checker counts).
// A stack of 7+ renders as a badge, so for expected >= 7 the drawn count may be
// lower but must never exceed the real count; below 7 it must match exactly
// (an absent DOM entry counts as 0).
export function boardMatchesState(domCounts, state) {
  const diffs = [];
  const whiteCounts = (domCounts && domCounts.white) || {};
  const blackCounts = (domCounts && domCounts.black) || {};

  const compare = (label, color, expected, drawn) => {
    if (expected < 7) {
      if (drawn !== expected) {
        diffs.push(`${label} ${color}: drew ${drawn}, expected exactly ${expected}`);
      }
    } else if (drawn > expected) {
      diffs.push(`${label} ${color}: drew ${drawn}, expected at most ${expected} (7+ renders as a badge)`);
    }
  };

  for (let n = 1; n <= 24; n++) {
    const v = state.points[n];
    const expectedWhite = v > 0 ? v : 0;
    const expectedBlack = v < 0 ? -v : 0;
    compare(`point ${n}`, "white", expectedWhite, whiteCounts[String(n)] ?? 0);
    compare(`point ${n}`, "black", expectedBlack, blackCounts[String(n)] ?? 0);
  }

  compare("bar", "white", state.bar.white, whiteCounts.bar ?? 0);
  compare("bar", "black", state.bar.black, blackCounts.bar ?? 0);

  return { ok: diffs.length === 0, diffs };
}
