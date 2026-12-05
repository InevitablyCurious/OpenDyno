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

export async function playGame(options) {
  const {
    seed = 1,
    targetDir = null, // null = repo golden; else absolute planted-fault dir
    workDir = null, // failure artifacts go here; null = keep nothing
    headless = true,
    maxWallMs = 5 * 60 * 1000,
    stepTimeoutMs = 15000,
    stuckSteps = 20,
    destCap = 0, // force the destination path for the first N moves (both paths exercised)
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
    failureText = null,
    kind = "build";
  let finalState = null;
  const failureArtifacts = { screenshot: null, stepsFile: null, diceFile: null };
  let steps = 0,
    doubled = false,
    lastSig = null,
    noProgress = 0;
  // Which click path played each move, and how many dispatched+verified.
  let movesPlayed = 0,
    destMovesPlayed = 0;
  const paths = {
    hint: { moves: 0, failures: 0 },
    dest: { moves: 0, failures: 0 },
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
    let saw = null;
    while (Date.now() < deadline) {
      saw = await page.locator("#message").textContent().catch(() => null);
      if (saw !== null && saw === expected) return;
      await sleep(50);
    }
    throw new Error(
      `page did not render the state for ${what} within ${timeoutMs}ms ` +
        `(message was ${JSON.stringify(saw)}, expected ${JSON.stringify(expected)})`,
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

  // The hint index for a move: hints are appended one per distinct destination,
  // and selectSource iterates destinations as integer object keys (ascending
  // numerically), so index = position of m.to in the sorted destination list.
  // A move with no rendered hint returns -1 (the caller then uses the
  // destination path — never a fallback, an explicit choice).
  function hintIndexFor(legalMoves, m) {
    const dests = [
      ...new Set(legalMoves.filter((x) => x.from === m.from).map((x) => x.to)),
    ].sort((a, b) => a - b);
    return dests.indexOf(m.to);
  }

  // Click the nth hint at its centre (the app binds DOM onclick on the element,
  // so a real mouse click is what plays the move).
  async function clickHintNth(page, idx) {
    const hint = page.getByTestId("hint").nth(idx);
    const box = await hint.boundingBox();
    if (!box) throw new Error(`runtime: hint #${idx} was not measurable`);
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  }

  // Play one white move on exactly ONE click path — never falling back from one
  // to the other, which would let a build with dead hints pass on its
  // destinations (and vice versa):
  //   "hint" — select the source, click the hint for the CHOSEN destination;
  //   "dest" — select the source, click the destination column / off tray.
  // `destCap` forces the destination path for the first `destCap` moves so a run
  // exercises BOTH paths; a move with no rendered hint (idx < 0) has no choice
  // but the destination. A path that issues no POST /api/move within
  // HINT_TAKE_MS is the fault of that path, and the game stops there.
  async function playMove(m, before) {
    const idx = hintIndexFor(before.legalMoves, m);
    const path = destMovesPlayed < destCap || idx < 0 ? "dest" : "hint";
    let dispatched = false;
    try {
      await rt.clickSource(page, m.from);
      const responded = watchApi("/api/move", HINT_TAKE_MS);
      if (path === "hint") {
        await clickHintNth(page, idx);
      } else {
        await rt.clickDestColumn(page, m.to);
      }
      await responded;
      dispatched = true;
    } catch {
      dispatched = false;
    }
    if (!dispatched) {
      paths[path].failures += 1;
      fail(
        path === "hint"
          ? `move ${m.from}->${m.to} (die ${m.die}) did not take: ` +
              `the hint click issued no POST /api/move (dead hint)`
          : `move ${m.from}->${m.to} (die ${m.die}) did not take: ` +
              `the destination click issued no POST /api/move (dead destination)`,
      );
    }
    try {
      const after = await rt.readState(baseUrl);
      R.assertMoveTook(before, after, m);
      paths[path].moves += 1;
      movesPlayed += 1;
      if (path === "dest") destMovesPlayed += 1;
      return after;
    } catch (e) {
      paths[path].failures += 1;
      throw e;
    }
  }

  async function checkBoard(s, where) {
    const dom = await rt.readDomBoard(page);
    const match = R.boardMatchesState(dom, s);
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
    while (Date.now() < deadline) {
      const s = await rt.readState(baseUrl);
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
    throw new Error(`computer turn timed out after ${stepTimeoutMs}ms`);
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
        fail(
          `global clock exceeded ${maxWallMs}ms (turn=${s?.turn ?? "?"}, phase=${s?.phase ?? "?"})`,
        );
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
            if (after.turnOver) {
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
      e?.kind === "setup" || /^HARNESS INFRA/.test(failureText)
        ? "setup"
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
