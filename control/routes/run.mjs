// BENCH CONTROL PLANE — RUN ROUTES. Each entry is { method, path,
// handle(req, res, url) }; paths are wire contract with the board.

import { createHash } from "node:crypto";
import { spawn, execFile } from "node:child_process";
import { open, rm, unlink, writeFile } from "node:fs/promises";
import { join } from "node:path";

import { refuse } from "../contract.mjs";
import { readRunState, confirmAlive, readTail } from "../runstate.mjs";
import { readHold } from "../hold.mjs";
import { modelCard } from "../providers.mjs";
import { newRunFolder } from "../run-folder.mjs";
import { resolveDevMode } from "../devmode.mjs";
import { baselinePathFor, captureStatsBaseline } from "../runstats.mjs";
import { notice, noticesPathFor } from "../notices.mjs";
// The tool registry: preflight failures resolve to the button that fixes them.
import { attachRemedies, describeBuiltinTools } from "../tools.mjs";
// Every run this service starts holds a slot in the ledger, written through to disk.
import { newRunId, recordCellEnded, registerRun } from "../run-ledger.mjs";
import {
  BENCH_ROOT,
  RUNS_ROOT,
  PYTHON,
  RUN_SCRIPT,
  tui,
} from "../state.mjs";
import { sendJson, readBody } from "../lib/http.mjs";
import { validateStart } from "../lib/validate.mjs";
import { substrateRefreshInFlight } from "../tooljobs.mjs";
import { runAddress, stopRuns, stopTarget } from "../lib/lifecycle.mjs";
// The screen/text contract: what to run for a screen cell, the steps-as-text
// source for one without a screen. The route never names a harness.
import { resolveScreen, harnessNameFor } from "../screens.mjs";
import { runDocker, containerNameForRun } from "../lib/docker.mjs";

/** Every run is the harness's plain variant; what makes it different is its tools. */
const VARIANT = "a";

/** How long a new run is watched before the start counts as done. */
const STARTUP_MS = Number(process.env.BENCH_CONTROL_STARTUP_MS || 20_000);

// The stop confirmation token, shared by preview and commit. Bound to the ONE
// run it is about, by its address, process and log: a confirmation never stops a
// run the operator did not see.
function stopToken(r) {
  return createHash("sha256")
    .update(`stop:${runAddress(r)}:${r.pid ?? "external"}:${r.log_name ?? ""}:${r.started_at ?? ""}`)
    .digest("hex")
    .slice(0, 12);
}

/** "<run_dir>::<sequence_index>" → its parts, or null when it is not one. */
function parseCellKey(raw) {
  if (typeof raw !== "string") return null;
  const at = raw.lastIndexOf("::");
  if (at <= 0) return null;
  const runDir = raw.slice(0, at);
  const sequenceIndex = Number(raw.slice(at + 2));
  if (!Number.isInteger(sequenceIndex) || sequenceIndex < 0) return null;
  return { key: raw, runDir, sequenceIndex };
}

// The board polls /api/tui every 250 ms per watched cell: the docker lookup and
// the text read are cached so a tick never repeats them more than ~once per TTL.
const CONTAINER_TTL_MS = 5000;
const TEXT_TTL_MS = 1500;
/** runDir → { at, name } — the live cell container named by the run's log. */
const containerCache = new Map();
/** cell+helper key → { at, text } — the last read of an agent's text rows. */
const textCache = new Map();

/** The live cell container for a running run, cached for CONTAINER_TTL_MS. */
async function getContainerName(runDir) {
  const cached = containerCache.get(runDir);
  if (cached && Date.now() - cached.at < CONTAINER_TTL_MS) return cached.name;
  const state = await readRunState({ runsRoot: RUNS_ROOT });
  const run = (state.runs ?? []).find((r) => r.run_dir === runDir);
  if (!run?.log_path) return null;
  const name = await containerNameForRun(run.log_path);
  containerCache.set(runDir, { at: Date.now(), name });
  return name;
}

/**
 * Read one agent's text rows through its contract TextSpec, cached for
 * TEXT_TTL_MS. Caches the RESULT (rows, availability, liveness, lead) so the
 * board's tick never re-runs a docker exec / state.db read more than ~1×/1.5 s.
 */
async function cachedText(key, answer) {
  const cached = textCache.get(key);
  if (cached && Date.now() - cached.at < TEXT_TTL_MS) return cached.text;
  const text = answer.text
    ? await answer.text.read().catch(() => ({ rows: [], available: false, running: false, lead: true }))
    : null;
  textCache.set(key, { at: Date.now(), text });
  return text;
}

/**
 * Ask one setting script (process env, then the repo .env, then its default: the same
 * reader the harness uses) about this model. The last line starting with `{` is its
 * answer (a library may greet on stdout); no readable answer is a refusal, never a
 * guessed default.
 */
async function askSetting(script, card, { env = {}, argv = [] } = {}) {
  const stdout = await new Promise((done) => {
    const child = execFile(
      PYTHON,
      [join(BENCH_ROOT, "scripts", script), "--json", "--model-card", "-", ...argv],
      { cwd: BENCH_ROOT, timeout: 30000, env: { ...process.env, ...env } },
      (_err, out) => done(String(out ?? "")),
    );
    child.stdin.on("error", () => {});
    child.stdin.end(JSON.stringify(card));
  });
  for (const line of stdout.split("\n").map((l) => l.trim()).reverse()) {
    if (!line.startsWith("{")) continue;
    try {
      return JSON.parse(line);
    } catch {
      /* keep looking */
    }
  }
  return { ok: false, reason: `${script} gave no readable answer` };
}

/** The compaction and the helpers setting for one model; `helpers` is what the start asks for, null = the usual. */
export async function readSettings(card, { helpers = null, setupHasHelpers = false, harness = "opencode" } = {}) {
  const [compactSetting, helperSetting] = await Promise.all([
    askSetting("bench_compact_setting.py", card, { argv: ["--harness", harness] }),
    askSetting("bench_helpers_setting.py", card, {
      env: helpers === null ? {} : { BENCH_HELPERS: helpers },
      argv: [...(setupHasHelpers ? ["--setup-has-helpers"] : []), "--harness", harness],
    }),
  ]);
  return { compactSetting, helperSetting };
}

export const routes = [
  {
    // ── GET /api/run ─────────────────────────────────────────────────────
    method: "GET",
    path: "/api/run",
    async handle(req, res, url) {
      sendJson(res, 200, await readRunState({ runsRoot: RUNS_ROOT }));
      return;
    },
  },

  {
    // ── POST /api/run/preview ── what a start would do, in words, and the token for
    // exactly that. Same checks as the start, except that a rebuild in flight or
    // something the harness can't do is shown instead of refused.
    method: "POST",
    path: "/api/run/preview",
    async handle(req, res) {
      const payload = JSON.parse((await readBody(req)) || "{}");
      const check = await validateStart(payload, {
        settings: readSettings,
        requireConfirm: false,
        runsRoot: RUNS_ROOT,
        allowRefresh: true,
        allowBlockedCapability: true,
        devPause: (await resolveDevMode({ benchRoot: BENCH_ROOT })).enabled === true,
      });
      if (!check.ok) return sendJson(res, 400, check);
      const refresh = substrateRefreshInFlight(BENCH_ROOT);
      const { card, compactSetting: compact, helperSetting: helpers } = check;
      sendJson(res, 200, {
        ok: true,
        token: check.token,
        restatement: check.restatement,
        model_card: card,
        spend_limit: check.spendLimit,
        resume: check.resume ? { checkpoint: check.resume.rel, phase: check.resume.phase } : null,
        challenge: check.challenge?.id ?? null,
        harness: compact.harness ?? null,
        // The setup with the model of each agent, and how its last check came out.
        setup: check.setup && { name: check.setup.name, agents: check.setup.agents, check: check.setup.check },
        // Why a start would be refused, in the harness's own words; [] = it would go.
        refusals: [...(compact.refusals ?? []), ...(helpers.refusals ?? [])],
        warnings: [...(compact.warnings ?? []), ...(helpers.warnings ?? [])],
        refresh_now: refresh ? `'${refresh.tool_name}' is running: the start has to wait until it's done` : null,
      });
    },
  },

  {
    // ── POST /api/run/start ── one request, one run, in a folder of its own. The
    // harness is spawned detached, so it outlives this service.
    method: "POST",
    path: "/api/run/start",
    async handle(req, res) {
      const payload = JSON.parse((await readBody(req)) || "{}");
      const check = await validateStart(payload, {
        settings: readSettings,
        runsRoot: RUNS_ROOT,
        // Dev mode is the SERVER's, never a request field.
        devPause: (await resolveDevMode({ benchRoot: BENCH_ROOT })).enabled === true,
      });
      if (!check.ok) return sendJson(res, 409, check);
      const { card, harness, spendLimit, compact, helpers, devPause, challenge, graderWorkerTarget, resume, setup } = check;

      // ── PREPARE ── folder, card, log and the counters' zero are written before the
      // spawn, so a run that dies at startup still leaves a record that it was tried.
      const runId = newRunId();
      let folder = null;
      let fh = null;
      let logPath = null;
      try {
        folder = await newRunFolder(card, RUNS_ROOT);
        const cardPath = join(folder.dir, "model-card.json");
        await writeFile(cardPath, JSON.stringify(card, null, 2) + "\n");
        if (setup) await writeFile(join(folder.dir, "model-cards.json"), JSON.stringify({ agents: setup.agents, cards: setup.cards }, null, 2) + "\n");
        // The log goes inside the tree, so retiring the tree retires it too.
        ({ fh, logPath } = await openLaunchLog(join(RUNS_ROOT, folder.tree)));
        await captureStatsBaseline({ logPath });
        await notice(logPath, "run_queued", { detail: { model: card.model, variant: VARIANT } });
      } catch (err) {
        await fh?.close().catch(() => {});
        await discardRun(folder, logPath);
        return sendJson(res, 500, refuse("launcher_failed", `the run could not be prepared: ${err?.message ?? err}`));
      }

      // Argv array, no shell. The main parser's flags come before the subcommand.
      const manifest = join(folder.dir, "manifest.json");
      const argv = [RUN_SCRIPT, "--manifest", manifest, "--model-card", join(folder.dir, "model-card.json"), "--harness", harness];
      if (setup) argv.push("--setup", setup.name, "--model-cards", join(folder.dir, "model-cards.json"));
      if (spendLimit !== null) argv.push("--spend-limit", String(spendLimit));
      argv.push("run", "--variant", VARIANT);
      if (devPause) argv.push("--pause-after-grade");
      if (resume) argv.push("--resume-checkpoint", resume.checkpoint, "--resume-phase", String(resume.phase));
      if (graderWorkerTarget !== null) argv.push("--grader-worker-target", String(graderWorkerTarget));

      // ── LAUNCH ── the settings that were confirmed travel in the env, where they win
      // over .env; BENCH_NOTICES is the file the harness writes its notices to.
      const env = {
        ...process.env,
        BENCH_COMPACT_ABOVE: compact,
        BENCH_HELPERS: helpers,
        BENCH_NOTICES: noticesPathFor(logPath),
        ...(challenge?.dir ? { BENCH_TASK_DIR: challenge.dir } : {}),
      };
      let child;
      try {
        // stdin from /dev/null is a must: touching stdin would suspend the process.
        child = spawn(PYTHON, argv, { cwd: BENCH_ROOT, env, stdio: ["ignore", fh.fd, fh.fd], detached: true, shell: false });
      } catch (err) {
        await fh.close().catch(() => {});
        await discardRun(folder, logPath);
        return sendJson(res, 500, refuse("launcher_failed", `spawn failed: ${err?.message ?? err}`));
      }
      // How the run ended goes into its launch record, with the end of its log. The
      // run is detached and may outlive this request, so this must never throw.
      child.on("exit", (code, signal) => {
        const reason = signal ? `signal ${signal}` : `exit ${code ?? "?"}`;
        void readTail(logPath, 8192)
          .catch(() => "")
          .then((tail) => recordCellEnded(runId, folder.run_dir, { reason, code, signal, log_tail: tail || null }))
          .catch((err) => console.error(`[run] exit record failed for ${runId}: ${err?.message ?? err}`));
      });
      child.unref();
      await fh.close().catch(() => {});
      const pid = child.pid ?? null;

      // Written to disk at once, so a restart of this service loses no run.
      registerRun({
        run_id: runId,
        sequence_index: 0,
        model: card.model,
        setup: setup?.name ?? null,
        provider: card.provider,
        variant: VARIANT,
        manifest_arg: manifest,
        pid,
        started_at: Date.now(),
        log_path: logPath,
        run_dir: folder.run_dir,
        finished: false,
        terminal_status: null,
        terminal_ok: null,
        ended: null,
      });

      // The harness can die seconds after the spawn (a usage error, an import error):
      // see that it lives before saying so.
      const liveness = await confirmAlive(pid, { logPath, windowMs: STARTUP_MS });
      if (!liveness.ok) {
        recordCellEnded(runId, folder.run_dir, { reason: "startup failed", log_tail: liveness.log_tail ?? null });
        // The harness says why in its last line. A refusal of its own is meant to be read.
        const why = /\n(?:\w+\.)*\w*Error: ([^\n]+)\s*$/.exec(liveness.log_tail ?? "")?.[1];
        return sendJson(res, 500, refuse(
          "launch_crashed",
          why ?? `the run ended ${liveness.elapsed_ms}ms after its start (see the end of its log)`,
          { pid, log_path: logPath, log_tail: liveness.log_tail ?? null },
        ));
      }
      sendJson(res, 200, { ok: true, pid, run: `${folder.run_dir}::0`, run_dir: folder.run_dir, log_path: logPath });
    },
  },

  {
    // ── POST /api/run/stop/preview ── abort one run: preview, then confirm.
    // `cell` is its address, `<run_dir>::<sequence_index>`; without one, the only
    // live run is meant, and with several going that is refused. stopRuns sends the
    // harness one SIGINT so it runs its own teardown (cell, sidecar, volume). A
    // stopped run stays in the list as stopped and never reads as a result.
    method: "POST",
    path: "/api/run/stop/preview",
    async handle(req, res, url) {
      const payload = JSON.parse((await readBody(req)) || "{}");
      const runs = (await readRunState({ runsRoot: RUNS_ROOT })).runs ?? [];
      const { run, code, reason } = stopTarget(runs, payload?.cell ?? null);
      if (!run) {
        sendJson(res, 409, refuse(code, reason));
        return;
      }
      const others = runs.length - 1;
      const seq = Number.isInteger(run.sequence_index) ? `s${String(run.sequence_index).padStart(4, "0")}` : "cell";
      sendJson(res, 200, {
        ok: true,
        token: stopToken(run),
        restatement:
          `STOP the run of ${run.model ?? "a model nobody named"}.` +
          `${others ? ` The other ${others === 1 ? "one goes" : `${others} go`} on.` : ""}\n\n` +
          `  ${seq}  ${run.log_name ?? "log unknown"}\n\n` +
          `The harness is interrupted once so it tears its own cell down: the worker\n` +
          `container, the egress sidecar and the session-db volume are removed.\n` +
          `What it did and used until now stays in RUNS, marked as stopped: it is no\n` +
          `result. The time and the money are spent either way.`,
        cell: runAddress(run),
        runs: [{ sequence_index: run.sequence_index ?? null, model: run.model ?? null, log_name: run.log_name ?? null }],
      });
      return;
    },
  },

  {
    // ── POST /api/run/stop ── the same `cell`, with the preview's token.
    method: "POST",
    path: "/api/run/stop",
    async handle(req, res, url) {
      const payload = JSON.parse((await readBody(req)) || "{}");
      const runs = (await readRunState({ runsRoot: RUNS_ROOT })).runs ?? [];
      const { run, code, reason } = stopTarget(runs, payload?.cell ?? null);
      if (!run) {
        sendJson(res, 409, refuse(code, reason));
        return;
      }
      const token = stopToken(run);
      if (payload?.confirm !== token) {
        sendJson(
          res,
          400,
          refuse(
            "bad_confirmation",
            "the confirmation did not match the run in flight — it changed after the " +
              "preview was shown. Review the restatement and confirm again.",
            { expected_token: token },
          ),
        );
        return;
      }
      const done = await stopRuns([run]);
      // "Signal sent" is not "nothing is running", and nothing signalled is neither.
      const alive = done.still_alive > 0 || done.signalled === 0;
      sendJson(res, 200, {
        ok: true,
        stopped: true,
        cell: runAddress(run),
        runs: done.runs,
        signalled: done.signalled,
        still_running: alive,
        note: done.signalled === 0
          ? "no process of this run was found to interrupt — check the run log"
          : alive
            ? "the interrupt was sent but a process is still alive — check the run log"
            : "cell stopped and its containers torn down",
      });
      return;
    },
  },

  {
    // ── POST /api/preflight ── { model } as a start names it, or nothing for the
    // checks that need no model. Runs scripts/bench_preflight.py and returns its
    // checks, so the board and the command line give the same answer. The JSON is the
    // last line that parses (a library greets on stdout).
    method: "POST",
    path: "/api/preflight",
    async handle(req, res) {
      const { model } = JSON.parse((await readBody(req)) || "{}");
      const argv = [join(BENCH_ROOT, "scripts", "bench_preflight.py"), "--json"];
      let card = null;
      if (model) {
        const chosen = await modelCard(model, { benchRoot: BENCH_ROOT });
        if (!chosen.ok) return sendJson(res, 400, refuse(chosen.code, chosen.reason));
        card = chosen.card;
        argv.push("--model-card", "-");
      }

      const out = await new Promise((done) => {
        const child = execFile(PYTHON, argv, { cwd: BENCH_ROOT, timeout: 120000 }, (err, stdout, stderr) =>
          done({ err, stdout: String(stdout ?? ""), stderr: String(stderr ?? "") }),
        );
        child.stdin.on("error", () => {});
        child.stdin.end(card ? JSON.stringify(card) : "");
      });

      let parsed = null;
      for (const line of out.stdout.split("\n").map((l) => l.trim()).reverse()) {
        if (!line.startsWith("{")) continue;
        try { parsed = JSON.parse(line); break; } catch { /* keep looking */ }
      }
      if (!parsed) {
        sendJson(res, 502, refuse(
          "preflight_unreadable",
          "preflight produced no readable verdict — its own output is included so the " +
            "failing layer is visible rather than guessed at",
          { stdout_tail: out.stdout.slice(-1500), stderr_tail: out.stderr.slice(-1500) },
        ));
        return;
      }
      // Resolve each failure's remedy id to a built-in tool button (tools.mjs).
      attachRemedies(parsed?.checks, describeBuiltinTools(BENCH_ROOT));

      // Exit 1 is a NO-GO, not a transport failure: status stays 200.
      sendJson(res, 200, parsed);
      return;
    },
  },

  {
    // ── GET /api/tui ── one agent's view through the screen/text contract
    // (screens.mjs): a frame of the mirror capture for a screen agent, or the
    // agent's steps as cached text rows for one without a screen. Polling
    // keeps a capture alive; it stops when polling stops. `?cell=` is the
    // cell's address, `<run_dir>::<sequence_index>` — the key every per-cell
    // read uses, and one that survives a control-plane restart (the ledger's
    // run_id does not). There is no default cell: none given is a 400.
    method: "GET",
    path: "/api/tui",
    async handle(req, res, url) {
      const cell = parseCellKey(url.searchParams.get("cell"));
      if (!cell) {
        sendJson(res, 400, { error: "cell required: <run_dir>::<sequence_index>" });
        return;
      }
      // ?helper=<agent_id> addresses a helper stream: its own id stands in for
      // the lead's, and its capture key is distinct so both can coexist.
      const helper = url.searchParams.get("helper") || null;
      const key = helper ? `${cell.key}::${helper}` : cell.key;
      const running = (await liveRunDirs()).includes(cell.runDir);
      let harness = null;
      let answer;
      try {
        harness = await harnessNameFor(RUNS_ROOT, cell.runDir, cell.sequenceIndex);
        const resolveArgs = {
          runsRoot: RUNS_ROOT,
          runDir: cell.runDir,
          sequenceIndex: cell.sequenceIndex,
          agentId: helper,
          bin: tui.bin,
          serveUrl: null,
          password: null,
          exec: runDocker,
          running,
        };
        // Ask the contract without a container first; a running cell whose
        // screen lives in its docker container is asked again with the
        // container's name. No harness is named here — the contract decides.
        answer = await resolveScreen({ ...resolveArgs, containerName: null });
        if (answer.mode !== "screen" && running) {
          const containerName = await getContainerName(cell.runDir);
          if (containerName) answer = await resolveScreen({ ...resolveArgs, containerName });
        }
      } catch (err) {
        sendJson(res, 200, {
          running,
          screen: false,
          mode: "none",
          harness,
          helper_view: null,
          reason: "could not resolve this cell's screen: " + String(err?.message ?? err),
          cell: cell.key,
          helper: helper ?? null,
          session_id: null,
          frame: null,
          text: null,
        });
        return;
      }
      if (answer.mode === "screen") {
        if (running) {
          sendJson(res, 200, {
            ...tui.pollFor(key, answer.capture, answer.sessionId),
            cell: cell.key,
            helper: helper ?? null,
            screen: true,
            mode: "screen",
            harness: answer.harness,
            helper_view: answer.helperView,
            // Stated on the surface: this is a second client, not a screen-share.
            note: "second mirror client — same session, independent scroll position",
          });
        } else {
          sendJson(res, 200, {
            ...tui.notRunning(key, answer.sessionId),
            cell: cell.key,
            helper: helper ?? null,
            screen: true,
            mode: "screen",
            harness: answer.harness,
            helper_view: answer.helperView,
          });
        }
        return;
      }
      // text (or none): the agent's steps as recorded, served as rows.
      const text = await cachedText(key, answer);
      const reason =
        answer.mode === "none"
          ? "this cell is not running and has no recorded steps to show"
          : "this agent has no screen — its steps are shown as text";
      // A cell that just ended tears down its live capture now (lead + helper
      // keys), not on the 30 s idle sweep.
      if (!running) tui.stopKeyPrefix(key);
      sendJson(res, 200, {
        running,
        screen: false,
        mode: answer.mode,
        harness: answer.harness,
        helper_view: answer.helperView,
        reason,
        cell: cell.key,
        helper: helper ?? null,
        session_id: answer.sessionId,
        frame: null,
        text,
      });
      return;
    },
  },

  {
    method: "POST",
    path: "/api/tui/detach",
    async handle(req, res, url) {
      tui.shutdown();
      sendJson(res, 200, { ok: true, reason: "tui mirror detached and closed" });
      return;
    },
  },

  {
    // ── GET /api/hold ── the newest hold, or `?run_dir=`'s own; null when there is
    // none. A file vanishing mid-read is the release succeeding.
    method: "GET",
    path: "/api/hold",
    async handle(req, res, url) {
      const only = url.searchParams.get("run_dir");
      const runDirs = (await liveRunDirs()).filter((d) => only === null || d === only);
      sendJson(res, 200, await readHold({ runsRoot: RUNS_ROOT, runDirs }));
      return;
    },
  },
];

/** The run directories (relative to RUNS_ROOT) of the runs in flight — the only runs a hold can belong to. */
async function liveRunDirs() {
  const state = await readRunState({ runsRoot: RUNS_ROOT });
  return (state.runs ?? []).filter((r) => r.running && r.run_dir).map((r) => r.run_dir);
}

/**
 * A launch's own log, created and never joined. Its name keeps runstate.mjs's scan
 * pattern (/^(a|b)-cell-|^cell-/) and gate-events.mjs's -s<NNNN>.log suffix. Two runs
 * started in the same second would claim the same name: the later one takes the next.
 */
export async function openLaunchLog(dir) {
  for (;;) {
    const stamp = new Date().toISOString().replace(/[-:]/g, "").replace(/\.\d+Z$/, "");
    const logPath = join(dir, `${VARIANT}-cell-${stamp}-s0000.log`);
    try {
      return { logPath, fh: await open(logPath, "ax") };
    } catch (err) {
      if (err?.code !== "EEXIST") throw err;
    }
    await new Promise((resolve) => setTimeout(resolve, 1005 - (Date.now() % 1000)));
  }
}

/** A run that never started leaves nothing behind that could read as one. */
async function discardRun(folder, logPath) {
  const files = logPath ? [logPath, noticesPathFor(logPath), baselinePathFor(logPath)] : [];
  for (const f of files) await unlink(f).catch(() => {});
  if (folder) await rm(folder.dir, { recursive: true, force: true });
}
