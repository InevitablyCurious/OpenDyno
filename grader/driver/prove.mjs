#!/usr/bin/env node
/**
 * Acceptance proof for the whole-game driver's three-affordance rotation.
 *
 * Runs the driver and MEASURES what the driver promises, rather than asserting
 * it in prose:
 *
 *   a. plants        make-plants builds all nine plants; the two diagnostic
 *                    plants (stale hint, wrong destination) are pinned in P5/P6;
 *   b. golden        one seed-12345 game wins by rotating through ALL THREE
 *                    click affordances (hint, triangle, rectangle) with no
 *                    per-affordance failure;
 *   c. determinism   a second same-seed run draws the identical dice script,
 *                    reaches the identical final state and plays the identical
 *                    per-affordance counts;
 *   d. diagnosis     each affordance plant is caught with the right structured
 *                    diagnosis (which affordances still work, which are dead);
 *   e. other plants  screen-mismatch and no-finish are still caught;
 *   f. jerry         the variant build is re-run and its diagnosis reported
 *                    (reported, never gated: its state is unknown);
 *   g. leaks         a run leaves no child process, no bound port and no temp
 *                    dir behind on the CLEAN, FAILURE, TIMEOUT and SIGTERM
 *                    paths;
 *   h. efficiency    the clean golden's wall time and RSS stay in budget.
 *
 * Usage:
 *   node grader/driver/prove.mjs            full proof, many runs
 *   node grader/driver/prove.mjs --smoke    golden once + P1-P6 + clean leak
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

const GOLDEN_SEED = 12345; // known to complete deterministically (a win)
const AFFORDANCES = ["hint", "triangle", "rect"];
// Everything make-plants.mjs must rebuild, in its own order.
const NINE_PLANTS = [
  "plant-click-noop",
  "plant-dead-hints",
  "plant-dead-dest",
  "plant-no-testids",
  "plant-screen-mismatch",
  "plant-no-finish",
  "plant-no-hints",
  "plant-stale-hint",
  "plant-wrong-dest",
];
// Affordance plants: each breaks a different subset of the three click paths.
const AFFORDANCE_PLANTS = [
  "plant-dead-dest",
  "plant-dead-hints",
  "plant-no-hints",
  "plant-click-noop",
  "plant-stale-hint",
  "plant-wrong-dest",
];
// Faults unrelated to the affordances; the driver must still catch them.
const EXTRA_PLANTS = ["plant-screen-mismatch", "plant-no-finish"];

// Jerry's variant build: re-run and REPORTED, never gated (its state is unknown).
const JERRY_TARGET =
  "/Users/jerrysmith/Desktop/OpenDyno/runs/1796414639/local/local-llm-proxy/omlx/" +
  "qwen3-6-35b-a3b-bench/variantA/cell-0000/worktree";

const WALL_LIMIT_MS = 300000;
const TIMEOUT_MAX_WALL_MS = 1200; // forces the driver's own global-clock failure
const SIGNAL_KILL_AFTER_MS = 3000; // server + browser are up by then
const SETTLE_LIMIT_MS = 15000; // bounded wait for teardown; a real leak still fails
const PORT_FREE_LIMIT_MS = 5000;
const BOOT_LIMIT_MS = 20000; // the SIGTERM run must confirm the driver booted
const BOOT_SETTLE_MS = 1200; // browser detected -> page open + cleanup hook in place

const SMOKE = process.argv.slice(2).includes("--smoke");

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function log(msg) {
  const t = new Date().toISOString().slice(11, 19);
  console.log(`[${t}] ${msg}`);
}

function ensureDir(dir) {
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

/** "hint 12/0  triangle 11/0  rect 10/0" — moves/failures per affordance. */
function fmtCounts(paths) {
  return AFFORDANCES.map(
    (a) => `${a} ${paths?.[a]?.moves ?? 0}/${paths?.[a]?.failures ?? 0}`,
  ).join("  ");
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

/** Whether `pid` still exists (signal 0). */
function pidAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

/** The executable path of `pid` ("" when it is already gone). */
function commOf(pid) {
  try {
    return execSync(`ps -p ${pid} -o comm=`, {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
    }).trim();
  } catch {
    return "";
  }
}

/**
 * TCP ports the given pids are LISTENING on. Used only by the SIGTERM run: a
 * killed driver never prints its result, so its server port has to be learned
 * from the live socket rather than guessed (no port is ever hard-coded).
 */
function listeningPortsOf(pids) {
  if (!pids.length) return [];
  try {
    const out = execSync(
      `lsof -nP -iTCP -sTCP:LISTEN -a -p ${pids.join(",")} -F n`,
      { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] },
    );
    const ports = new Set();
    for (const line of out.split("\n")) {
      if (!line.startsWith("n")) continue;
      const m = /:(\d+)$/.exec(line.trim());
      if (m) ports.add(Number(m[1]));
    }
    return [...ports].sort((a, b) => a - b);
  } catch {
    return []; // lsof exits non-zero when no descriptor matches
  }
}

/**
 * The driver's server port: the candidate that answers the driver's own
 * POST /api/state. A listener that does not answer is not the driver's server.
 */
async function probeDriverPort(ports) {
  for (const port of ports) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/api/state`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: "{}",
        signal: AbortSignal.timeout(1500),
      });
      if (!res.ok) continue;
      const state = await res.json();
      if (state && (Array.isArray(state.points) || typeof state.phase === "string")) {
        return port;
      }
    } catch {
      // Not this one (or already gone); try the next.
    }
  }
  return null;
}

// ── steps ───────────────────────────────────────────────────────────────────

/** Step 1: rebuild the plants (idempotent). Throws on a non-zero exit. */
function buildPlants() {
  log("step 1/8  building plants (make-plants.mjs)");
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
  const lines = (proc.stdout || "").trim().split("\n").filter(Boolean);
  for (const line of lines) log(`          ${line}`);
  return lines;
}

/**
 * Steps 2/3: one golden run, returned IN FULL (the driver's whole parsed
 * result), because determinism compares the dice script, the final state and
 * the per-affordance counts of two such results.
 */
function runGolden(tag, workDir) {
  log(`          golden ${tag}: playing seed ${GOLDEN_SEED} …`);
  const r = runDriver(
    ["--seed", String(GOLDEN_SEED), "--json", "--workdir", workDir],
    `golden ${tag}`,
  );
  log(
    `          golden ${tag}: outcome=${r.outcome} winner=${r.winner} ` +
      `winType=${r.winType} steps=${r.steps} moves=${r.movesPlayed} ` +
      `wallMs=${r.wallMs} port=${r.port}`,
  );
  log(`          golden ${tag}: affordances ${fmtCounts(r.paths)} (moves/failures)`);
  return r;
}

/** Step 4/5: one planted fault, reduced to what proves it was caught. */
function runPlant(name, outDir) {
  const target = path.join(REPO, "dev/runs", name);
  log(`          plant ${name}: playing against ${path.relative(REPO, target)} …`);
  const r = runDriver(
    [
      "--seed",
      String(GOLDEN_SEED),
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
    diagnosis: r.diagnosis ?? null,
    steps: r.steps,
    wallMs: r.wallMs,
    exitCode: r.__exitCode,
  };
  log(
    `          plant ${name}: outcome=${rec.outcome} failureText=${JSON.stringify(rec.failureText)}` +
      (rec.diagnosis
        ? ` diagnosis=${JSON.stringify(rec.diagnosis)}`
        : ""),
  );
  return rec;
}

/** Step 6: Jerry's variant build — re-run and reported, never gated. */
function runJerry(outDir) {
  log(`          jerry: playing against the variant build (reported, not gated) …`);
  const r = runDriver(
    [
      "--target",
      JERRY_TARGET,
      "--seed",
      String(GOLDEN_SEED),
      "--json",
      "--workdir",
      path.join(outDir, "jerry-work"),
    ],
    "jerry build",
  );
  const rec = {
    target: JERRY_TARGET,
    outcome: r.outcome,
    winner: r.winner,
    failureText: r.failureText,
    diagnosis: r.diagnosis ?? null,
    steps: r.steps,
    wallMs: r.wallMs,
    exitCode: r.__exitCode,
  };
  log(
    `          jerry: outcome=${rec.outcome} winner=${rec.winner} steps=${rec.steps} ` +
      `wallMs=${rec.wallMs} failureText=${JSON.stringify(rec.failureText)}`,
  );
  log(`          jerry: diagnosis=${JSON.stringify(rec.diagnosis)}`);
  return rec;
}

/**
 * Step 7: one leak-checked run, done ASYNC so the driver's own children can be
 * sampled while it is alive. The four kinds differ only in how the run ends:
 *
 *   clean    the golden wins and exits on its own;
 *   failure  the run fails on move 1 and exits on its own;
 *   timeout  the driver's own global clock aborts the run;
 *   signal   SIGTERM is sent to the driver's own spawned pid (never a port);
 *            its shutdown hook must close the browser and kill the server.
 *
 * Every observation is recorded; one check per run decides PASS/FAIL.
 */
async function runLeak(kind, spec, outDir) {
  const tag = `leak ${kind}`;
  const workDir = path.join(outDir, `leak-${kind}-work`);
  const logFile = path.join(outDir, `leak-${kind}.log`);

  const commsBefore = commList();
  const nodeBefore = countNode(commsBefore);
  const chromBefore = countBrowser(commsBefore);
  const tmpBefore = candidateDirs();
  log(
    `          ${tag}: before node=${nodeBefore} browser=${chromBefore} ` +
      `tmpCandidates=${tmpBefore.length}`,
  );

  const child = spawn(
    "node",
    [DRIVER, ...spec.args, "--json", "--workdir", workDir, "--log", logFile],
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
  const closed = new Promise((resolve, reject) => {
    child.once("error", reject);
    child.once("close", (code, signal) => resolve({ code, signal }));
  });

  // The SIGTERM run is killed mid-game, so it never prints a result: learn the
  // port from the live listener and remember which children must die with it.
  let observedChildren = [];
  let port = null;
  if (spec.killAfterMs) {
    await sleep(spec.killAfterMs);
    // SIGTERM must land on the driver's shutdown path, so wait until the run is
    // genuinely booted (server answering AND a browser child launched) instead
    // of trusting the clock alone; then let page-open and the cleanup hook
    // registration finish before the signal.
    const bootDeadline = Date.now() + BOOT_LIMIT_MS;
    let booted = false;
    for (;;) {
      observedChildren = childPids(child.pid);
      port = await probeDriverPort(listeningPortsOf(observedChildren));
      booted =
        port !== null && observedChildren.some((pid) => BROWSER_COMM.test(commOf(pid)));
      if (booted || Date.now() > bootDeadline) break;
      await sleep(250);
    }
    await sleep(BOOT_SETTLE_MS);
    observedChildren = childPids(child.pid);
    log(
      `          ${tag}: pid=${child.pid} booted=${booted} ` +
        `children=[${observedChildren.join(",")}] port=${port}; sending SIGTERM`,
    );
    child.kill("SIGTERM");
  }

  const exit = await closed;

  // Teardown is asynchronous (browser close, server kill). Sample until the
  // counts are back at or below the baseline — bounded, so a real leak fails
  // instead of hanging.
  const settleStart = Date.now();
  let commsAfter = commList();
  let nodeAfter = countNode(commsAfter);
  let chromAfter = countBrowser(commsAfter);
  while (
    (nodeAfter > nodeBefore || chromAfter > chromBefore) &&
    Date.now() - settleStart < SETTLE_LIMIT_MS
  ) {
    await sleep(250);
    commsAfter = commList();
    nodeAfter = countNode(commsAfter);
    chromAfter = countBrowser(commsAfter);
  }
  const settleMs = Date.now() - settleStart;

  const tmpAfter = candidateDirs();
  const leftoverCandidateDirs = tmpAfter.filter((d) => !tmpBefore.includes(d));

  let parsed = null;
  try {
    parsed = parseDriverResult(stdout, tag);
  } catch {
    // The signal run prints no result; recorded as null on purpose.
  }
  if (typeof port !== "number" && parsed && typeof parsed.port === "number") {
    port = parsed.port;
  }

  let portFree = false;
  if (typeof port === "number") {
    const deadline = Date.now() + PORT_FREE_LIMIT_MS;
    do {
      portFree = await isPortFree(port);
      if (portFree) break;
      await sleep(200);
    } while (Date.now() < deadline);
  }

  const directChildren = childPids(child.pid);
  const survivors = observedChildren.filter(pidAlive);
  const childrenGone = directChildren.length === 0 && survivors.length === 0;

  const rec = {
    kind,
    nodeBefore,
    nodeAfter,
    nodeDelta: nodeAfter - nodeBefore,
    chromBefore,
    chromAfter,
    chromDelta: chromAfter - chromBefore,
    childrenGone,
    port,
    portFree,
    noNewTempDirs: leftoverCandidateDirs.length === 0,
    outcome: parsed ? parsed.outcome : null,
    settleMs,
    directChildren,
    survivors,
    leftoverCandidateDirs,
    exitCode: exit.code,
    signal: exit.signal,
    failureText: parsed ? parsed.failureText : null,
    stderr: stderr.trim(),
  };
  log(
    `          ${tag}: after node=${nodeAfter} browser=${chromAfter} ` +
      `childrenGone=${childrenGone} portFree=${portFree} ` +
      `newTmpDirs=${leftoverCandidateDirs.length} outcome=${rec.outcome} ` +
      `exit=${rec.exitCode}/${rec.signal} settleMs=${settleMs}`,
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
    proofSeed: GOLDEN_SEED,
    repo: REPO,
    outDir,
    plantsBuilt: null,
    golden: null,
    determinism: null,
    plants: [],
    jerry: null,
    leak: [],
    efficiency: null,
    verdict: null,
  };

  const checks = [];
  // A skipped check cannot fail the verdict; it is marked so the record shows
  // the proof did not measure that promise in this mode.
  const check = (name, ok, detail, skipped = false) => {
    checks.push({
      name,
      ok: skipped ? true : ok === true,
      detail,
      ...(skipped ? { skipped: true } : {}),
    });
  };
  const skippedDetail = "skipped in --smoke";

  // 1. plants ---------------------------------------------------------------
  const builtLines = buildPlants();
  summary.plantsBuilt = builtLines;
  {
    const builtNames = new Set();
    for (const line of builtLines) {
      if (!line.startsWith("built ")) continue;
      for (const name of NINE_PLANTS) {
        if (line.includes(`dev/runs/${name}`)) builtNames.add(name);
      }
    }
    const missing = NINE_PLANTS.filter((n) => !builtNames.has(n));
    check(
      `make-plants built all ${NINE_PLANTS.length} plants (incl. plant-no-hints)`,
      missing.length === 0,
      `built=${builtNames.size}/${NINE_PLANTS.length}${missing.length ? ` missing=${missing.join(",")}` : ""}`,
    );
  }

  // 2. clean golden ---------------------------------------------------------
  log("step 2/8  clean golden run (seed 12345, repo golden)");
  const g = runGolden("golden-1", path.join(outDir, "golden-1-work"));
  summary.golden = g;
  const gp = g.paths || {};

  check(
    "golden outcome is a win",
    g.outcome === "win",
    `outcome=${g.outcome} winner=${g.winner} steps=${g.steps}`,
  );
  check(
    "golden plays the whole game through all three affordances (hint + triangle + rectangle)",
    AFFORDANCES.every(
      (a) => (gp[a]?.moves ?? 0) > 0 && (gp[a]?.failures ?? 0) === 0,
    ),
    `moves/failures ${fmtCounts(gp)}`,
  );

  // 3. determinism ----------------------------------------------------------
  log("step 3/8  determinism (same seed, second run)");
  let determinism = { skipped: true };
  if (!SMOKE) {
    const g2 = runGolden("golden-2", path.join(outDir, "golden-2-work"));
    const g2p = g2.paths || {};
    determinism = {
      skipped: false,
      diceScriptIdentical: JSON.stringify(g.diceScript) === JSON.stringify(g2.diceScript),
      finalStateIdentical: JSON.stringify(g.finalState) === JSON.stringify(g2.finalState),
      perAffordanceIdentical: AFFORDANCES.every(
        (a) =>
          (gp[a]?.moves ?? -1) === (g2p[a]?.moves ?? -2) &&
          (gp[a]?.failures ?? -1) === (g2p[a]?.failures ?? -2),
      ),
      counts1: AFFORDANCES.reduce(
        (o, a) => ({ ...o, [a]: { ...(gp[a] ?? { moves: 0, failures: 0 }) } }),
        {},
      ),
      winner2: g2.winner,
      steps2: g2.steps,
      outcome2: g2.outcome,
      wallMs2: g2.wallMs,
      port2: g2.port,
      counts2: AFFORDANCES.reduce(
        (o, a) => ({ ...o, [a]: { ...(g2p[a] ?? { moves: 0, failures: 0 }) } }),
        {},
      ),
      run2: g2,
    };
    log(
      `          determinism: dice=${determinism.diceScriptIdentical} ` +
        `finalState=${determinism.finalStateIdentical} ` +
        `perAffordance=${determinism.perAffordanceIdentical} ` +
        `winner2=${g2.winner} steps2=${g2.steps} port2=${g2.port}`,
    );
    log(`          determinism: run-2 affordances ${fmtCounts(g2p)} (moves/failures)`);
  }
  summary.determinism = determinism;
  check(
    "dice script identical across two same-seed runs",
    determinism.diceScriptIdentical === true,
    SMOKE ? skippedDetail : `identical=${determinism.diceScriptIdentical}`,
    SMOKE,
  );
  check(
    "final state identical across two same-seed runs",
    determinism.finalStateIdentical === true,
    SMOKE ? skippedDetail : `identical=${determinism.finalStateIdentical}`,
    SMOKE,
  );
  check(
    "per-affordance counts identical across two same-seed runs",
    determinism.perAffordanceIdentical === true,
    SMOKE
      ? skippedDetail
      : `run1 ${fmtCounts(gp)} | run2 ${fmtCounts(determinism.run2.paths)}`,
    SMOKE,
  );

  // 4. affordance plants P1-P6 ----------------------------------------------
  log(`step 4/8  affordance plants (${AFFORDANCE_PLANTS.join(", ")})`);
  for (const name of AFFORDANCE_PLANTS) summary.plants.push(runPlant(name, outDir));

  const plantByName = new Map(summary.plants.map((p) => [p.name, p]));
  const alternativesOf = (name) => plantByName.get(name)?.diagnosis?.alternatives ?? {};
  const plantDetail = (name) => {
    const p = plantByName.get(name);
    return (
      `outcome=${p?.outcome} alternatives=${JSON.stringify(p?.diagnosis?.alternatives ?? null)} ` +
      `failureText=${JSON.stringify(p?.failureText)}`
    );
  };

  {
    // P1: the hint path works, both destination paths are dead. Which of the
    // two failed is not fixed — the alternatives map carries the answer.
    const a = alternativesOf("plant-dead-dest");
    const p = plantByName.get("plant-dead-dest");
    check(
      "P1 plant-dead-dest: hint works, triangle and rectangle are diagnosed dead",
      p?.outcome === "fail" && a.hint === "ok" && a.triangle === "fail" && a.rect === "fail",
      plantDetail("plant-dead-dest"),
    );
  }
  {
    // P2: the hint path is dead, both destination paths work.
    const a = alternativesOf("plant-dead-hints");
    const p = plantByName.get("plant-dead-hints");
    check(
      "P2 plant-dead-hints: hint is diagnosed dead, triangle and rectangle work",
      p?.outcome === "fail" && a.hint === "fail" && a.triangle === "ok" && a.rect === "ok",
      plantDetail("plant-dead-hints"),
    );
  }
  {
    // P3: no hint is ever drawn on pick-up — the pick-up itself fails first.
    const p = plantByName.get("plant-no-hints");
    check(
      "P3 plant-no-hints: caught as 'no hints appeared'",
      p?.outcome === "fail" && /no hints appeared/i.test(String(p?.failureText ?? "")),
      plantDetail("plant-no-hints"),
    );
  }
  {
    // P4: every click is inert — all three affordances are diagnosed dead.
    const a = alternativesOf("plant-click-noop");
    const p = plantByName.get("plant-click-noop");
    check(
      "P4 plant-click-noop: all three affordances are diagnosed dead",
      p?.outcome === "fail" && a.hint === "fail" && a.triangle === "fail" && a.rect === "fail",
      plantDetail("plant-click-noop"),
    );
  }
  {
    // P5: a hint left over from an earlier move stays on the board, sits on the
    // source column the driver clicks, and replays its old move — the failure
    // must NAME the stale hint and the move it replayed.
    const p = plantByName.get("plant-stale-hint");
    const text = String(p?.failureText ?? "");
    check(
      "P5 plant-stale-hint: the stale hint is named and its replayed move reported",
      p?.outcome === "fail" &&
        /left over from an earlier move/.test(text) &&
        /took the click/.test(text) &&
        /it played \d+->\d+/.test(text),
      plantDetail("plant-stale-hint"),
    );
  }
  {
    // P6: the hint plays the chosen move; the destination column (triangle AND
    // rectangle both click the point column) plays a different legal move.
    const a = alternativesOf("plant-wrong-dest");
    const p = plantByName.get("plant-wrong-dest");
    check(
      "P6 plant-wrong-dest: hint works, triangle and rectangle played wrong moves",
      p?.outcome === "fail" &&
        a.hint === "ok" &&
        a.triangle === "wrong-move" &&
        a.rect === "wrong-move",
      plantDetail("plant-wrong-dest"),
    );
  }

  // 5. additional plants still caught ---------------------------------------
  log(`step 5/8  additional plants (${EXTRA_PLANTS.join(", ")})`);
  if (SMOKE) {
    check(
      "plant-screen-mismatch and plant-no-finish are still caught",
      true,
      skippedDetail,
      true,
    );
  } else {
    const extra = EXTRA_PLANTS.map((name) => runPlant(name, outDir));
    summary.plants.push(...extra);
    check(
      "plant-screen-mismatch and plant-no-finish are still caught",
      extra.every((p) => p.outcome === "fail"),
      extra.map((p) => `${p.name}=${p.outcome}`).join(", "),
    );
  }

  // 6. Jerry's build — report, never gate ------------------------------------
  log("step 6/8  jerry's variant build (reported, never gated)");
  if (SMOKE) {
    check("jerry's build is re-run and its diagnosis reported", true, skippedDetail, true);
  } else {
    summary.jerry = runJerry(outDir);
    check(
      "jerry's build is re-run and its diagnosis reported",
      true,
      `(reported, not gated) outcome=${summary.jerry.outcome} ` +
        `diagnosis=${JSON.stringify(summary.jerry.diagnosis)}`,
    );
  }

  // 7. leak checks ----------------------------------------------------------
  const leakRuns = SMOKE
    ? [{ kind: "clean", spec: { args: ["--seed", String(GOLDEN_SEED)] } }]
    : [
        { kind: "clean", spec: { args: ["--seed", String(GOLDEN_SEED)] } },
        {
          kind: "failure",
          spec: {
            args: [
              "--target",
              path.join(REPO, "dev", "runs", "plant-dead-hints"),
              "--seed",
              String(GOLDEN_SEED),
            ],
          },
        },
        {
          kind: "timeout",
          spec: {
            args: [
              "--seed",
              String(GOLDEN_SEED),
              "--max-wall-ms",
              String(TIMEOUT_MAX_WALL_MS),
            ],
          },
        },
        {
          kind: "signal",
          spec: { args: ["--seed", String(GOLDEN_SEED)], killAfterMs: SIGNAL_KILL_AFTER_MS },
        },
      ];
  log(`step 7/8  leak checks (${leakRuns.map((r) => r.kind).join(", ")})`);
  for (const run of leakRuns) {
    summary.leak.push(await runLeak(run.kind, run.spec, outDir));
  }

  for (const rec of summary.leak) {
    // Each kind must also END the way it was meant to, or the leak measurement
    // is of the wrong path. A killed run prints no verdict, hence null.
    let kindOk = true;
    let kindDetail = "";
    if (rec.kind === "clean") {
      kindOk = rec.outcome === "win";
      kindDetail = ` outcome=${rec.outcome}`;
    } else if (rec.kind === "failure") {
      kindOk = rec.outcome === "fail";
      kindDetail = ` outcome=${rec.outcome}`;
    } else if (rec.kind === "timeout") {
      kindOk =
        rec.outcome === "fail" && /global clock exceeded/i.test(String(rec.failureText ?? ""));
      kindDetail = ` outcome=${rec.outcome} failureText=${JSON.stringify(rec.failureText)}`;
    } else if (rec.kind === "signal") {
      kindOk = rec.signal === "SIGTERM" || rec.exitCode === 143;
      kindDetail = ` exit=${rec.exitCode}/${rec.signal}`;
    }
    const ok =
      rec.nodeDelta <= 0 &&
      rec.chromDelta <= 0 &&
      rec.childrenGone === true &&
      rec.portFree === true &&
      rec.noNewTempDirs === true &&
      kindOk;
    check(
      `leak ${rec.kind}: no child process, bound port or temp dir left behind`,
      ok,
      `node ${rec.nodeBefore}->${rec.nodeAfter} browser ${rec.chromBefore}->${rec.chromAfter} ` +
        `childrenGone=${rec.childrenGone} port=${rec.port} portFree=${rec.portFree} ` +
        `newTmpDirs=${rec.leftoverCandidateDirs.length} settleMs=${rec.settleMs}` +
        kindDetail,
    );
  }

  // 8. efficiency -----------------------------------------------------------
  log("step 8/8  efficiency from the clean golden");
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
  check(
    "clean golden wall time under 5 minutes",
    summary.efficiency.wallUnder5m,
    `wallMs=${g.wallMs} limit=${WALL_LIMIT_MS}`,
  );
  check(
    "final RSS within 20% of mid-run RSS",
    endWithin20pctOfMid,
    `end=${rss.end} mid=${rss.mid} ratio=${summary.efficiency.endVsMidRatio}`,
  );

  // Verdict ----------------------------------------------------------------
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
      `steps=${g.steps} moves=${g.movesPlayed} wallMs=${g.wallMs} port=${g.port}`,
  );
  console.log(`affordances: ${fmtCounts(gp)}   (moves/failures, golden run 1)`);
  if (summary.determinism.skipped) {
    console.log(`determinism: skipped (--smoke)`);
  } else {
    const d = summary.determinism;
    console.log(`affordances: ${fmtCounts(d.run2.paths)}   (moves/failures, golden run 2)`);
    console.log(
      `determinism: dice=${d.diceScriptIdentical} finalState=${d.finalStateIdentical} ` +
        `perAffordance=${d.perAffordanceIdentical} winner2=${d.winner2} ` +
        `steps2=${d.steps2} port2=${d.port2}`,
    );
  }
  for (const p of summary.plants) {
    const a = p.diagnosis ? ` alternatives=${JSON.stringify(p.diagnosis.alternatives)}` : "";
    console.log(`plant:       ${p.name} -> ${p.outcome}${a}`);
    console.log(`             ${JSON.stringify(p.failureText)}`);
  }
  if (summary.jerry) {
    const j = summary.jerry;
    console.log(
      `jerry:       outcome=${j.outcome} winner=${j.winner} steps=${j.steps} wallMs=${j.wallMs} ` +
        `(reported, not gated)`,
    );
    console.log(`             failureText=${JSON.stringify(j.failureText)}`);
    console.log(`             diagnosis=${JSON.stringify(j.diagnosis)}`);
  } else {
    console.log(`jerry:       skipped (--smoke)`);
  }
  for (const rec of summary.leak) {
    console.log(
      `leak ${rec.kind}:`.padEnd(13) +
        ` node ${rec.nodeBefore}->${rec.nodeAfter} browser ${rec.chromBefore}->${rec.chromAfter} ` +
        `childrenGone=${rec.childrenGone} port=${rec.port} portFree=${rec.portFree} ` +
        `newTmpDirs=${rec.leftoverCandidateDirs.length} outcome=${rec.outcome}`,
    );
  }
  console.log(
    `efficiency:  wallMs=${g.wallMs} (<${WALL_LIMIT_MS}) ` +
      `rss=${rss.start}/${rss.mid}/${rss.end} endWithin20pctOfMid=${endWithin20pctOfMid}`,
  );
  console.log("");
  for (const c of checks) {
    const verdict = c.skipped ? "SKIP" : c.ok ? "PASS" : "FAIL";
    console.log(`  ${verdict}  ${c.name}  (${c.detail})`);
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
