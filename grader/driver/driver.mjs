#!/usr/bin/env node
// CLI for the whole-game driver.
//
//   node grader/driver/driver.mjs [--seed N] [--target DIR] [--json]
//                                 [--workdir DIR] [--headless 0|1]
//                                 [--max-wall-ms MS] [--dest-cap N] [--log FILE]
//
// Defaults: seed = random 1..2^31, headless on, --max-wall-ms 300000,
// --dest-cap 0 (every move on the hint path; N > 0 exercises the destination
// path for the first N moves, so both paths are covered in one run).
// --json prints exactly one line (JSON.stringify(result)) and exits 0 on a win,
// 1 otherwise. Without --json it prints a human summary plus every die drawn.
// --log mirrors the human summary to FILE, truncated at start and capped at
// 2 MB by keeping only the last ~1 MB.

import { playGame } from "./game.mjs";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const LOG_CAP = 2 * 1024 * 1024;
const LOG_KEEP = 1 * 1024 * 1024;

function parseArgs(argv) {
  const out = {
    seed: null,
    target: null,
    json: false,
    workdir: null,
    headless: true,
    maxWallMs: 300000,
    destCap: 0,
    log: null,
    help: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    const value = () => {
      const v = argv[i + 1];
      if (v === undefined) throw new Error(`missing value for ${arg}`);
      i += 1;
      return v;
    };
    switch (arg) {
      case "--seed":
        out.seed = Number(value());
        break;
      case "--target":
        out.target = value();
        break;
      case "--json":
        out.json = true;
        break;
      case "--workdir":
        out.workdir = value();
        break;
      case "--headless":
        out.headless = value() !== "0";
        break;
      case "--max-wall-ms":
        out.maxWallMs = Number(value());
        break;
      case "--dest-cap":
        out.destCap = Number(value());
        break;
      case "--log":
        out.log = value();
        break;
      case "-h":
      case "--help":
        out.help = true;
        break;
      default:
        throw new Error(`unknown argument: ${arg}`);
    }
  }
  return out;
}

function humanSummary(result, workDirOnFail) {
  const lines = [];
  lines.push(`outcome: ${result.outcome}`);
  lines.push(`winner: ${result.winner}`);
  lines.push(`winType: ${result.winType}`);
  lines.push(`seed: ${result.seed}`);
  lines.push(`steps: ${result.steps}`);
  lines.push(`wallMs: ${result.wallMs}`);
  lines.push(`port: ${result.port}`);
  lines.push("dice script:");
  for (const r of result.diceScript) {
    lines.push(`  ${r.tag} [${r.dice.join(",")}]`);
  }
  const rss = result.rss || {};
  lines.push(
    `rss: start=${rss.start} mid=${rss.mid} end=${rss.end} ` +
      `monotonicClimb=${rss.monotonicClimb}`,
  );
  lines.push(`finalState: ${JSON.stringify(result.finalState)}`);
  if (result.failureText) lines.push(`failureText: ${result.failureText}`);
  if (result.failureArtifacts) {
    lines.push(`failureArtifacts: ${JSON.stringify(result.failureArtifacts)}`);
  }
  if (workDirOnFail) lines.push(`workdir: ${workDirOnFail}`);
  return lines.join("\n");
}

// Append, then keep the file bounded: over 2 MB, rewrite the last ~1 MB only.
function cappedAppend(file, text) {
  fs.appendFileSync(file, text);
  try {
    if (fs.statSync(file).size > LOG_CAP) {
      const whole = fs.readFileSync(file, "utf8");
      fs.writeFileSync(file, whole.slice(Math.max(0, whole.length - LOG_KEEP)));
    }
  } catch {
    // Logging must never take the run down.
  }
}

async function main() {
  let args;
  try {
    args = parseArgs(process.argv.slice(2));
  } catch (e) {
    console.error(String(e.message ?? e));
    process.exitCode = 1;
    return;
  }
  if (args.help) {
    console.log(
      "usage: node grader/driver/driver.mjs [--seed N] [--target DIR] [--json] " +
        "[--workdir DIR] [--headless 0|1] [--max-wall-ms MS] [--dest-cap N] " +
        "[--log FILE]",
    );
    return;
  }

  const seed = args.seed == null ? 1 + Math.floor(Math.random() * 0x7fffffff) : args.seed;
  if (!Number.isFinite(seed)) {
    console.error(`invalid --seed: ${args.seed}`);
    process.exitCode = 1;
    return;
  }
  if (!Number.isFinite(args.maxWallMs) || args.maxWallMs <= 0) {
    console.error(`invalid --max-wall-ms: ${args.maxWallMs}`);
    process.exitCode = 1;
    return;
  }
  if (!Number.isInteger(args.destCap) || args.destCap < 0) {
    console.error(
      `invalid --dest-cap: ${args.destCap} (expected an integer >= 0)`,
    );
    process.exitCode = 1;
    return;
  }

  let workDir = args.workdir;
  let autoWorkDir = false;
  if (!workDir) {
    workDir = fs.mkdtempSync(path.join(os.tmpdir(), "driver-"));
    autoWorkDir = true;
  }

  if (args.log) {
    try {
      fs.mkdirSync(path.dirname(path.resolve(args.log)), { recursive: true });
      fs.writeFileSync(args.log, ""); // truncate at the start of the run
    } catch (e) {
      console.error(`cannot open --log ${args.log}: ${e.message ?? e}`);
      process.exitCode = 1;
      return;
    }
  }

  const result = await playGame({
    seed,
    targetDir: args.target,
    workDir,
    headless: args.headless,
    maxWallMs: args.maxWallMs,
    destCap: args.destCap,
  });

  const failed = result.outcome !== "win";
  const summary = humanSummary(result, failed ? workDir : null);

  if (args.json) {
    process.stdout.write(`${JSON.stringify(result)}\n`);
  } else {
    console.log(summary);
  }
  if (args.log) cappedAppend(args.log, `${summary}\n`);

  // A scratch directory created here is discarded on success; on failure it is
  // left in place (its path is printed above) so the artifacts survive.
  if (autoWorkDir && !failed) {
    try {
      fs.rmSync(workDir, { recursive: true, force: true });
    } catch {
      // Best-effort cleanup.
    }
  }

  process.exitCode = failed ? 1 : 0;
}

await main();
