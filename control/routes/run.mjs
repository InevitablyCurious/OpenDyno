// BENCH CONTROL PLANE — RUN ROUTES. Each entry is { method, path,
// handle(req, res, url) }; paths are wire contract with the board.

import { createHash } from "node:crypto";
import { spawn, execFile } from "node:child_process";
import { open, readFile, unlink } from "node:fs/promises";
import { join } from "node:path";

import {
  confirmationToken,
  restatement,
  refuse,
} from "../contract.mjs";
import { readRoster } from "../roster.mjs";
import { resolveCloudModel } from "../cloud.mjs";
import { readRunState, confirmAlive, cellSessionId, cellServeUrl, readTail } from "../runstate.mjs";
import { readHold } from "../hold.mjs";
// Where a cell's measurement lands (one campaign per model), resolved before
// launch and echoed back. The index it reports is the manifest's own
// current_index — a claim, never a counter this process keeps.
import { campaignTargetFor } from "../campaign.mjs";
import { resolveDevMode } from "../devmode.mjs";
import { baselinePathFor, captureStatsBaseline } from "../runstats.mjs";
import { notice, noticesPathFor } from "../notices.mjs";
// The benchmark tree (see tree.mjs).
import { ensureTree } from "../tree.mjs";
// The tool registry: preflight failures resolve to the button that fixes them.
import { attachRemedies, describeBuiltinTools } from "../tools.mjs";
// The run ledger: every cell this service spawns holds a slot, written through
// to the durable cell registry, so the cells in flight — one per model, since a
// model is serial — are tracked at once and survive a control-plane restart
// (the launcher singleton is gone).
import { inFlightModels, newRunId, recordCellEnded, registerRun } from "../run-ledger.mjs";
import {
  args,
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

/**
 * The model's name as the harness knows it, with its provider in front: the
 * board sends the short one, and the window can only be looked up by the full
 * one. "" when the request names no model it could run; validation says why.
 */
export function harnessModelName(payload) {
  const model = typeof payload?.model === "string" ? payload.model.trim() : "";
  if (!model) return "";
  if (payload.kind !== "cloud") return `local-llm-proxy/${model}`;
  const cloud = resolveCloudModel(model);
  return cloud.ok ? cloud.slug : "";
}

/**
 * Resolve BENCH_COMPACT_ABOVE through its one Python entry point (process env,
 * then the repo .env, then default 70) — the same resolver the runner reads.
 * The last stdout line starting with `{` is the verdict (a library may greet on
 * stdout); an unreadable answer is a refusal, never a guessed default.
 */
export async function resolveCompactSetting(payload) {
  const argv = [
    join(BENCH_ROOT, "scripts", "bench_compact_setting.py"),
    "--json",
    "--model",
    harnessModelName(payload),
  ];
  const out = await new Promise((done) => {
    execFile(PYTHON, argv, { cwd: BENCH_ROOT, timeout: 30000 }, (err, stdout) =>
      done({ err, stdout: String(stdout ?? "") }),
    );
  });
  for (const line of out.stdout.split("\n").map((l) => l.trim()).reverse()) {
    if (!line.startsWith("{")) continue;
    try {
      const parsed = JSON.parse(line);
      if (parsed && typeof parsed === "object") {
        // The reader's capability verdict rides the same object: the preview
        // renders it and the start refuses on `blocked`, never guessing here.
        return {
          ...parsed,
          harness: parsed.harness ?? null,
          blocked: parsed.blocked === true,
          refusals: Array.isArray(parsed.refusals) ? parsed.refusals : [],
          warnings: Array.isArray(parsed.warnings) ? parsed.warnings : [],
        };
      }
    } catch {
      /* keep looking */
    }
  }
  return {
    ok: false,
    reason: "unreadable",
    harness: null,
    blocked: false,
    refusals: [],
    warnings: [],
  };
}

/**
 * Resolve BENCH_HELPERS through its one Python entry point (process env, then
 * the repo .env, then off) — the same resolver the runner reads. Same shape
 * and parsing as resolveCompactSetting: the last stdout line starting with
 * `{` is the verdict, and an unreadable answer is a refusal, never a guess.
 */
export async function resolveHelpersSetting(payload) {
  const argv = [
    join(BENCH_ROOT, "scripts", "bench_helpers_setting.py"),
    "--json",
    "--model",
    harnessModelName(payload),
  ];
  const out = await new Promise((done) => {
    execFile(PYTHON, argv, { cwd: BENCH_ROOT, timeout: 30000 }, (err, stdout) =>
      done({ err, stdout: String(stdout ?? "") }),
    );
  });
  for (const line of out.stdout.split("\n").map((l) => l.trim()).reverse()) {
    if (!line.startsWith("{")) continue;
    try {
      const parsed = JSON.parse(line);
      if (parsed && typeof parsed === "object") {
        // The reader's capability verdict rides the same object: the preview
        // renders it and the start refuses on `blocked`, never guessing here.
        return {
          ...parsed,
          harness: parsed.harness ?? null,
          blocked: parsed.blocked === true,
          refusals: Array.isArray(parsed.refusals) ? parsed.refusals : [],
          warnings: Array.isArray(parsed.warnings) ? parsed.warnings : [],
        };
      }
    } catch {
      /* keep looking */
    }
  }
  return {
    ok: false,
    reason: "unreadable",
    harness: null,
    blocked: false,
    refusals: [],
    warnings: [],
  };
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
    // ── POST /api/run/preview ── the restatement shown before START, composed here.
    method: "POST",
    path: "/api/run/preview",
    async handle(req, res, url) {
      const payload = JSON.parse((await readBody(req)) || "{}");
      const roster = await readRoster({ proxyUrl: args.proxyUrl, runtimeUrl: args.runtimeUrl });

      // Preview runs the same validation as start, so it never arms a run the start
      // would refuse. The serial gate is excluded: the operator may review the next
      // run while a cell is in flight. So is the refresh gate: a refresh in flight
      // blocks the start, never the review (the advisory rides along below).
      const run = await readRunState({ runsRoot: RUNS_ROOT });
      const refresh = substrateRefreshInFlight(BENCH_ROOT);
      // The pause after each grade is a property of the SERVER's dev mode, not
      // a per-run flag: it is read here (and used by start) so a preview never
      // promises a run shape the start would not produce.
      const devPause = (await resolveDevMode({ benchRoot: BENCH_ROOT })).enabled === true;
      // The compaction setting comes from its one resolver (env, then .env, then
      // default 70) for the requested model's window; validation refuses an
      // invalid value by name and binds the rest into the token.
      const compactSetting = await resolveCompactSetting(payload);
      // The helpers setting comes from its one resolver (env, then .env, then
      // off) for the same requested model; validation refuses an invalid value
      // by name and binds the rest into the token.
      const helperSetting = await resolveHelpersSetting(payload);
      const check = await validateStart(
        payload,
        roster,
        { ...run, can_start: true, blocked_reason: null },
        { requireConfirm: false, runsRoot: RUNS_ROOT, allowRefresh: true, devPause, compactSetting, helperSetting, allowBlockedCapability: true },
      );
      if (check.ok === false) {
        sendJson(res, 400, check);
        return;
      }

      const { model, variant, kind, cloud, compact, helpers, requireTodos, graderWorkerTarget, challenge, resume } = check;
      sendJson(res, 200, {
        ok: true,
        token: confirmationToken({ model, variant, kind, compact, helpers, devPause, resume }),
        restatement: restatement({ model, variant, kind, cloud, compact, helpers, devPause, resume }),
        resume: resume ? { checkpoint: resume.rel, phase: resume.phase } : null,
        // The resolved compaction setting and where it came from, so the start
        // screen can state the line the token was minted for.
        compact: {
          off: compactSetting.off,
          pct: compactSetting.pct,
          source: compactSetting.source,
          size: compactSetting.size,
          line_text: compactSetting.line_text,
          line_tokens: compactSetting.line_tokens,
        },
        // The resolved helpers setting and where it came from, with the
        // harness's own verdict, for the same reason.
        helpers: {
          off: helperSetting.off,
          value: helperSetting.value,
          source: helperSetting.source,
          blocked: helperSetting.blocked === true,
          refusals: helperSetting.refusals ?? [],
          warnings: helperSetting.warnings ?? [],
        },
        // The harness's own statement and the capability verdict. Preview shows
        // a refusal as a dead line on the confirm screen; start refuses it.
        harness: compactSetting.harness ?? null,
        blocked: compactSetting.blocked === true,
        refusals: compactSetting.refusals ?? [],
        warnings: compactSetting.warnings ?? [],
        requireTodos: requireTodos === true,
        challenge: challenge?.id ?? null,
        graderWorkerTarget: graderWorkerTarget ?? null,
        // The machine form of what the operator is committing to (substrate, vendor,
        // spend ceiling), matching the token.
        kind,
        cloud: cloud ? { provider: cloud.provider, model: cloud.model, slug: cloud.slug, name: cloud.name } : null,
        // The per-model serial rule will block this run (the same fact the
        // start gate reads — the run ledger); the parameters are still valid.
        // Another model's cell no longer blocks this one.
        blocked_now: inFlightModels().has(model)
          ? `a cell for ${model} is already in flight — this model is serial`
          : null,
        // A substrate-changing refresh in flight will block the start; the
        // parameters are still valid. Same advisory shape as blocked_now.
        refresh_now: refresh
          ? `'${refresh.tool_name}' is running and changes the substrate — start is refused until it finishes`
          : null,
      });
      return;
    },
  },

  {
    // ── POST /api/run/start ──────────────────────────────────────────────
    // ONE request launches ONE cell. The harness owns the sequence: it is
    // spawned with `run --variant <variant>` and appends the next cell to its campaign
    // itself, so a click is exactly one cell and a control-plane restart cannot
    // re-issue an index (there is no cursor here to reseed). The one exception
    // is the model's own serial rule (run-ledger.mjs): a second request for a
    // model already in flight is refused, never queued.
    method: "POST",
    path: "/api/run/start",
    async handle(req, res, url) {
      const payload = JSON.parse((await readBody(req)) || "{}");

      // The old per-request compaction mode is gone: compaction is the
      // installation's BENCH_COMPACT_ABOVE setting, resolved server-side below.
      // Refuse the old shape by name rather than silently ignoring a field the
      // caller still believes chooses the mode.
      if (payload && typeof payload === "object" && "compact" in payload) {
        sendJson(res, 400, refuse(
          "compact_field_removed",
          "the `compact` start field is gone — compaction is now the BENCH_COMPACT_ABOVE " +
            "setting, resolved by the server from the environment or .env",
        ));
        return;
      }

      const roster = await readRoster({ proxyUrl: args.proxyUrl, runtimeUrl: args.runtimeUrl });

      if (!roster.proxy_ok) {
        sendJson(res, 503, refuse("upstream_unwired", roster.reason ?? "model proxy unreachable"));
        return;
      }

      const run = await readRunState({ runsRoot: RUNS_ROOT });

      // The pause after each grade is the SERVER's dev mode, never a request
      // field: dev mode is on for operator review, off for an unattended
      // measurement. Bound into the token below so preview and start agree.
      const devPause = (await resolveDevMode({ benchRoot: BENCH_ROOT })).enabled === true;
      // The confirmed compaction setting, resolved by its Python entry point
      // exactly as preview resolved it — so the token check binds the same one.
      const compactSetting = await resolveCompactSetting(payload);
      // The confirmed helpers setting, resolved the same way as preview.
      const helperSetting = await resolveHelpersSetting(payload);

      // A missing required harness capability is refused HERE, before anything
      // is prepared or launched — with the item and the harness's own words.
      if (compactSetting.blocked === true) {
        const first = (compactSetting.refusals ?? [])[0] ?? null;
        const reason = first
          ? `${first.item}: ${first.message}`
          : "a required harness capability is missing for the compaction rule";
        sendJson(res, 400, refuse(
          "harness_capability_missing",
          reason,
          {
            harness: compactSetting.harness ?? null,
            refusals: compactSetting.refusals ?? [],
            warnings: compactSetting.warnings ?? [],
          },
        ));
        return;
      }
      if (helperSetting.blocked === true) {
        const first = (helperSetting.refusals ?? [])[0] ?? null;
        const reason = first
          ? `${first.item}: ${first.message}`
          : "a required harness capability is missing for the helpers setting";
        sendJson(res, 400, refuse(
          "harness_capability_missing",
          reason,
          {
            harness: helperSetting.harness ?? null,
            refusals: helperSetting.refusals ?? [],
            warnings: helperSetting.warnings ?? [],
          },
        ));
        return;
      }

      const check = await validateStart(payload, roster, run, {
        runsRoot: RUNS_ROOT,
        devPause,
        compactSetting,
        helperSetting,
      });
      if (!check.ok) {
        sendJson(res, 409, check);
        return;
      }

      const { model, variant, kind, cloud, requireTodos, graderWorkerTarget, challenge, resume } = check;

      // Argv array, no shell. Main-parser flags precede the subcommand
      // (argparse exits 2 otherwise). Cloud: --cloud --provider <vendor>
      // --model <model half>, which the harness composes into
      // {router}/{provider}/{model}.
      const argv = [RUN_SCRIPT];
      if (kind === "cloud") {
        argv.push("--cloud", "--provider", cloud.provider, "--model", cloud.model);
      } else {
        argv.push("--model", model);
      }
      // The cell writes to its model's campaign, resolved before spawn (it is echoed
      // back). The tree is ensured on first use; if it cannot be, the run falls back to
      // the legacy flat layout and says so (tree_error).
      let tree = null;
      let tree_error = null;
      try {
        tree = (await ensureTree(RUNS_ROOT)).active;
      } catch (err) {
        // Reported, because a flat run sits outside what a reset sweeps.
        tree = null;
        tree_error = String(err?.message ?? err);
        console.error(`[run] tree could not be ensured; filing this run in the legacy flat layout: ${tree_error}`);
      }
      const target = await campaignTargetFor({ model, kind, cloud }, RUNS_ROOT);

      // The challenge is pinned to the campaign: every cell builds the same one.
      const pinned = await pinnedChallengeFor(target.manifest_arg);
      if (pinned && challenge?.id && pinned !== challenge.id) {
        sendJson(res, 409, refuse(
          "challenge_pinned",
          `this baseline is measured on '${pinned}'. Its first cell built that, so every ` +
            `later cell builds it too — start a new baseline to measure '${challenge.id}'.`,
          { pinned, requested: challenge.id },
        ));
        return;
      }
      if (target.manifest_arg) argv.push("--manifest", target.manifest_arg);
      // `run` accepts only --variant, --proxy-base-url, --proxy-token-file; check new
      // flags against the subparser. Compaction is not an argv flag: the resolved
      // BENCH_COMPACT_ABOVE travels on the spawned env below. The harness APPENDS the
      // cell itself, so there is no --sequence-index and no plan size on this argv:
      // one click, one append, and the harness's own ordinal is the cell's address.
      argv.push("run", "--variant", variant);
      if (requireTodos) argv.push("--require-todos");
      // Pause after each grade is the dev-mode capability (devmode.mjs): the
      // harness flag is the only pause mechanism, and the server decides it.
      if (devPause) argv.push("--pause-after-grade");
      // Dev loop step 6: validated (dev mode only, a real check-point — under the
      // runs root or an absolute path anywhere — a known phase) and bound into the token above.
      if (resume) {
        argv.push("--resume-checkpoint", resume.checkpoint, "--resume-phase", String(resume.phase));
      }
      if (graderWorkerTarget != null) {
        argv.push("--grader-worker-target", String(graderWorkerTarget));
      }

      // The logs go inside the tree, so retiring the tree retires the logs.
      const logDir = tree ? join(RUNS_ROOT, tree) : RUNS_ROOT;
      // The cell's position, as its campaign manifest records it immediately
      // before spawn (campaignTargetFor). The harness owns the append, so this
      // is a CLAIM, not an address the harness is handed: the ledger and the log
      // name carry it, and every reader resolves a cell by requiring its own
      // directory (cellDirForRun) — a stale claim resolves nothing, never
      // another cell.
      const sequenceIndex = target.sequence_index;

      // ── PREPARE THE ONE CELL ── the log is opened and the notices/stat
      // baseline are written BEFORE the spawn, so a launch that dies at startup
      // still leaves a record that it was attempted; a launch that never
      // happens leaves no ghost log behind.
      const runId = newRunId();
      let fh;
      let logPath = null;
      try {
        ({ fh, logPath } = await openLaunchLog(logDir, variant, sequenceIndex));
        // This run's zero for monotonic stat sources, taken before the harness
        // exists (see captureStatsBaseline). Never blocks a launch.
        await captureStatsBaseline({ logPath });
        await notice(logPath, "run_queued", {
          detail: { model: model ?? null, variant: variant ?? null },
        });
      } catch (err) {
        await fh?.close().catch(() => {});
        if (logPath) await discardCellFiles(logPath);
        sendJson(res, 500, refuse(
          "launcher_failed",
          `the cell could not be prepared — ${err?.message ?? err}`,
          { log_path: logPath },
        ));
        return;
      }

      // ── LAUNCH THE CELL ── spawn detached and take the ledger slot at spawn.
      const env = { ...process.env };
      // The resolved compaction line the operator confirmed: the harness reads
      // BENCH_COMPACT_ABOVE at import, and the process env wins over .env.
      env.BENCH_COMPACT_ABOVE = compactSetting.off ? "off" : String(compactSetting.pct);
      // The resolved helpers setting the operator confirmed: the harness reads
      // BENCH_HELPERS at import, and the process env wins over .env.
      env.BENCH_HELPERS = helperSetting.off ? "off" : String(helperSetting.value);
      // Read by the harness at import; unset = its own default.
      if (challenge?.dir) env.BENCH_TASK_DIR = challenge.dir;
      // The harness writes run-scoped notices to the same file; `source` says
      // who spoke. A CLI launch runs identically without it.
      env.BENCH_NOTICES = noticesPathFor(logPath);

      let child;
      try {
        child = spawn(PYTHON, argv, {
          cwd: BENCH_ROOT,
          env,
          // stdin from /dev/null is mandatory: touching stdin would suspend the process.
          stdio: ["ignore", fh.fd, fh.fd],
          detached: true,
          shell: false,
        });
      } catch (err) {
        await fh.close().catch(() => {});
        await discardCellFiles(logPath);
        sendJson(res, 500, refuse(
          "launcher_failed",
          `spawn failed: ${err?.message ?? err}`,
          { log_path: logPath },
        ));
        return;
      }
      // The durable end-record: the cell is detached and can outlive this
      // request, so its exit is captured HERE — code/signal plus a log tail
      // — and merged into its launch record. A cell that ends is recorded as
      // ended with a reason, never erased. The handler must never throw.
      child.on("exit", (code, signal) => {
        try {
          const reason = signal ? `signal ${signal}` : `exit ${code ?? "?"}`;
          void readTail(logPath, 8192)
            .catch(() => "")
            .then((tail) => {
              try {
                recordCellEnded(runId, target.run_dir, {
                  reason,
                  code,
                  signal,
                  log_tail: tail || null,
                });
              } catch (err2) {
                console.error(`[run] exit record failed for ${runId}: ${err2?.message ?? err2}`);
              }
            });
        } catch (err2) {
          console.error(`[run] exit handler failed for ${runId}: ${err2?.message ?? err2}`);
        }
      });
      child.unref();
      await fh.close().catch(() => {});
      const pid = child.pid ?? null;

      // The ledger slot at spawn: the cell is tracked from the moment its
      // harness exists — through the startup window below — and the slot is
      // written through to the durable cell registry, so a control-plane
      // restart loses no pid. A cell that does not survive the window is
      // recorded ended there; the ledger never vouches for a dead cell.
      registerRun({
        run_id: runId,
        sequence_index: sequenceIndex,
        model,
        variant,
        kind,
        manifest_arg: target.manifest_arg ?? null,
        pid,
        started_at: Date.now(),
        log_path: logPath,
        run_dir: target.run_dir,
        finished: false,
        terminal_status: null,
        terminal_ok: null,
        ended: null,
      });

      // Startup liveness: the harness can die seconds after spawn (usage error,
      // import error, drift guard). Confirm it survived before claiming the cell
      // started; a cell that did not is recorded ended — durably, with the
      // reason — and refused with its log tail.
      const liveness = await confirmAlive(pid, { logPath });
      if (!liveness.ok) {
        recordCellEnded(runId, target.run_dir, {
          reason: "startup failed",
          code: null,
          signal: null,
          log_tail: liveness.log_tail ?? null,
        });
        sendJson(res, 500, refuse(
          "launch_crashed",
          `harness exited ${liveness.elapsed_ms}ms after launch (see log tail)`,
          { pid, log_path: logPath, tree_error, log_tail: liveness.log_tail ?? null },
        ));
        return;
      }

      // null tree_error is healthy; non-null means this run is filed outside
      // the tree. The dashboard's start consumer reads pid/log_path off it.
      sendJson(res, 200, { ok: true, pid, log_path: logPath, tree_error });
      return;
    },
  },

  {
    // ── POST /api/run/stop/preview ── abort one run: preview, then confirm.
    // `cell` is its address, `<run_dir>::<sequence_index>`; without one, the only
    // live run is meant, and with several going that is refused. stopRuns sends the
    // harness one SIGINT so it runs its own teardown (cell, sidecar, volume). An
    // aborted cell has no `progress` and is excluded from the convergence trend, so
    // it can never read as a measurement.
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
          `Anything this cell had measured is DISCARDED — a stopped cell writes no\n` +
          `progress, so it is excluded from the convergence trend and can never be\n` +
          `read as a result. Time and spend already incurred are not recoverable.`,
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
    // ── GET /api/preflight ── runs scripts/bench_preflight.py and returns its
    // checks, so the board and the CLI give the same answer. The JSON is the last
    // line that parses (a library greets on stdout).
    method: "GET",
    path: "/api/preflight",
    async handle(req, res, url) {
      const model = url.searchParams.get("model") || "";
      const argv = [join(BENCH_ROOT, "scripts", "bench_preflight.py"), "--json"];
      if (model) argv.push("--model", model);
      const cloudProvider = url.searchParams.get("provider");
      if (cloudProvider) argv.push("--cloud", "--provider", cloudProvider);

      const out = await new Promise((done) => {
        execFile(PYTHON, argv, { cwd: BENCH_ROOT, timeout: 120000 }, (err, stdout, stderr) =>
          done({ err, stdout: String(stdout ?? ""), stderr: String(stderr ?? "") }),
        );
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
    // ── GET /api/tui ── a frame of the attached view, from a read-only pty
    // capture. Polling keeps it alive; it stops when polling stops. `?cell=`
    // is the cell's address, `<run_dir>::<sequence_index>` — the key every
    // per-cell read uses, and one that survives a control-plane restart (the
    // ledger's run_id does not). Its session id and its own serve URL come from
    // its cell.start record. There is no default cell: none given is a 400.
    method: "GET",
    path: "/api/tui",
    async handle(req, res, url) {
      const cell = parseCellKey(url.searchParams.get("cell"));
      if (!cell) {
        sendJson(res, 400, { error: "cell required: <run_dir>::<sequence_index>" });
        return;
      }
      // ?helper=<session_id> mirrors a helper stream: its session id wins over
      // the lead's, and its capture key is distinct so both can coexist.
      const helper = url.searchParams.get("helper") || null;
      const sessionId = helper ?? (await cellSessionId(RUNS_ROOT, cell.runDir, cell.sequenceIndex));
      const serveUrl = await cellServeUrl(RUNS_ROOT, cell.runDir, cell.sequenceIndex);
      const key = helper ? `${cell.key}::${helper}` : cell.key;
      const running = (await liveRunDirs()).includes(cell.runDir);
      sendJson(res, 200, {
        ...(running ? tui.pollFor(key, sessionId, serveUrl) : tui.notRunning(key, sessionId)),
        cell: cell.key,
        helper: helper ?? null,
        // Stated on the surface: this is a second client, not a screen-share.
        note: "second attach client — same session, independent scroll position",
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
 * pattern (/^(a|b)-cell-|^cell-/) and gate-events.mjs's -s<NNNN>.log suffix. Every
 * campaign's first cell is 0, so two models started in the same second claim the
 * same name: the later one takes the next second.
 */
export async function openLaunchLog(dir, variant, sequenceIndex) {
  for (;;) {
    const stamp = new Date().toISOString().replace(/[-:]/g, "").replace(/\.\d+Z$/, "");
    const logPath = join(dir, `${variant}-cell-${stamp}-s${String(sequenceIndex).padStart(4, "0")}.log`);
    try {
      return { logPath, fh: await open(logPath, "ax") };
    } catch (err) {
      if (err?.code !== "EEXIST") throw err;
    }
    await new Promise((resolve) => setTimeout(resolve, 1005 - (Date.now() % 1000)));
  }
}

/**
 * A prepared cell that never launches leaves no trace: its log, the notices
 * file beside it and its stat baseline are ghosts the run state could read as
 * live. Unlink all three, ignoring what is not there.
 */
async function discardCellFiles(logPath) {
  for (const f of [logPath, noticesPathFor(logPath), baselinePathFor(logPath)]) {
    await unlink(f).catch(() => {});
  }
}

/** The challenge this campaign started on (from the run manifest), or null. */async function pinnedChallengeFor(manifestArg) {
  if (!manifestArg) return null;
  try {
    const dir = manifestArg.slice(0, manifestArg.lastIndexOf("/"));
    const raw = await readFile(join(dir, "manifest.run-manifest.json"), "utf8");
    const declared = String(JSON.parse(raw)?.challenge ?? "").trim();
    return declared || null;
  } catch {
    return null;
  }
}
