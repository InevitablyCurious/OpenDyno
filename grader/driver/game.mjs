// Whole-game driver: play one complete backgammon game through the page with
// queued dice, refereeing every step against the app's own POST /api/state.
//
// Efficiency contract:
//   - one state read per decision; the page is never re-navigated or reloaded;
//   - every wait is bounded and condition-driven (no fixed "sleep until" — a
//     sleep is only the poll interval between two conditions);
//   - steps live in a 50-entry ring buffer, so a long game never grows memory.
//
// Cleanup runs in `finally` on every exit path (success, failure, throw).

import { DiceSource } from "./lib/prng.mjs";
import * as R from "./lib/referee.mjs";
import * as rt from "./lib/runtime.mjs";
import fs from "node:fs";
import path from "node:path";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// How long a hint / destination click may take to dispatch POST /api/move
// before the click's own path is declared dead (matches the brief's ~3s).
const HINT_TAKE_MS = 3000;

// The three spec-legal click affordances a player can use to play a move.
// The driver rotates through them (hint → triangle → rectangle → hint …) so a
// full game exercises all three many times.
const AFFORDANCES = ["hint", "triangle", "rect"];
const AFF_NAME = { hint: "hint", triangle: "triangle", rect: "rectangle" };

// Two serialized boards are the same when points, bar, off and remaining dice agree.
// Dice are a multiset: /api/undo pushes the die back and SORTS the array, while
// the opening roll deals [playerDie, computerDie] unsorted — so compare sorted.
const sameBoard = (a, b) =>
  JSON.stringify(a?.points) === JSON.stringify(b?.points) &&
  JSON.stringify(a?.bar) === JSON.stringify(b?.bar) &&
  JSON.stringify(a?.off) === JSON.stringify(b?.off) &&
  JSON.stringify([...(a?.remainingDice ?? [])].sort((x, y) => x - y)) ===
    JSON.stringify([...(b?.remainingDice ?? [])].sort((x, y) => x - y));

// Human one-liner: which of the OTHER affordances worked / failed / mis-played.
function summarizeDiagnosis(alt, exclude) {
  const ok = [], dead = [], wrong = [];
  for (const aff of AFFORDANCES) {
    if (aff === exclude) continue;
    const r = alt[aff];
    if (r === "ok") ok.push(aff);
    else if (r === "fail") dead.push(aff);
    else if (r === "wrong-move") wrong.push(aff);
  }
  const bits = [];
  if (ok.length) bits.push(`${ok.map((a) => `the ${AFF_NAME[a]} works`).join(", ")}`);
  if (dead.length) bits.push(`${dead.map((a) => `the ${AFF_NAME[a]} also failed`).join(", ")}`);
  if (wrong.length) bits.push(`${wrong.map((a) => `the ${AFF_NAME[a]} played the wrong move`).join(", ")}`);
  return bits.length ? bits.join("; ") : "no other affordance could be tested";
}

// Name a stale move hint when one took the source click: the click point was
// inspected before clicking, and the hint's own `data-move` is only believed
// when the board really changed by exactly that move. Returns null otherwise —
// never a guess.
function describeStaleHint(before, after, inspection) {
  if (!inspection || inspection.kind !== "hint") return null;
  const dm = inspection.dataMove;
  if (!dm || typeof dm !== "object") return null;
  const { from, to, die } = dm;
  if (typeof from !== "number" || typeof to !== "number" || typeof die !== "number") {
    return null;
  }
  try {
    R.assertMoveTook(before, after, { from, to, die });
  } catch {
    return null;
  }
  return (
    `a hint left over from an earlier move was still sitting on point ${to} ` +
    `and took the click — it played ${from}->${to}`
  );
}

export async function playGame(options) {
  const {
    seed = 1,
    targetDir = null, // null = repo golden; else absolute planted-fault dir
    workDir = null, // failure artifacts go here; null = keep nothing
    headless = true,
    maxWallMs = 5 * 60 * 1000,
    stepTimeoutMs = 15000,
    stuckSteps = 20,
  } = options || {};

  const diceSource = new DiceSource(seed);
  const stepLog = []; // ring buffer, max 50 entries
  const rssSamples = [];
  let browser = null,
    handle = null,
    harness = null,
    page = null,
    baseUrl = null,
    port = null;
  let outcome = "fail",
    winner = null,
    winType = null,
    opened = false,
    failureText = null,
    kind = "build";
  let finalState = null;
  let lastDiagnosis = null;
  const failureArtifacts = { screenshot: null, stepsFile: null, diceFile: null };
  let steps = 0,
    doubled = false,
    lastSig = null,
    noProgress = 0;
  // Which click affordance played each move, and how many dispatched+verified.
  let movesPlayed = 0;
  const paths = {
    hint: { moves: 0, failures: 0 },
    triangle: { moves: 0, failures: 0 },
    rect: { moves: 0, failures: 0 },
  };
  let phaseReached = "none";
  const startedAt = Date.now();

  const stateSig = (s) =>
    JSON.stringify([s.phase, s.turn, s.dice, s.remainingDice, s.lastRoll, s.winner]);
  // The furthest point the game reached, for the result. A winning state records
  // "winner" (the app's phase at a win is "gameover"); no state at all -> "none".
  const notePhase = (st) => {
    if (!st) return;
    phaseReached = st.winner ? "winner" : (st.phase ?? phaseReached);
  };
  const expand = (d) => (d[0] === d[1] ? [d[0], d[0], d[0], d[0]] : d);
  const record = (desc, s) => {
    steps += 1;
    stepLog.push({
      n: steps,
      turn: s.turn,
      phase: s.phase,
      dice: s.dice.slice(),
      remainingDice: s.remainingDice.slice(),
      winner: s.winner,
      off: { white: s.off.white, black: s.off.black },
      points: JSON.stringify(s.points),
      desc,
    });
    if (stepLog.length > 50) stepLog.shift();
    rssSamples.push({ step: steps, rss: process.memoryUsage().rss });
  };

  // A failure the driver can explain is either the build's fault ("build", the
  // default) or the driver's own prerequisite not being met ("setup"). The kind
  // rides the thrown Error so the outer catch can classify the game.
  const fail = (msg, kind = "build") => {
    const err = new Error(msg);
    err.kind = kind;
    throw err;
  };

  async function pollFor(predicate, timeoutMs, what) {
    const deadline = Date.now() + timeoutMs;
    let last;
    while (Date.now() < deadline) {
      last = await rt.readState(baseUrl);
      if (predicate(last)) return last;
      await sleep(100);
    }
    throw new Error(
      `${what} timed out after ${timeoutMs}ms (last turn=${last?.turn} phase=${last?.phase} dice=${last?.dice})`,
    );
  }

  // The page applies a state we already read by setting #message = state.message
  // in the same synchronous updateUI() that redraws the checkers, dice and click
  // handlers. A message match therefore proves the page has caught up with `s`
  // before the driver clicks anything else. Compared against the app's own
  // state string, never a hard-coded wording.
  async function waitPageMessage(s, timeoutMs, what) {
    const expected = String(s.message ?? "");
    const deadline = Date.now() + timeoutMs;
    const patient = Date.now() + 2000;
    let saw = null;
    while (Date.now() < deadline) {
      saw = await page.locator("#message").textContent().catch(() => null);
      if (saw !== null && saw.trim() === expected.trim()) return;
      // A page may word its own message. After two seconds the drawn board speaks for it.
      if (Date.now() > patient && R.boardMatchesState(await rt.readDomBoard(page), s).ok) return;
      await sleep(50);
    }
    throw new Error(
      `page did not render the state for ${what} within ${timeoutMs}ms ` +
        `(message was ${JSON.stringify(saw)}, expected ${JSON.stringify(expected)})`,
    );
  }

  // After an undo the page redraws the restored board in the same updateUI()
  // that sets #message — but #message can already carry the same string, so a
  // message match alone does not prove the restore was DRAWN. Poll the drawn
  // board against the restored state too, before measuring the next affordance.
  async function waitBoardMatches(s, timeoutMs, what) {
    const deadline = Date.now() + timeoutMs;
    let last = { ok: false, diffs: ["no board read"] };
    while (Date.now() < deadline) {
      const dom = await rt.readDomBoard(page);
      last = R.boardMatchesState(dom, s);
      if (last.ok) return;
      await sleep(100);
    }
    throw new Error(
      `page did not draw the restored board for ${what} within ${timeoutMs}ms ` +
        `(${last.diffs.join("; ")})`,
    );
  }

  // doRoll animates with `.die.rolling` elements; its final updateUI() re-renders
  // the dice without that class. Waiting for those to settle is NOT a safe way to
  // read a roll: on a black-won opening doRoll passes straight into runAi() and
  // updateUI() never re-renders the dice for the black turn, so the rolling class
  // only clears after /api/ai has already handed the state back as white's. The
  // SERVER reply to /api/roll is the roll's truth; read it the moment it arrives.

  // Watch for (and swallow-if-abandoned) the next POST to `pathname`. The extra
  // `.catch` marks the promise handled so an abandoned watcher can never become
  // an unhandled rejection that kills the process.
  function watchApi(pathname, timeoutMs) {
    const pred = (resp) => {
      try {
        return (
          resp.request().method() === "POST" &&
          new URL(resp.url()).pathname === pathname
        );
      } catch {
        return false;
      }
    };
    const p = page.waitForResponse(pred, { timeout: timeoutMs });
    p.catch(() => {});
    return p;
  }

  // Queue, click Roll, and read the server's OWN reply the instant it arrives.
  // No page settle: the reply is the authoritative roll, and on a black-won
  // opening the page is already inside runAi() by the time it lands.
  async function rollAndRead(queued, what) {
    await rt.queueDice(baseUrl, queued);
    const responded = watchApi("/api/roll", 8000);
    await rt.clickRoll(page);
    try {
      await responded;
    } catch {
      fail(`${what}: the Roll click issued no POST /api/roll`);
    }
    return await rt.readState(baseUrl);
  }

  // Choose ONE legal move greedily and deterministically. Candidates are the
  // distinct (from,to) pairs; each candidate's die is the FIRST legalMoves
  // entry for that pair — exactly the die a hint / destination click for `to`
  // plays (byTo[to][0]). Priority: bear off, then the highest-scoring forward
  // move; ties go to the smaller `from`, then the smaller `die`.
  function pickMove(state) {
    const seen = new Set();
    let best = null;
    let bestScore = -Infinity;
    for (const m of state.legalMoves) {
      const key = `${m.from}:${m.to}`;
      if (seen.has(key)) continue;
      seen.add(key);
      let score;
      if (m.to === 25) {
        score = 10000 + m.from;
      } else {
        const progress = m.from - m.to;
        const safe = state.points[m.from] !== 2 ? 1 : 0;
        score = progress * 100 + safe;
      }
      if (
        best === null ||
        score > bestScore ||
        (score === bestScore &&
          (m.from < best.from || (m.from === best.from && m.die < best.die)))
      ) {
        best = m;
        bestScore = score;
      }
    }
    return best;
  }

  // Rotation: which affordance plays this move. Advances on every white move.
  const nextAffordance = (() => {
    let i = 0;
    return () => AFFORDANCES[i++ % 3];
  })();

  // Click one affordance for the chosen move. For a numbered destination the
  // triangle/rectangle are distinct sub-regions of the point column; for a
  // bear-off (to 25) both map to the off tray (a bare rectangle, no triangle).
  // The hint is always the hint element for that destination.
  async function clickAffordance(page, aff, m) {
    if (aff === "hint") {
      await rt.clickHintAtDestination(page, m.to);
    } else if (m.to === 25) {
      await rt.clickOffTray(page);
    } else {
      // Pieces or a hint may cover all of it; then a player clicks the hint. That there was
      // no clear spot is this player's to work round, never "the click did nothing".
      const p = await rt.findColumnClickPoint(page, m.to, aff);
      if (p) await page.mouse.click(p.x, p.y);
      else await rt.clickHintAtDestination(page, m.to);
    }
  }

  // Two numbers can make the same move (a piece on 4 comes off with the 4 or the 5), and the
  // spec leaves the page to pick one: any number the server listed for it is right. Judged by
  // the first one listed, a finished game was failed for using up the 5 (run 1798150386's page).
  function assertTook(before, after, m) {
    const same = before.legalMoves.filter((x) => x.from === m.from && x.to === m.to);
    let first = null;
    for (const move of same.length ? same : [m]) {
      try {
        R.assertMoveTook(before, after, move);
        return;
      } catch (e) {
        first ??= e;
      }
    }
    throw first;
  }

  // On a failed move, measure every affordance against the SAME pre-move board:
  // try each in turn (hint, triangle, rect), undo after one that took, and
  // record which worked / failed / played the wrong move. This is the "why".
  async function diagnoseMove(before, m, failedAff, observed) {
    const alternatives = { hint: "not-tried", triangle: "not-tried", rect: "not-tried" };
    const now = await rt.readState(baseUrl);
    if (!sameBoard(now, before)) {
      // The failed click took anyway (a wrong move). Restore the pre-move board
      // with ONE undo so every affordance is measured against `before` — a
      // diagnosis of "the board already changed" measures nothing.
      try {
        await rt.clickUndo(page);
        const back = await pollFor(
          (s) => sameBoard(s, before),
          stepTimeoutMs,
          "undo restored the board after the failed move",
        );
        await waitPageMessage(back, stepTimeoutMs, "the undo after the failed move");
        await waitBoardMatches(back, stepTimeoutMs, "the undo after the failed move");
      } catch {
        return {
          affordance: AFF_NAME[failedAff],
          expected: `move ${m.from}->${m.to} via die ${m.die}`,
          observed,
          alternatives,
          summary:
            "the board already changed and could not be restored, " +
            "so the other affordances could not be tested",
        };
      }
    }
    for (const aff of AFFORDANCES) {
      let dispatched = false;
      let took = false;
      try {
        await rt.clickSource(page, m.from);
        const responded = watchApi("/api/move", HINT_TAKE_MS);
        await clickAffordance(page, aff, m);
        await responded;
        dispatched = true;
      } catch {
        dispatched = false;
      }
      if (dispatched) {
        const after = await rt.readState(baseUrl);
        try { assertTook(before, after, m); took = true; } catch { took = false; }
        alternatives[aff] = took ? "ok" : "wrong-move";
        // A move the server rejected leaves the board unchanged; "undoing" it
        // would revert an EARLIER move and corrupt the rest of the diagnosis.
        if (!sameBoard(after, before)) {
          await rt.clickUndo(page);
          const back = await pollFor((s) => sameBoard(s, before), stepTimeoutMs, "undo restored the board");
          await waitPageMessage(back, stepTimeoutMs, "the undo after diagnosis");
          await waitBoardMatches(back, stepTimeoutMs, "the undo after diagnosis");
        }
      } else {
        alternatives[aff] = "fail";
      }
    }
    return {
      affordance: AFF_NAME[failedAff],
      expected: `move ${m.from}->${m.to} via die ${m.die}`,
      observed,
      alternatives,
      summary: summarizeDiagnosis(alternatives, failedAff),
    };
  }

  // The click that should have picked a piece up played a move by itself (run 1798213932: the
  // page kept the last piece's moves): said as that, never as hints that didn't come.
  async function movedInstead(m, before) {
    const now = await rt.readState(baseUrl).catch(() => null);
    if (now && !sameBoard(now, before)) {
      fail(`a move was played by the click that went to pick up the piece on ${m.from} (move ${m.from}->${m.to}, die ${m.die})`);
    }
  }

  // Play one white move on exactly ONE affordance, chosen by the rotation —
  // never falling back from one to another. A picked-up source must show hints
  // (its own failure if none appear). A path that issues no POST /api/move
  // within HINT_TAKE_MS is that path's fault, and the failure carries the
  // per-affordance diagnosis.
  async function playMove(m, before) {
    const affordance = nextAffordance();
    let hintCount = 0;
    // What sat at the source click point BEFORE clicking: a stale hint here is
    // the one thing that can silently replay an older move (point-click guard).
    let sourceInspection = null;
    let dispatched = false;
    // The watcher starts BEFORE the source click. A stale hint covering the
    // source point plays its own move on that click, and a watcher started
    // after the click races the response (which often has already landed) —
    // the same fault would then be reported two different ways run to run.
    // Started first, the watcher catches whichever POST the move produces.
    // At a player's pace: a click a few milliseconds after the last move lands on a page
    // still drawing it, which no hand can do.
    await sleep(250);
    const responded = watchApi("/api/move", HINT_TAKE_MS);
    try {
      sourceInspection = await rt.clickSource(page, m.from);
      hintCount = await page.locator('[data-testid="hint"]').count();
    } catch {
      paths[affordance].failures += 1;
      await movedInstead(m, before);
      fail(
        `no hints appeared when I picked up the piece on ${m.from} ` +
          `(move ${m.from}->${m.to}, die ${m.die})`,
      );
    }
    if (hintCount === 0) {
      paths[affordance].failures += 1;
      await movedInstead(m, before);
      fail(
        `no hints appeared when I picked up the piece on ${m.from} ` +
          `(move ${m.from}->${m.to}, die ${m.die})`,
      );
    }
    try {
      await clickAffordance(page, affordance, m);
      await responded;
      dispatched = true;
    } catch {
      dispatched = false;
    }
    if (!dispatched) {
      paths[affordance].failures += 1;
      // Nothing dispatched at all; name the hijack when the board proves one,
      // never as "the click did nothing".
      const afterFail = await rt.readState(baseUrl).catch(() => null);
      const staleHint = describeStaleHint(before, afterFail, sourceInspection);
      const diag = await diagnoseMove(
        before,
        m,
        affordance,
        staleHint
          ? "a stale move hint took the source click"
          : "no POST /api/move (state unchanged)",
      );
      lastDiagnosis = diag;
      fail(
        `move ${m.from}->${m.to} (die ${m.die}): ` +
          (staleHint
            ? `the source click was taken by a stale hint instead of picking up ${m.from}`
            : `the ${AFF_NAME[affordance]} click did nothing (no POST /api/move, state unchanged)`) +
          `${staleHint ? " — " + staleHint : ""} — ${diag.summary}`,
      );
    }
    // Hoisted so the wrong-move catch can read the board the bad move left —
    // and can read it BEFORE diagnoseMove undoes that move.
    let after = null;
    try {
      after = await rt.readState(baseUrl);
      assertTook(before, after, m);
      paths[affordance].moves += 1;
      movesPlayed += 1;
      return after;
    } catch (e) {
      paths[affordance].failures += 1;
      const afterState = after ?? (await rt.readState(baseUrl).catch(() => null));
      const diag = await diagnoseMove(before, m, affordance, "posted /api/move but played the wrong move");
      lastDiagnosis = diag;
      const staleHint = describeStaleHint(before, afterState, sourceInspection);
      e.message =
        `${e.message} [affordance=${AFF_NAME[affordance]}]` +
        `${staleHint ? " — " + staleHint : ""}` +
        `${diag.summary ? "; " + diag.summary : ""}`;
      throw e;
    }
  }

  // Looked at until it matches or three seconds pass: a page may redraw a moment after its
  // message, and one look in between read as "the board on screen didn't match the game"
  // (run 1798158425, in one grade and in none of four plays of the same code).
  async function checkBoard(s, where) {
    const deadline = Date.now() + 3000;
    let match = R.boardMatchesState(await rt.readDomBoard(page), s);
    while (!match.ok && Date.now() < deadline) {
      await sleep(100);
      match = R.boardMatchesState(await rt.readDomBoard(page), s);
    }
    if (!match.ok) {
      fail(
        `screen disagrees with state ${where}: ${match.diffs.join("; ")} ` +
          `(turn=${s.turn}, dice=${s.dice})`,
      );
    }
  }

  async function waitForComputerDone() {
    const deadline = Date.now() + stepTimeoutMs;
    let accepted = false;
    let last = null;
    while (Date.now() < deadline) {
      const s = await rt.readState(baseUrl);
      last = s;
      notePhase(s);
      if (s.winner) return s;
      if (s.turn === "white" && s.phase === "roll") return s;
      // The AI may offer a double mid-turn; accept it ONCE, then keep polling
      // (the page continues the AI's roll after the acceptance).
      if (
        s.phase === "doubleOffered" &&
        s.doubleOfferedBy === "black" &&
        !accepted
      ) {
        accepted = true;
        await rt.clickAcceptDouble(page);
        continue;
      }
      await sleep(150);
    }
    // Where it stood and what came before it, for the player's words (whole-game.spec.ts).
    const rolled = last?.phase === "move" && (last?.dice ?? []).length > 0;
    throw new Error(
      `computer turn timed out after ${stepTimeoutMs}ms` +
        `${accepted ? " once its double was taken" : ""}` +
        `${last?.turn === "black" && last?.phase !== "doubleOffered" ? (rolled ? ` left=[${last.remainingDice ?? []}]` : " before it rolled") : ""}`,
    );
  }

  // The computer's turn is page-driven (runAi animates for seconds after
  // /api/ai returns). Wait for the page to finish that animation, then referee
  // the drawn board against the state and record the hand-back.
  async function finishComputerTurn(back) {
    await waitPageMessage(back, stepTimeoutMs, "the computer's turn");
    await checkBoard(back, "after the computer's turn");
    record("computer done", back);
    return back;
  }

  async function waitForWinPopup(timeoutMs) {
    const deadline = Date.now() + timeoutMs;
    let title = "";
    while (Date.now() < deadline) {
      title =
        (await page
          .locator("#modalTitle")
          .textContent()
          .catch(() => "")) ?? "";
      if (/win/i.test(title)) return title;
      await sleep(100);
    }
    return title;
  }

  const buildResult = () => {
    const startRss = rssSamples[0]?.rss ?? process.memoryUsage().rss;
    const endRss =
      rssSamples[rssSamples.length - 1]?.rss ?? process.memoryUsage().rss;
    const midRss = rssSamples.length
      ? rssSamples[Math.floor(rssSamples.length / 2)].rss
      : startRss;
    const monotonicClimb =
      rssSamples.length > 2 &&
      rssSamples.every((p, i) => i === 0 || p.rss >= rssSamples[i - 1].rss);
    return {
      outcome,
      kind,
      winner,
      winType,
      seed,
      steps,
      movesPlayed,
      paths,
      diagnosis: lastDiagnosis,
      phaseReached,
      wallMs: Date.now() - startedAt,
      port,
      diceScript: diceSource.getScript(),
      rss: { start: startRss, mid: midRss, end: endRss, monotonicClimb },
      finalState,
      failureText,
      failureArtifacts,
      stepLog,
    };
  };

  let s;
  try {
    ({ port, handle, baseUrl, harness } = await rt.startDriverServer(targetDir));
    browser = await rt.launchBrowser(headless);
    page = await rt.openPage(browser, baseUrl);
    rt.registerCleanupHooks(browser, handle, harness);
    // From here on the page is open and what goes wrong is the game's.
    opened = true;
    rssSamples.push({ step: 0, rss: process.memoryUsage().rss });

    // Initial board consistency: the page renders after its own first
    // /api/state fetch, so poll the drawn board until it agrees with state. A
    // build that never draws a single `data-testid` checker has not met the
    // driver's prerequisite — that is the harness's setup fault (REQ-TESTID /
    // REQ-RENDER grade the build separately), never a "screen disagrees" build
    // fault. Backgammon always starts with 30 checkers, so a bounded wait that
    // still sees zero means the affordance is absent, not that the paint is late.
    const initState = await rt.readState(baseUrl);
    notePhase(initState);
    {
      const deadline = Date.now() + stepTimeoutMs;
      let last = { ok: false, diffs: ["no board read"] };
      let drewAny = false;
      while (Date.now() < deadline) {
        const drawn = await rt.readDomBoard(page);
        if (
          Object.keys(drawn.white).length > 0 ||
          Object.keys(drawn.black).length > 0
        ) {
          drewAny = true;
        }
        last = R.boardMatchesState(drawn, initState);
        if (last.ok) break;
        await sleep(100);
      }
      if (!drewAny) {
        fail(
          "no data-testid checker affordances — cannot read the board " +
            "(grader prerequisite)",
          "setup",
        );
      }
      if (!last.ok) {
        fail(`screen disagrees with state at start: ${last.diffs.join("; ")}`);
      }
    }

    while (true) {
      if (Date.now() - startedAt > maxWallMs) {
        const where = `${maxWallMs}ms (turn=${s?.turn ?? "?"}, phase=${s?.phase ?? "?"})`;
        // The pieces still move: a long game, and our clock that ran out, not the build. Turns that
        // go round over a board that stays as it is never end, however long the clock.
        if (new Set(stepLog.map((step) => step.points)).size > 1) fail(`still being played after ${where}`, "clock");
        fail(`global clock exceeded ${where}`);
      }
      s = await rt.readState(baseUrl);
      notePhase(s);

      if (s.winner) {
        winner = s.winner;
        winType = s.winType;
        finalState = {
          points: s.points,
          bar: s.bar,
          off: s.off,
          winner: s.winner,
          phase: s.phase,
          gamesPlayed: s.gamesPlayed,
          score: s.score,
          cube: s.cube,
        };
        outcome = "win";
        kind = "game";
        break;
      }
      if ((s.off.white === 15 || s.off.black === 15) && !s.winner) {
        fail(
          `game cannot finish: ${s.off.white === 15 ? "white" : "black"} has borne off ` +
            `all 15 checkers but winner is still null (phase=${s.phase}, turn=${s.turn})`,
        );
      }

      const sig = stateSig(s);
      if (sig === lastSig) {
        noProgress += 1;
      } else {
        noProgress = 0;
        lastSig = sig;
      }
      if (noProgress >= stuckSteps) {
        fail(
          `stuck: state unchanged for ${stuckSteps} steps ` +
            `(turn=${s.turn}, phase=${s.phase}, dice=${s.dice})`,
        );
      }

      if (s.turn === "white") {
        if (s.phase === "openingRoll") {
          const open = diceSource.nextOpening();
          const after = await rollAndRead(open, `opening roll [${open}]`);
          R.verifyOpeningRoll(open, after);
          record(`opening roll [${open}]`, after);
          // The server reply is already verified; now prove the page has applied
          // it (updateUI is one synchronous block, so a message match means the
          // click handlers are bound) before the next click.
          await waitPageMessage(after, stepTimeoutMs, `opening roll [${open}]`);
          // If the computer won the opening the page plays that move itself.
          if (after.turn === "black") {
            const back = await waitForComputerDone();
            await finishComputerTurn(back);
          }
        } else if (s.phase === "roll") {
          if (!doubled && s.canDouble) {
            doubled = true;
            await rt.clickDouble(page);
            const ds = await pollFor(
              (ns) => ns.cube.value !== s.cube.value || ns.winner,
              5000,
              "double answered",
            );
            if (ds.winner) {
              record("double declined — white wins", ds);
              continue;
            }
            await rt.dismissModal(page);
            record(`double accepted, cube=${ds.cube.value}`, ds);
          }
          const roll = diceSource.nextRoll("white");
          const q = expand(roll);
          const after = await rollAndRead(q, `roll [${roll}]`);
          R.verifyNormalRoll(q, after);
          record(`roll [${roll}]`, after);
          // The server reply is verified; prove the page applied it before any
          // click. updateUI re-renders the dice and binds source handlers in one
          // synchronous block, and sets #message first.
          await waitPageMessage(after, stepTimeoutMs, `roll [${roll}]`);
          if (after.legalMoves.length === 0) {
            // The page auto-passes ~1s after a no-move roll: queue the
            // computer's dice now, then let the page hand over on its own.
            const bd = diceSource.nextRoll("black");
            await rt.queueDice(baseUrl, expand(bd));
            const back = await waitForComputerDone();
            await finishComputerTurn(back);
          }
        } else if (s.phase === "move") {
          if (s.legalMoves.length === 0) {
            // Safety net: no-progress catches a real stall here.
            record("move phase with no legal moves", s);
          } else {
            const m = pickMove(s);
            const after = await playMove(m, s);
            await waitPageMessage(after, stepTimeoutMs, `move ${m.from}->${m.to}`);
            await checkBoard(after, `after move ${m.from}->${m.to}`);
            record(`move ${m.from}->${m.to} (${m.die})`, after);
            // A won game's turn is over too, and there is no End Turn to press.
            if (after.turnOver && !after.winner) {
              const bd = diceSource.nextRoll("black");
              await rt.queueDice(baseUrl, expand(bd));
              await rt.clickEndTurn(page);
              const back = await waitForComputerDone();
              await finishComputerTurn(back);
            }
          }
        } else if (
          s.phase === "doubleOffered" &&
          s.doubleOfferedBy === "black"
        ) {
          await rt.clickAcceptDouble(page);
          const back = await waitForComputerDone();
          await finishComputerTurn(back);
        } else {
          record(`unexpected white phase ${s.phase}`, s);
        }
      } else {
        const back = await waitForComputerDone();
        await finishComputerTurn(back);
      }
    }

    // Win pop-up + New Game reset.
    const title = await waitForWinPopup(stepTimeoutMs);
    if (!/win/i.test(title)) {
      fail(`winner ${winner} set but win popup not shown (title="${title}")`);
    }
    await rt.clickNewGameModal(page);
    await pollFor(
      (ns) => ns.winner === null && ns.phase === "openingRoll",
      5000,
      "new game reset",
    );

    rssSamples.push({ step: steps, rss: process.memoryUsage().rss });
    return buildResult();
  } catch (e) {
    outcome = "fail";
    failureText = e.message ?? String(e);
    // "setup": the driver's own prerequisites (server boot / port, or the
    // data-testid affordances it reads) were not met — not a build fault.
    // Else the build did not deliver.
    kind =
      // The server, the browser or the page never came up: other checks judge that of
      // every build, and nothing was played here (12-25: our own board "stopped" in a
      // grader rebuild with no step taken, and the reason was thrown away).
      !opened || e?.kind === "setup" || /^HARNESS INFRA/.test(failureText)
        ? "setup"
        : e?.kind === "clock"
          ? "clock"
          : "build";
    if (workDir) {
      if (page) failureArtifacts.screenshot = await captureScreenshot(page, workDir);
      failureArtifacts.stepsFile = writeJson(workDir, "steps.json", stepLog);
      failureArtifacts.diceFile = writeJson(
        workDir,
        "dice-script.json",
        diceSource.getScript(),
      );
    }
    rssSamples.push({ step: steps, rss: process.memoryUsage().rss });
    return buildResult();
  } finally {
    await rt.closeAll(browser, handle, harness);
  }
}

async function captureScreenshot(page, workDir) {
  try {
    fs.mkdirSync(workDir, { recursive: true });
    const p = path.join(workDir, "failure.png");
    await page.screenshot({ path: p, fullPage: false });
    return p;
  } catch {
    return null;
  }
}

function writeJson(workDir, name, obj) {
  try {
    fs.mkdirSync(workDir, { recursive: true });
    const p = path.join(workDir, name);
    fs.writeFileSync(p, JSON.stringify(obj, null, 2));
    return p;
  } catch {
    return null;
  }
}
