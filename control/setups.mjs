// SETUPS — the person's tools, one folder in setups/ (docs/setups.md). Python reads the
// folder and checks it (harness/setup.py, harness/setup_check.py). Here it is asked, and
// what only this side knows is added: which models are offered, at what price, and which
// keys are set.

import { execFile } from "node:child_process";
import { join } from "node:path";

import { refuse } from "./contract.mjs";
import { readKey } from "./env-file.mjs";
import { modelCard } from "./providers.mjs";
import { BENCH_ROOT, PYTHON } from "./state.mjs";
import { runCommand } from "./tools.mjs";

const SCRIPT = join("scripts", "check_setup.py");
/** Building a setup's container for the first time can take a good while. */
const CHECK_TIMEOUT_MS = 30 * 60 * 1000;

/** The checks going on: name → { since, step }, and how the last one broke, if it did. */
const checking = new Map();
const broke = new Map();

async function ask(...argv) {
  const { failed, out, err } = await new Promise((done) => {
    execFile(PYTHON, [SCRIPT, ...argv], { cwd: BENCH_ROOT, timeout: 30000, maxBuffer: 16 * 1024 * 1024 }, (failed, out, err) => done({ failed, out, err }));
  });
  try {
    return JSON.parse(out);
  } catch {
    throw new Error(`the setups can't be read: ${String(err).trim().split("\n").at(-1) || failed?.message || "no answer"}`);
  }
}

const withProgress = (setup) => ({
  ...setup,
  checking: checking.get(setup.name) ?? null,
  ...(broke.has(setup.name) ? { check: { ready: false, holds: false, lines: [broke.get(setup.name)], notes: [], arrived: [] } } : {}),
});

/** Every setup in setups/, one that can't be used with its `problem`. */
export async function readSetups() {
  return (await ask("--list")).map(withProgress);
}

/** One setup, or a refusal: `{ ok, setup }`. */
export async function readSetup(name) {
  const setup = typeof name === "string" && name ? withProgress(await ask("--about", name)) : null;
  if (!setup) return refuse("setup_unknown", "tools is the name of a folder in setups/, like my-loop");
  return setup.problem ? refuse("setup_problem", `${name}: ${setup.problem}`) : { ok: true, setup };
}

/**
 * What the setup's agents run on. `agents` names every one of them with its model: a
 * helper with a line in the setup's .env has its own, everybody else the lead's.
 * `cards` are the models that aren't the lead's. `wrong` says which line doesn't work.
 */
export async function setupModels(setup, lead) {
  // A key may stand in the setup's own .env instead of OpenDyno's.
  const env = { ...process.env };
  for (const name of setup.keys) env[name] ||= await readKey(name, { benchRoot: join(BENCH_ROOT, "setups", setup.name), env: {} });
  const nameOf = (card) => `${card.provider}/${card.model}`;
  const agents = {};
  const cards = new Map();
  const wrong = [];
  for (const { id, key, model } of setup.helpers) {
    if (!model) {
      if (lead) agents[id] = nameOf(lead);
      continue;
    }
    const slash = model.indexOf("/");
    const found = slash > 0
      ? await modelCard({ provider: model.slice(0, slash), id: model.slice(slash + 1) }, { benchRoot: BENCH_ROOT, env })
      : refuse("model", "write it as provider/model, the way make models shows it");
    if (!found.ok) {
      wrong.push(`${key}: ${found.reason}`);
      continue;
    }
    agents[id] = nameOf(found.card);
    if (!lead || agents[id] !== nameOf(lead)) cards.set(agents[id], found.card);
  }
  if (lead) for (const id of setup.others) agents[id] = nameOf(lead);
  return { agents, cards: [...cards.values()], wrong };
}

/** Start a check. It goes on by itself; readSetups() shows how far it is and how it ended. */
export async function startCheck(name) {
  if (checking.has(name)) return { ok: true, name };
  const found = await readSetup(name);
  // A setup that can't even be read gets its result too: the check says what is wrong.
  if (!found.ok && found.code === "setup_unknown") return found;
  const job = { since: Date.now(), step: "looking at the files" };
  checking.set(name, job);
  broke.delete(name);
  void (async () => {
    const wrong = found.ok ? (await setupModels(found.setup, null)).wrong : [];
    const out = await runCommand({
      command: PYTHON,
      argv: [SCRIPT, name, ...wrong.flatMap((line) => ["--wrong", line])],
      cwd: BENCH_ROOT,
      timeoutMs: CHECK_TIMEOUT_MS,
      onChunk: (stream, text) => {
        if (stream === "stderr") job.step = text.trim().split("\n").at(-1) || job.step;
      },
    });
    // It ends 1 when something is wrong, and has written down what. Only an end without
    // a result is the check's own failure.
    let result = null;
    try { result = JSON.parse(out.stdout.trim().split("\n").at(-1)); } catch { /* none */ }
    if (!result) broke.set(name, `the check itself stopped: ${out.stderr?.trim().split("\n").at(-1) || out.reason}`);
  })()
    .catch((err) => broke.set(name, `the check itself stopped: ${err?.message ?? err}`))
    .finally(() => checking.delete(name));
  return { ok: true, name };
}
