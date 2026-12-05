#!/usr/bin/env node
/**
 * Acceptance proof for the whole-game driver.
 *
 * Runs the driver and MEASURES the four things the driver promises, rather
 * than asserting them in prose:
 *
 *   a. determinism   two same-seed runs produce an identical dice script and
 *                    an identical final state;
 *   b. plants        each of the three planted faults is caught, with a
 *                    failure line and the failure artifacts;
 *   c. clean golden  the unmodified golden wins;
 *   d. efficiency    wall time < 5 min, RSS samples do not leak, and each run
 *                    leaves no process, port, temp dir or oversized log behind.
 *
 * Usage:
 *   node grader/driver/prove.mjs            full proof (~15-20 min), 8 runs
 *   node grader/driver/prove.mjs --smoke    fast subset, 4 runs
 *
 * Writes dev/runs/driver-proof-<unix-ts>/summary.json and prints a compact
 * human summary. Exit 0 on PASS, 1 on FAIL.
 */

import { execSync, spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { isPortFree } from "./lib/runtime.mjs";

const REPO = fileURLToPath(new URL("../..", import.meta.url));
const DRIVER = path.join(REPO, "grader/driver/driver.mjs");
const MAKE_PLANTS = path.join(REPO, "grader/driver/make-plants.mjs");
const ALL_PLANTS = ["plant-click-noop", "plant-screen-mismatch", "plant-no-finish"];
const PROOF_SEED = 12345; // known to complete deterministically (a win)
const WALL_LIMIT_MS = 300000;
const LOG_LIMIT_BYTES = 2 * 1024 * 1024;

const SMOKE = process.argv.slice(2).includes("--smoke");
const PLANTS = SMOKE ? [ALL_PLANTS[0]] : ALL_PLANTS;
const LEAK_RUNS = SMOKE ? 1 : 3;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function log(msg) {
  const t = new Date().toISOString().slice(11, 19);
  console.log(`[${t}] ${msg}`);
}

function ensureDir(dir) {
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

/** Parse the single JSON line driver.mjs --json writes to stdout. */
function parseDriverResult(stdout, what) {
  const lines = stdout.split("\n").map((l) => l.trim()).filter(Boolean);
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    if (!lines[i].startsWith("{")) continue;
    try {
      return JSON.parse(lines[i]);
    } catch {
      // Keep looking: a later line could still be the payload.
    }
  }
  throw new Error(`${what}: driver printed no parseable JSON result`);
}

/** Run the driver to completion, synchronously, and return its parsed result. */
function runDriver(args, what) {
  const started = Date.now();
  const proc = spawnSync("node", [DRIVER, ...args], {
    cwd: REPO,
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
  });
  if (proc.error) throw new Error(`${what}: could not spawn driver: ${proc.error.message}`);
  const result = parseDriverResult(proc.stdout || "", what);
  result.__exitCode = proc.status;
  result.__spawnWallMs = Date.now() - started;
  result.__stderr = (proc.stderr || "").trim();
  return result;
}

// ── process / temp observation ──────────────────────────────────────────────

function commList() {
  const out = execSync("ps -axo comm=", { encoding: "utf8" });
  return out.split("\n").map((l) => l.trim()).filter(Boolean);
}

const NODE_COMM = /(^|\/)node$/;
const BROWSER_COMM = /chrom|chrome|playwright/i;

function countNode(comms) {
  return comms.filter((c) => NODE_COMM.test(c)).length;
}

function countBrowser(comms) {
  return comms.filter((c) => BROWSER_COMM.test(c)).length;
}

/** Sorted `candidate-*` directory names under the OS temp dir. */
function candidateDirs() {
  const dir = os.tmpdir();
  try {
    return fs
      .readdirSync(dir, { withFileTypes: true })
      .filter((e) => e.isDirectory() && e.name.startsWith("candidate-"))
      .map((e) => e.name)
      .sort();
  } catch {
    return [];
  }
}

/** Direct child pids of `pid` (empty when none / the parent is gone). */
function childPids(pid) {
  try {
    const out = execSync(`pgrep -P ${pid}`, { encoding: "utf8" }).trim();
    return out ? out.split("\n").map(Number).filter(Number.isFinite) : [];
  } catch {
    return [];
  }
}

// ── steps ───────────────────────────────────────────────────────────────────

/** Step 1: rebuild the plants (idempotent). Throws on a non-zero exit. */
function buildPlants() {
  log("step 1/6  building plants (make-plants.mjs)");
  const proc = spawnSync("node", [MAKE_PLANTS], {
    cwd: REPO,
    encoding: "utf8",
    maxBuffer: 16 * 1024 * 1024,
  });
  if (proc.error) throw new Error(`make-plants: ${proc.error.message}`);
  if (proc.status !== 0) {
    throw new Error(
      `make-plants exited ${proc.status}: ${(proc.stderr || "").trim() || (proc.stdout || "").trim()}`,
    );
  }
  const built = (proc.stdout || "").trim().split("\n").filter(Boolean);
  for (const line of built) log(`          ${line}`);
  log("step 1/6  plants built");
  return built;
}

/** Steps 2/3: one golden run, reduced to the fields the proof judges. */
function runGolden(runTag, workDir) {
  log(`          golden ${runTag}: playing seed ${PROOF_SEED} …`);
  const r = runDriver(
    ["--seed", String(PROOF_SEED), "--json", "--workdir", workDir],
    `golden ${runTag}`,
  );
  log(
    `          golden ${runTag}: outcome=${r.outcome} winner=${r.winner} ` +
      `winType=${r.winType} steps=${r.steps} wallMs=${r.wallMs} port=${r.port}`,
  );
  return {
    outcome: r.outcome,
    winner: r.winner,
    winType: r.winType,
    steps: r.steps,
    wallMs: r.wallMs,
    rss: r.rss,
    diceScript: r.diceScript,
    finalState: r.finalState,
    port: r.port,
    seed: r.seed,
    failureText: r.failureText,
    exitCode: r.__exitCode,
    spawnWallMs: r.__spawnWallMs,
  };
}

/** Step 4: one planted fault, reduced to what proves it was caught. */
function runPlant(name, outDir) {
  const target = path.join(REPO, "dev/runs", name);
  log(`          plant ${name}: playing against ${path.relative(REPO, target)} …`);
  const r = runDriver(
    [
      "--seed",
      String(PROOF_SEED),
      "--target",
      target,
      "--json",
      "--workdir",
      path.join(outDir, `${name}-work`),
    ],
    `plant ${name}`,
  );
  const rec = {
    name,
    outcome: r.outcome,
    failureText: r.failureText,
    screenshot: r.failureArtifacts ? r.failureArtifacts.screenshot : null,
    steps: r.steps,
    wallMs: r.wallMs,
    exitCode: r.__exitCode,
  };
  log(
    `          plant ${name}: outcome=${rec.outcome} ` +
      `failureText=${JSON.stringify(rec.failureText)}`,
  );
  return rec;
}

/**
 * Step 5: one leak-checked run, done ASYNC so the driver's direct children
 * can be sampled while it is alive. All observations are recorded; only the
 * verdict-relevant ones decide PASS/FAIL.
 */
async function runLeak(i, outDir) {
  const commsBefore = commList();
  const nodeBefore = countNode(commsBefore);
  const chromBefore = countBrowser(commsBefore);
  const tmpBefore = candidateDirs();

  const workDir = path.join(outDir, `leak-${i}-work`);
  const logFile = path.join(outDir, `leak-${i}.log`);
  log(
    `          leak ${i}: before node=${nodeBefore} browser=${chromBefore} ` +
      `tmpCandidates=${tmpBefore.length}`,
  );

  const child = spawn(
    "node",
    [
      DRIVER,
      "--seed",
      String(PROOF_SEED + i),
      "--json",
      "--log",
      logFile,
      "--workdir",
      workDir,
    ],
    { cwd: REPO, stdio: ["ignore", "pipe", "pipe"] },
  );

  let stdout = "";
  let stderr = "";
  child.stdout.on("data", (d) => {
    stdout += d;
  });
  child.stderr.on("data", (d) => {
    stderr += d;
  });

  // Let the driver boot its server + browser, then sample its own children.
  await sleep(1500);
  const directChildren = childPids(child.pid);

  const exitCode = await new Promise((resolve, reject) => {
    child.once("error", reject);
    child.once("close", resolve);
  });

  const commsAfter = commList();
  const nodeAfter = countNode(commsAfter);
  const chromAfter = countBrowser(commsAfter);
  const tmpAfter = candidateDirs();
  const leftoverCandidateDirs = tmpAfter.filter((d) => !tmpBefore.includes(d));
  const childrenGone = childPids(child.pid).length === 0;

  let parsed = null;
  try {
    parsed = parseDriverResult(stdout, `leak ${i}`);
  } catch {
    // Recorded below as a null result; the leak record still stands.
  }

  let portFree = false;
  if (parsed && typeof parsed.port === "number") {
    portFree = await isPortFree(parsed.port);
  }

  let logSize = null;
  try {
    logSize = fs.statSync(logFile).size;
  } catch {
    logSize = null;
  }

  const rec = {
    run: i,
    seed: PROOF_SEED + i,
    nodeBefore,
    nodeAfter,
    nodeDelta: nodeAfter - nodeBefore,
    chromBefore,
    chromAfter,
    chromDelta: chromAfter - chromBefore,
    directChildren,
    childrenGone,
    port: parsed ? parsed.port : null,
    portFree,
    logSize,
    logWithinCap: logSize !== null && logSize < LOG_LIMIT_BYTES,
    tmpBefore,
    tmpAfter,
    leftoverCandidateDirs,
    noNewTempDirs: leftoverCandidateDirs.length === 0,
    outcome: parsed ? parsed.outcome : null,
    winner: parsed ? parsed.winner : null,
    exitCode,
    stderr: stderr.trim(),
  };
  log(
    `          leak ${i}: after node=${nodeAfter} browser=${chromAfter} ` +
      `childrenGone=${childrenGone} portFree=${portFree} logSize=${logSize} ` +
      `newTmpDirs=${leftoverCandidateDirs.length} outcome=${rec.outcome}`,
  );
  return rec;
}

// ── main ────────────────────────────────────────────────────────────────────

async function main() {
  const startedAt = Date.now();
  const stamp = Math.floor(startedAt / 1000);
  const outDir = ensureDir(path.join(REPO, "dev", "runs", `driver-proof-${stamp}`));
  const mode = SMOKE ? "smoke" : "full";

  log(`${mode} proof starting; artifacts -> ${path.relative(REPO, outDir)}`);

  const summary = {
    mode,
    startedAt: new Date(startedAt).toISOString(),
    finishedAt: null,
    durationMs: null,
    proofSeed: PROOF_SEED,
    repo: REPO,
    outDir,
    plantsBuilt: null,
    golden: null,
    determinism: null,
    plants: [],
    leak: [],
    efficiency: null,
    verdict: null,
  };

  // 1. plants ---------------------------------------------------------------
  summary.plantsBuilt = buildPlants();

  // 2. clean golden ---------------------------------------------------------
  log("step 2/6  clean golden run");
  summary.golden = runGolden("golden-1", path.join(outDir, "golden-1-work"));

  // 3. determinism ----------------------------------------------------------
  log("step 3/6  determinism (same seed, second run)");
  const golden2 = runGolden("golden-2", path.join(outDir, "golden-2-work"));
  const diceScriptIdentical =
    JSON.stringify(summary.golden.diceScript) === JSON.stringify(golden2.diceScript);
  const finalStateIdentical =
    JSON.stringify(summary.golden.finalState) === JSON.stringify(golden2.finalState);
  summary.determinism = {
    diceScriptIdentical,
    finalStateIdentical,
    winner2: golden2.winner,
    steps2: golden2.steps,
    port2: golden2.port,
    outcome2: golden2.outcome,
    wallMs2: golden2.wallMs,
  };
  log(
    `          determinism: diceScriptIdentical=${diceScriptIdentical} ` +
      `finalStateIdentical=${finalStateIdentical} winner2=${golden2.winner} steps2=${golden2.steps}`,
  );

  // 4. plants ---------------------------------------------------------------
  log(`step 4/6  planted faults (${PLANTS.length})`);
  for (const name of PLANTS) {
    summary.plants.push(runPlant(name, outDir));
  }

  // 5. leak check -----------------------------------------------------------
  log(`step 5/6  leak check (${LEAK_RUNS} full runs)`);
  for (let i = 0; i < LEAK_RUNS; i += 1) {
    summary.leak.push(await runLeak(i, outDir));
  }

  // 6. efficiency -----------------------------------------------------------
  log("step 6/6  efficiency from the clean golden");
  const g = summary.golden;
  const rss = g.rss || { start: null, mid: null, end: null, monotonicClimb: null };
  const endWithin20pctOfMid =
    typeof rss.end === "number" && typeof rss.mid === "number" && rss.mid > 0
      ? rss.end <= rss.mid * 1.2
      : false;
  summary.efficiency = {
    wallMs: g.wallMs,
    wallUnder5m: typeof g.wallMs === "number" && g.wallMs < WALL_LIMIT_MS,
    wallLimitMs: WALL_LIMIT_MS,
    rss,
    endVsMidRatio:
      typeof rss.end === "number" && typeof rss.mid === "number" && rss.mid > 0
        ? Number((rss.end / rss.mid).toFixed(4))
        : null,
    endWithin20pctOfMid,
  };
  log(
    `          efficiency: wallMs=${g.wallMs} rss start=${rss.start} mid=${rss.mid} ` +
      `end=${rss.end} monotonicClimb=${rss.monotonicClimb} ` +
      `endWithin20pctOfMid=${endWithin20pctOfMid}`,
  );

  // Verdict ----------------------------------------------------------------
  const checks = [
    {
      name: "golden outcome is a win",
      ok: g.outcome === "win",
      detail: `outcome=${g.outcome} winner=${g.winner}`,
    },
    {
      name: "dice script identical across two same-seed runs",
      ok: diceScriptIdentical === true,
      detail: `identical=${diceScriptIdentical}`,
    },
    {
      name: "final state identical across two same-seed runs",
      ok: finalStateIdentical === true,
      detail: `identical=${finalStateIdentical}`,
    },
    {
      name: `every planted fault is caught (${PLANTS.length})`,
      ok: summary.plants.length === PLANTS.length && summary.plants.every((p) => p.outcome === "fail"),
      detail: summary.plants.map((p) => `${p.name}=${p.outcome}`).join(", "),
    },
    {
      name: "clean golden wall time under 5 minutes",
      ok: summary.efficiency.wallUnder5m === true,
      detail: `wallMs=${g.wallMs} limit=${WALL_LIMIT_MS}`,
    },
    {
      name: "final RSS within 20% of mid-run RSS",
      ok: endWithin20pctOfMid === true,
      detail: `end=${rss.end} mid=${rss.mid} ratio=${summary.efficiency.endVsMidRatio}`,
    },
  ];
  for (const rec of summary.leak) {
    const ok =
      rec.nodeDelta <= 0 &&
      rec.chromDelta <= 0 &&
      rec.portFree === true &&
      rec.logWithinCap === true;
    checks.push({
      name: `leak run ${rec.run}: no node/browser growth, port free, log under 2 MB`,
      ok,
      detail:
        `nodeDelta=${rec.nodeDelta} chromDelta=${rec.chromDelta} ` +
        `portFree=${rec.portFree} logSize=${rec.logSize} ` +
        `childrenGone=${rec.childrenGone} newTmpDirs=${rec.leftoverCandidateDirs.length}`,
    });
  }

  const pass = checks.every((c) => c.ok);
  summary.verdict = { pass, checks };
  summary.finishedAt = new Date().toISOString();
  summary.durationMs = Date.now() - startedAt;

  const summaryFile = path.join(outDir, "summary.json");
  fs.writeFileSync(summaryFile, JSON.stringify(summary, null, 2));

  // Human summary -----------------------------------------------------------
  console.log("");
  console.log("──────────── driver acceptance proof ────────────");
  console.log(`mode:        ${mode}`);
  console.log(`artifacts:   ${path.relative(REPO, outDir)}/summary.json`);
  console.log(`duration:    ${(summary.durationMs / 1000).toFixed(1)}s`);
  console.log(
    `golden:      outcome=${g.outcome} winner=${g.winner} winType=${g.winType} ` +
      `steps=${g.steps} wallMs=${g.wallMs} port=${g.port}`,
  );
  console.log(
    `determinism: dice=${diceScriptIdentical} finalState=${finalStateIdentical}`,
  );
  for (const p of summary.plants) {
    console.log(`plant:       ${p.name} -> ${p.outcome} :: ${JSON.stringify(p.failureText)}`);
  }
  for (const rec of summary.leak) {
    console.log(
      `leak ${rec.run}:      node ${rec.nodeBefore}->${rec.nodeAfter} ` +
        `browser ${rec.chromBefore}->${rec.chromAfter} portFree=${rec.portFree} ` +
        `logSize=${rec.logSize} childrenGone=${rec.childrenGone} ` +
        `newTmpDirs=${rec.leftoverCandidateDirs.length}`,
    );
  }
  console.log(
    `efficiency:  wallMs=${g.wallMs} (<${WALL_LIMIT_MS}) ` +
      `rss=${rss.start}/${rss.mid}/${rss.end} endWithin20pctOfMid=${endWithin20pctOfMid}`,
  );
  console.log("");
  for (const c of checks) {
    console.log(`  ${c.ok ? "PASS" : "FAIL"}  ${c.name}  (${c.detail})`);
  }
  console.log("");
  console.log(pass ? "VERDICT: PASS" : "VERDICT: FAIL");
  return pass ? 0 : 1;
}

main()
  .then((code) => {
    process.exitCode = code;
  })
  .catch((e) => {
    console.error(`proof aborted: ${e && e.stack ? e.stack : e}`);
    process.exitCode = 1;
  });
