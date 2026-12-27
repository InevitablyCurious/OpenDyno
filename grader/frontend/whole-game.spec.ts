import { test, expect } from "@playwright/test";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

// The whole-game driver plays one complete game through the built app and prints
// one JSON line under --json. It is a leaf: this spec only runs it, times it, and
// maps the result to the F98 gate. The driver boots and tears down its own server,
// browser and temp directory, so this file starts no page or server of its own.

const SPEC_DIR = path.dirname(fileURLToPath(import.meta.url));
const GRADER_DIR = path.resolve(SPEC_DIR, "..");
const DEFAULT_DRIVER = path.resolve(SPEC_DIR, "..", "driver", "driver.mjs");

type DriverResult = {
  outcome?: string;
  kind?: string;
  winner?: string | null;
  wallMs?: number;
  failureText?: string | null;
  stepLog?: Array<{ turn?: string | null; dice?: number[] | null }>;
};

function driverPath(): string {
  const override = (process.env.BENCH_DRIVER ?? "").trim();
  return override ? path.resolve(override) : DEFAULT_DRIVER;
}

function shortReason(reason: unknown): string {
  const text = String(reason ?? "").replace(/\s+/g, " ").trim();
  if (!text) return "unknown reason";
  return text.length > 200 ? `${text.slice(0, 197)}...` : text;
}

/** The driver's result line is JSON; scan stdout backwards for the last one. */
function parseDriverJson(stdout: string): DriverResult | null {
  const lines = String(stdout ?? "").split(/\r?\n/);
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const line = lines[i].trim();
    if (!line.startsWith("{")) continue;
    try {
      return JSON.parse(line) as DriverResult;
    } catch {
      // Not the result line; keep scanning towards the start.
    }
  }
  return null;
}

/** A stop in the computer's turn, or null: what it did and where it stood. */
function theirTurnInWords(failureText: string): string | null {
  // The driver waits for a button to take the computer's double with (driver/game.mjs).
  if (/\bwaiting for getByRole\(.{1,20}name: \/\\baccept/.test(failureText)) {
    return "the computer offered me a double and no button came up to answer it";
  }
  if (!/\bcomputer turn timed out\b/.test(failureText)) return null;
  const taken = /\bonce its double was taken\b/.test(failureText);
  const left = /\bleft=\[([\d,]*)\]/.exec(failureText)?.[1];
  const stood = /\bbefore it rolled\b/.test(failureText)
    ? ": it never rolled"
    : left
      ? `: it stopped with ${left.split(",").join(", ")} still to play`
      : "";
  return `${taken ? "I took the computer's double and it" : "the computer"} never finished its turn${stood}`;
}

/** Turn the driver's failure into a player-voiced "what I saw" phrase. */
function stoppedMessage(result: DriverResult): string {
  const failureText = String(result.failureText ?? "");
  const lastStep = result.stepLog?.length ? result.stepLog[result.stepLog.length - 1] : null;
  const parts: string[] = [];

  // What the computer did after the player's turn is told as that: "on my turn, … the computer
  // never finished its turn" (run 1798242819) said two things at once.
  const theirs = theirTurnInWords(failureText);
  if (theirs) {
    const mine = lastStep?.turn === "white" && Array.isArray(lastStep.dice) && lastStep.dice.length > 0;
    return mine ? `after I rolled ${lastStep.dice!.join(", ")}, ${theirs}` : theirs;
  }

  const turn = lastStep?.turn ?? /\bturn=(white|black)\b/.exec(failureText)?.[1];
  if (turn === "white") {
    parts.push("on my turn");
  } else if (turn === "black") {
    parts.push("on the computer's turn");
  }

  if (lastStep && Array.isArray(lastStep.dice) && lastStep.dice.length > 0) {
    parts.push(`with the dice ${lastStep.dice.join(", ")}`);
  } else {
    const dice = /\bdice=\[([^\]]*)\]/.exec(failureText);
    if (dice) {
      parts.push(`with the dice ${dice[1]}`);
    } else {
      const die = /\bdie (\d+)\b/.exec(failureText);
      if (die) parts.push(`with the die ${die[1]}`);
    }
  }

  const pickedUp = (text: string): string => {
    const on = /\bpicked up the piece on (\d+)\b/.exec(text)?.[1];
    return on ? `my piece on ${on}` : "a piece";
  };
  const differences: Array<[RegExp, string]> = [
    [/\ba move was played by the click\b/, "I clicked a piece to pick it up, and the game played a move instead"],
    // Which piece it was is half of what a player saw: on the bar it is another fault altogether
    // (run 1798226143, a page that takes no click on the bar).
    [/\bno hints appeared when I picked up the piece on 0\b/, "I had a piece on the bar and clicked it, and no hint showed where it could come back in"],
    [/\bno hints appeared\b/, `when I picked up ${pickedUp(failureText)}, the game showed me no move to make`],
    [/\bno POST \/api\/move\b/, "I clicked a piece to move it and it never moved"],
    [/\bno POST \/api\/roll\b/, "I pressed Roll and the dice never came up"],
    [/\bRoll button never became enabled\b/, "it was time to roll and I couldn't press Roll"],
    [/\bEnd Turn button never became enabled\b/, "I'd played my roll and couldn't press End Turn"],
    [/\bscreen disagrees with state\b/, "the board on screen didn't match the game"],
    [/\bstuck: state unchanged\b/, "the game stopped moving"],
    [/\bglobal clock exceeded\b/, "the game went on without ever ending"],
    [/\bpage did not render the state\b/, "the board never caught up with the game"],
    [/\bwin popup not shown\b/, "the game ended but never told me I won"],
    [/\bno white piece on the bar could be clicked\b/, "I had a piece on the bar and couldn't click it"],
    [/\bno hint at destination\b/, "I picked up a piece and no hint came for the point it could go to"],
    [/\bwas not measurable\b/, "the point I went to click wasn't on the screen"],
  ];
  // A failure with no words here is said as it came, never as "the game stopped".
  let difference = `it broke with "${shortReason(failureText)}"`;
  for (const [pattern, phrase] of differences) {
    if (pattern.test(failureText)) {
      difference = phrase;
      break;
    }
  }
  parts.push(difference);

  return parts.join(", ").trim();
}

test("[F98] REQ-WHOLE-GAME — playing a whole game to a winner", () => {
  test.setTimeout(700_000);

  const target = (process.env.BENCH_TARGET ?? "").trim();
  if (!target) {
    test.skip(true, "grader whole-game driver unavailable: " + shortReason("BENCH_TARGET is not set"));
    return;
  }

  const play = (): DriverResult | string => {
    const proc = spawnSync(
      "node",
      [driverPath(), "--seed", "12345", "--target", target, "--json", "--max-wall-ms", "300000"],
      { cwd: GRADER_DIR, encoding: "utf8", maxBuffer: 64 * 1024 * 1024, timeout: 330_000 },
    );
    if (proc.error) return shortReason(proc.error.message ?? String(proc.error));
    return parseDriverJson(proc.stdout ?? "") ?? shortReason((proc.stderr || proc.stdout || "the driver printed no JSON line").toString());
  };
  const why = (r: DriverResult | string): string => (typeof r === "string" ? r : `${r.kind ?? ""} ${shortReason(r.failureText)} (${r.stepLog?.length ?? 0} steps)`);

  // The same game is played again before anything is said of it: the dice are scripted,
  // so a fault of the build comes back, and a hiccup of the player or the machine doesn't
  // (our own board failed one grade in dozens, 12-24 and 12-25). Both reasons are printed.
  // A play that never got going (`setup`, or no answer at all) is no play: it is made again,
  // and never stands for one. Run 1798235249's first play stopped at the bar, its second
  // couldn't start, and the check was skipped: a fault seen once and told to nobody.
  const played = (r: DriverResult | string): r is DriverResult => typeof r !== "string" && String(r.kind ?? "") !== "setup";
  const won = (r: DriverResult | string): boolean => typeof r !== "string" && String(r.outcome) === "win";
  let result = play();
  let faults = 0;
  for (let plays = 1; !won(result) && plays < 5; plays++) {
    console.log(`[F98] whole-game driver, play ${plays}: ` + why(result));
    // The same dice give the same long game: another play has nothing to add.
    if (typeof result !== "string" && result.kind === "clock") break;
    if (played(result) && ++faults === 2) break;
    result = play();
  }
  if (typeof result === "string") {
    test.skip(true, "grader whole-game driver unavailable: " + result);
    return;
  }

  const outcome = String(result.outcome ?? "");
  const wallMs = Number(result.wallMs ?? 0);
  console.log("[F98] whole-game driver: outcome=" + outcome + " wallMs=" + wallMs);

  if (outcome === "win") {
    return;
  }

  if (outcome !== "fail") {
    test.skip(true, "grader whole-game driver unavailable: " + shortReason("unexpected outcome " + outcome));
    return;
  }

  // A setup problem means the driver could not play for a grader-ish reason (no test
  // ids, the driver could not start, unreadable state) — never a build fault. Skip it
  // (not graded, not_run) rather than telling the player a line about a game never played.
  const kind = String(result.kind ?? "");
  if (kind === "setup") {
    test.skip(
      true,
      "grader whole-game driver setup problem: " +
        shortReason(result.failureText ?? "the driver could not set up the game"),
    );
    return;
  }

  const failureText = String(result.failureText ?? "");
  // How long a game lasts is no fault, and nothing the build should hear of: it is ours to look into.
  expect(kind === "clock" ? failureText : "", "[setup] [needs: F62 F77] the whole game was still being played when our clock ran out").toBe("");
  if (/\bgame cannot finish\b/.test(failureText)) {
    expect(result.outcome, "[aspect: unfinished] I took my last piece off the board and the game never ended").toBe("win");
    return;
  }

  expect(result.outcome, "[aspect: stopped] " + stoppedMessage(result)).toBe("win");
});
