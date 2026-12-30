// CONTROL PLANE — START VALIDATION: every precondition a start must satisfy,
// each with its own reason; finishValidate is the substrate-blind half both
// substrates share, and the one place the resolved compaction setting is bound
// into the confirmation token.

import { readFile, stat } from "node:fs/promises";
import { isAbsolute, join, relative, resolve } from "node:path";
import { findChallenge } from "../challenges.mjs";
import { confirmationToken, restatement, refuse, benchPurpose } from "../contract.mjs";
import {
  resolveCloudModel,
  readCloudKey,
  CLOUD_API_KEY_ENV,
} from "../cloud.mjs";
import { substrateRefreshInFlight } from "../tooljobs.mjs";
// The serial gate's one source of in-flight truth: the N-slot run ledger.
import { inFlightModels } from "../run-ledger.mjs";
import { args, BENCH_ROOT } from "../state.mjs";

const OPENCODE_ARG = "ARG OPENCODE_VERSION=";

/** The opencode version the worker Dockerfile pins, or null when it pins none. */
async function pinnedOpencodeVersion() {
  try {
    const dockerfile = join(BENCH_ROOT, "images", "worker", "Dockerfile");
    for (const line of (await readFile(dockerfile, "utf8")).split(/\r?\n/)) {
      if (line.startsWith(OPENCODE_ARG)) return line.slice(OPENCODE_ARG.length).trim();
    }
  } catch {
    /* no worker Dockerfile = no pin to compare against */
  }
  return null;
}

/**
 * Validate a start request. Preview runs every parameter check but cannot
 * require the confirmation token (minting it is what preview is for); start
 * requires it. `devPause` is the SERVER's dev mode (devmode.mjs), resolved by
 * the route: it is not a request field, and it is bound into the token so a
 * preview shown in one mode cannot start a run in the other.
 */
export async function validateStart(
  payload,
  roster,
  run,
  { requireConfirm = true, runsRoot = null, allowRefresh = false, devPause = false, compactSetting = null, helperSetting = null, allowBlockedCapability = false } = {},
) {
  const model = typeof payload?.model === "string" ? payload.model.trim() : "";
  const variant = payload?.variant === "b" || payload?.variant === "a" ? payload.variant : null;
  // Absent = the installation's default challenge. Named, it must exist and be
  // runnable.
  const challengeId = typeof payload?.challenge === "string" ? payload.challenge.trim() : "";
  // Grading machine share, validated here; absent = the container's default.
  const rawTarget = Number(payload?.graderWorkerTarget);
  const graderWorkerTarget =
    Number.isFinite(rawTarget) && rawTarget > 0 && rawTarget <= 1 ? rawTarget : null;
  // The substrate is declared (`kind`), never sniffed from the model id.
  // Defaults to local; anything else is refused by name.
  const kind = payload?.kind === "cloud" ? "cloud" : payload?.kind === "local" || payload?.kind === undefined || payload?.kind === null ? "local" : String(payload.kind);

  // ── THE SERIAL GATE ── PER MODEL, from the run ledger (run-ledger.mjs):
  // a model with a cell in flight is serial until that cell closes, because a
  // second concurrent cell on it contends for its single resident slot and
  // corrupts the timing evidence of both. Different models may run
  // concurrently — another model's cell never blocks this start.
  // `run.can_start` is the caller's now-fact channel, not a second in-flight
  // source: preview passes can_start:true to skip the gate (reviewing stays
  // possible while a cell is in flight; the advisory rides the preview answer
  // — routes/run.mjs), and a run state that sees nothing live skips it too,
  // so a ledger slot whose process AND log are both gone never wedges the
  // model shut.
  if (run?.can_start !== true && inFlightModels().has(model)) {
    return refuse("run_in_flight", `a cell for ${model} is already in flight — this model is serial`);
  }
  // The symmetric guard: a substrate-changing refresh (refuse_while_running)
  // may not overlap a cell, and a cell may not launch onto a moving substrate.
  // Preview skips it like the serial gate — reviewing stays possible; the
  // advisory rides the preview answer (routes/run.mjs).
  if (!allowRefresh) {
    const refresh = substrateRefreshInFlight(BENCH_ROOT);
    if (refresh) {
      return refuse(
        "refresh_in_flight",
        `'${refresh.tool_name}' is running and changes what a cell would be measured ` +
          `against — launching now would contaminate the measurement. Wait for it to ` +
          `finish; the ☰ menu shows it live.`,
        { tool_id: refresh.tool_id, job_id: refresh.id },
      );
    }
  }
  if (kind !== "local" && kind !== "cloud") {
    return refuse("unknown_kind", `'${kind}' is not a substrate — it is 'local' (the relay proxy) or 'cloud' (a routed vendor API)`);
  }
  if (!variant) {
    return refuse("org_required", "variant must be 'b' (test) or 'a' (baseline)");
  }
  if (!model) {
    return refuse("unknown_model", "no model selected");
  }

  // Cloud differs only in the identity checks (it isn't on the local roster).
  // It returns an `entry` in the roster's shape so everything after — baseline
  // gate, token — is shared, with one copy of the baseline gate.
  if (kind === "cloud") {
    const cloud = resolveCloudModel(model);
    if (!cloud.ok) return refuse(cloud.code, cloud.reason);

    // The key is checked here, before a campaign folder is built.
    const key = await readCloudKey({ benchRoot: BENCH_ROOT });
    if (!key.present) {
      return refuse("cloud_key_missing", key.reason, { env: CLOUD_API_KEY_ENV });
    }

    const cloudEntry = {
      id: cloud.key,
      upstream_model: cloud.slug,
      bench_eligible: true,
      purpose: benchPurpose(),
      resident: null,
      declared_context: cloud.context,
      max_context: cloud.context,
      retired_reason: null,
    };
    return await finishValidate(
      { model, variant, kind, entry: cloudEntry, cloud, compactSetting, helperSetting, graderWorkerTarget, challengeId },
      { requireConfirm, runsRoot, payload, devPause, allowBlockedCapability },
    );
  }

  const entry = roster.models.find((m) => m.id === model);
  if (!entry) {
    return refuse(
      "unknown_model",
      `'${model}' is not served by the proxy roster at ${args.proxyUrl}`,
    );
  }
  if (!entry.bench_eligible) {
    // A retired alias and an interactive slot are refused with different reasons.
    if (entry.retired_reason) {
      return refuse("model_retired", `'${model}' — ${entry.retired_reason}`);
    }
    return refuse(
      "model_not_eligible",
      `'${model}' is an interactive slot (purpose=${entry.purpose ?? "unknown"}), not a bench ` +
        "alias. Running a benchmark on it contends with live daily-driver use and " +
        "produces a measurement that cannot be defended.",
    );
  }

  return await finishValidate(
    { model, variant, kind, entry, cloud: null, compactSetting, helperSetting, challengeId },
    { requireConfirm, runsRoot, payload, devPause, allowBlockedCapability },
  );
}

/**
 * RESUME FROM A CHECK-POINT (dev loop step 6). `payload.resume` is
 * `{ checkpoint, phase? }`: a `cp-NN` directory — relative to the runs root
 * (which denotes "inside the runs root"), or an absolute path anywhere (e.g. an
 * archived check-point outside it) and, for a check-point recorded before it carried
 * its build phase, the phase-plan index it was graded at. Dev mode only — a
 * resumed cell skips the work before its check-point and is never a
 * measurement. Returns `{ resume }` (null when absent) or `{ refused }`.
 */
export async function resolveResume(raw, { runsRoot, devPause }) {
  if (raw === undefined || raw === null) return { resume: null };
  if (!devPause) {
    return { refused: refuse("resume_needs_dev_mode",
      "resuming from a check-point is a dev-mode run — turn dev mode on first") };
  }
  const given = typeof raw?.checkpoint === "string" ? raw.checkpoint.trim() : "";
  if (!given || !runsRoot) {
    return { refused: refuse("resume_checkpoint_missing", "name the check-point directory (…/checkpoints/cp-NN)") };
  }
  const abs = isAbsolute(given) ? resolve(given) : resolve(runsRoot, given);
  // An ABSOLUTE path may live anywhere (the archive) and is validated
  // structurally (cp.json + tree/ below) rather than by containment. A
  // RELATIVE path still means "inside the runs root" and must stay there.
  const givenAbsolute = isAbsolute(given);
  const rel = givenAbsolute ? abs : relative(resolve(runsRoot), abs);
  if (!givenAbsolute && (!rel || rel.startsWith("..") || isAbsolute(rel))) {
    return { refused: refuse("resume_checkpoint_outside", `${given} is not under the runs root`) };
  }
  let meta = null;
  try {
    const tree = await stat(join(abs, "tree"));
    if (!tree.isDirectory()) throw new Error("tree is not a directory");
    meta = JSON.parse(await readFile(join(abs, "cp.json"), "utf8"));
  } catch (err) {
    return { refused: refuse("resume_checkpoint_invalid",
      `${rel} is not a check-point (needs cp.json and tree/): ${err?.message ?? err}`) };
  }
  const asked = raw?.phase === undefined || raw?.phase === null ? null : Number(raw.phase);
  if (asked !== null && !(Number.isInteger(asked) && asked > 0)) {
    return { refused: refuse("resume_phase_invalid", "phase must be a positive whole number") };
  }
  const recorded = Number.isInteger(meta?.build_phase) ? meta.build_phase : null;
  if (asked !== null && recorded !== null && asked !== recorded) {
    return { refused: refuse("resume_phase_conflict",
      `${rel} was graded at phase ${recorded}, not ${asked}`) };
  }
  const phase = asked ?? recorded;
  if (phase === null) {
    return { refused: refuse("resume_phase_unknown",
      `${rel} records no build phase — pass the phase it was graded at`) };
  }
  // ── OLD-RUN GATE ── a check-point is a snapshot of the worker that made it:
  // a run made on an older opencode cannot be resumed. The source cell records
  // its harness as name@version in fingerprint.json; refuse when it recorded
  // none or a version other than the worker Dockerfile's current pin.
  const sourceCell = join(abs, "..", "..");
  let recordedHarness = null;
  try {
    const fp = JSON.parse(await readFile(join(sourceCell, "fingerprint.json"), "utf8"));
    const h = fp?.values?.harness;
    recordedHarness = typeof h === "string" ? h : null;
  } catch { /* absent = unknown */ }
  const recordedVersion = recordedHarness ? recordedHarness.split("@").pop() : null;
  const pinned = await pinnedOpencodeVersion();
  if (pinned && (!recordedVersion || recordedVersion !== pinned)) {
    return { refused: refuse("resume_older_opencode",
      "This run was made on an older opencode and cannot be resumed — start a new run.") };
  }
  return { resume: { checkpoint: abs, rel, phase, attempt: meta?.attempt ?? null } };
}

/**
 * Every rule blind to the substrate, i.e. everything but identity. One copy
 * of the baseline gate for both substrates. `entry` is the roster row, or a
 * synthesised row of the same shape for cloud.
 */
export async function finishValidate(
  { model, variant, kind, entry, cloud, compactSetting = null, helperSetting = null, graderWorkerTarget = null, challengeId = "" },
  { requireConfirm, runsRoot, payload, devPause = false, allowBlockedCapability = false },
) {
  // ── NO BASELINE GATE ── a variant B cell launches standalone. There is no floor to
  // pick and none to require: its Δ is read afterwards against the average of
  // every baseline sharing its fingerprint (models-ledger.mjs `deltaOf`), and it
  // states "no baselines on this fingerprint" rather than inventing a zero. A
  // missing baseline is therefore a fact about the history, never a lock on the
  // launch — the only gates left are capacity (the N-slot ledger) and the
  // roster's own eligibility.

  // The route resolves BENCH_COMPACT_ABOVE through its one Python resolver
  // (env, then .env, then default 70) and passes the setting in. A setting that
  // did not resolve is refused BY NAME — the resolver's own reason names the
  // bad value. Otherwise it binds as "off" or the percentage.
  if (!compactSetting || compactSetting.ok === false) {
    return refuse(
      "bad_compact_setting",
      compactSetting?.reason ?? "the compaction setting could not be resolved",
    );
  }
  // The harness statement is checked against what the rule needs. A missing
  // required capability refuses the run by name; preview opts out so the start
  // screen can show the refusal as a dead line instead of a blank field.
  if (compactSetting.blocked === true && !allowBlockedCapability) {
    const first = Array.isArray(compactSetting.refusals) ? compactSetting.refusals[0] : null;
    return refuse(
      "harness_capability_missing",
      first
        ? `${first.item}: ${first.message}`
        : "a required harness capability is missing for the compaction rule",
      {
        harness: compactSetting.harness ?? null,
        refusals: compactSetting.refusals ?? [],
        warnings: compactSetting.warnings ?? [],
      },
    );
  }
  const compact = compactSetting.off ? "off" : String(compactSetting.pct);

  // The route resolves BENCH_HELPERS through its one Python resolver (env,
  // then .env, then off) and passes the setting in. A setting that did not
  // resolve is refused BY NAME; otherwise it binds as "off" or the whole
  // number (1–8). Absence is a fact (helpers off), so the fingerprint omits it.
  if (!helperSetting || helperSetting.ok === false) {
    return refuse(
      "bad_helper_setting",
      helperSetting?.reason ?? "the helpers setting could not be resolved",
    );
  }
  // The harness statement is checked against what the helpers rule needs. A
  // missing required capability refuses the run by name; preview opts out so
  // the start screen can show the refusal as a dead line instead of a blank field.
  if (helperSetting.blocked === true && !allowBlockedCapability) {
    const first = Array.isArray(helperSetting.refusals) ? helperSetting.refusals[0] : null;
    return refuse(
      "harness_capability_missing",
      first
        ? `${first.item}: ${first.message}`
        : "a required harness capability is missing for the helpers setting",
      {
        harness: helperSetting.harness ?? null,
        refusals: helperSetting.refusals ?? [],
        warnings: helperSetting.warnings ?? [],
      },
    );
  }
  const helpers = helperSetting.off ? "off" : String(helperSetting.value);

  const resumed = await resolveResume(payload?.resume, { runsRoot, devPause });
  if (resumed.refused) return resumed.refused;
  const resume = resumed.resume;

  // The pause after each grade is the server's dev mode (devmode.mjs), derived
  // by the route and passed in: it halts the run for a human every grade, which
  // is not a scorable automated measurement, and no request field can turn it on.
  const expected = confirmationToken({ model, variant, kind, compact, helpers, devPause, resume });
  if (requireConfirm && payload?.confirm !== expected) {
    return refuse(
      "bad_confirmation",
      "the confirmation did not match these parameters — they changed after the " +
        "preview was shown. Review the restatement and confirm again.",
      {
        expected_token: expected,
        restatement: restatement({ model, variant, kind, cloud, compact, helpers, devPause, resume }),
      },
    );
  }

  let challenge = null;
  if (challengeId) {
    challenge = await findChallenge(BENCH_ROOT, challengeId);
    if (!challenge) {
      return refuse("challenge_unknown",
        `no challenge '${challengeId}' — clone it into challenges/ or pick one the board lists`);
    }
    if (!challenge.ready) {
      return refuse("challenge_not_runnable",
        `'${challengeId}' cannot be run: ${challenge.blocked_reason}`);
    }
  }

  return { ok: true, model, variant, kind, entry, cloud, compact, helpers, graderWorkerTarget, challenge, resume };
}
