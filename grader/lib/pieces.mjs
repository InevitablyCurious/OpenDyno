// The pieces phase: the checks that judge the board while it is built one piece at a time (grader/pieces/).
// They never wait for a part a later piece brings, so they can judge a page that isn't finished; the frontend
// phase's can't. Read like the frontend phase, with one thing more: a check may answer "we can't tell".
import { MATCHER, announceGateSet, spawnPhase } from "../report.mjs";
import { playwrightGateResults, runnerFailureObserved } from "../gate-results.mjs";
import { frontendFailureMessages, specFailed } from "./frontend.mjs";
import { stallCheckFor, stallObserved } from "./stall.mjs";
import {
  collectPlaywrightSpecs,
  dedupeProblems,
  dedupeStrings,
  extractPlaywrightRunError,
  firstNonEmptyLine,
  parseJsonObject,
  safeProblem,
  stripAnsi,
  truncate,
} from "./parse.mjs";

export async function runPiecesPhase() {
  announceGateSet("pieces");
  const run = await spawnPhase("pieces", "npx", [
    "playwright",
    "test",
    "--config",
    "playwright.pieces.config.ts",
    "--project=chromium",
    "--reporter=json",
  ]);

  const problems = [];
  const failedGates = [];
  const cannotTell = [];
  const report = parseJsonObject(run.stdout);

  if (report) {
    const specs = collectPlaywrightSpecs(report.suites);
    for (const spec of specs) {
      if (!specFailed(spec)) {
        continue;
      }

      const check = String(spec.title || "pieces:unknown").trim() || "pieces:unknown";
      const found = frontendFailureMessages(spec);
      const messages = found.length ? found : [extractPlaywrightRunError(report) || "pieces gate failed"];
      for (const message of messages) {
        // "We can't tell" is for the operator: never a problem, so never told.
        const doubt = /\[cannot-tell\]\s*(.*)/.exec(stripAnsi(message).split("\n")[0]);
        if (doubt) {
          cannotTell.push({ check: /^\[(\w+)\]/.exec(check)?.[1] ?? check, observed: doubt[1].trim() });
          continue;
        }
        problems.push(safeProblem(check, "gate passes", truncate(stripAnsi(message), 400)));
        failedGates.push(check);
      }
    }
  }

  // Same shape as the frontend abort: nonzero exit, no failing test and no cannot-tell, so the phase did
  // not finish and its unreached gates are unmeasured, not failed.
  const aborted = !run.ok && problems.length === 0 && cannotTell.length === 0;
  if (aborted) {
    const runError = stripAnsi(String(extractPlaywrightRunError(report) ?? "")).trim();
    const observed = runError
      ? truncate(firstNonEmptyLine(runError), 400)
      : runnerFailureObserved("pieces", run);
    problems.push(safeProblem("pieces:boot", "pieces gates execute and pass", observed));
    failedGates.push("pieces:boot");
  }

  process.stderr.write(
    `[report] phase=pieces status=${run.ok ? "pass" : "fail"} problems=${problems.length}\n`,
  );
  if (run.timedOut) {
    const stall = stallCheckFor("pieces");
    problems.push(safeProblem(stall, "the game keeps responding", stallObserved(run.elapsedMs)));
    failedGates.push(stall);
  }

  const uniqueFailedGates = dedupeStrings(failedGates);
  return {
    passed: run.ok,
    problems: dedupeProblems(problems),
    failedGates: uniqueFailedGates,
    gateResults: playwrightGateResults(report, MATCHER),
    aborted,
    timedOut: run.timedOut === true,
    skipped: run.skipped === true,
    cannotTell,
  };
}
