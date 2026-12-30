// CONTROL PLANE — START VALIDATION: everything a start must satisfy, each with its
// own reason. Preview and start run the same checks; only the start needs the
// token, because handing it out is what the preview is for.

import { readFile, stat } from "node:fs/promises";
import { isAbsolute, join, relative, resolve } from "node:path";
import { findChallenge } from "../challenges.mjs";
import { confirmationToken, restatement, refuse } from "../contract.mjs";
import { readKey } from "../env-file.mjs";
import { hasPrice, modelCard } from "../providers.mjs";
import { substrateRefreshInFlight } from "../tooljobs.mjs";
import { BENCH_ROOT } from "../state.mjs";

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

/** The harnesses a run can use today. */
const HARNESSES = ["opencode"];

/** The same, with the version the worker image pins, for the start screen. */
export async function readHarnesses() {
  return [{ id: "opencode", name: "opencode", version: await pinnedOpencodeVersion() }];
}

/** What a start gets that doesn't say how many helpers: BENCH_HELPERS as the harness reads it. */
export async function usualHelpers() {
  return (await readKey("BENCH_HELPERS", { benchRoot: BENCH_ROOT })) ?? "off";
}

/** How many helpers may work at once: what the request says, or null for the usual. */
function readHelpers(raw) {
  if (raw === undefined || raw === null || raw === "") return { asked: null };
  const asked = String(raw).toLowerCase();
  if (asked === "off" || /^[1-8]$/.test(asked)) return { asked };
  return { refused: refuse("helpers", "helpers at once is a whole number from 1 to 8, or off") };
}

/** Dollars a run may cost, or null for no limit. */
function readSpendLimit(raw, card) {
  if (raw === undefined || raw === null || raw === "") return { spendLimit: null };
  const limit = Number(raw);
  if (!Number.isFinite(limit) || limit <= 0) {
    return { refused: refuse("spend_limit", "the spend limit is dollars above 0, like 20, or empty") };
  }
  if (!hasPrice(card)) {
    return { refused: refuse("spend_limit", "a spend limit needs the model's price for in and out: without them nobody can tell when it is reached") };
  }
  return { spendLimit: limit };
}

/** A setting script's answer that rules a start out, or null. */
function settingRefusal(setting, what, allowBlocked) {
  if (!setting || setting.ok === false) {
    return refuse(`bad_${what}_setting`, setting?.reason ?? `the ${what} setting could not be read`);
  }
  if (setting.blocked !== true || allowBlocked) return null;
  const first = setting.refusals?.[0];
  return refuse(
    "harness_capability_missing",
    first ? `${first.item}: ${first.message}` : `the harness can't do what the ${what} setting asks for`,
    { harness: setting.harness ?? null, refusals: setting.refusals ?? [], warnings: setting.warnings ?? [] },
  );
}

/**
 * Check a start request. `settings(card, { helpers })` reads the compaction and helpers
 * settings for the model and the helpers that were asked for. `devPause` is the SERVER's
 * dev mode, never a request field; it is part of the token, so a preview shown in one
 * mode cannot start a run in the other.
 */
export async function validateStart(
  payload,
  { settings, requireConfirm = true, runsRoot = null, allowRefresh = false, allowBlockedCapability = false, devPause = false },
) {
  const harness = payload?.harness ?? HARNESSES[0];
  if (!HARNESSES.includes(harness)) {
    return refuse("harness_unknown", `"${harness}" can't be used yet. Possible today: ${HARNESSES.join(", ")}`);
  }
  if (payload?.tools) {
    return refuse("tools_unsupported", "a tools folder can't be used yet: leave tools empty");
  }
  const chosen = await modelCard(payload?.model, { benchRoot: BENCH_ROOT });
  if (!chosen.ok) return refuse(chosen.code, chosen.reason);
  const { card } = chosen;
  const { spendLimit, refused } = readSpendLimit(payload?.spend_limit, card);
  if (refused) return refused;
  const { asked, refused: noHelpers } = readHelpers(payload?.helpers);
  if (noHelpers) return noHelpers;

  // A rebuild that changes what a run would be measured with must finish first.
  // The preview may be read meanwhile.
  const refresh = allowRefresh ? null : substrateRefreshInFlight(BENCH_ROOT);
  if (refresh) {
    return refuse(
      "refresh_in_flight",
      `'${refresh.tool_name}' is running and changes what a run is measured with. Wait for it to finish; the ☰ menu shows it live.`,
      { tool_id: refresh.tool_id, job_id: refresh.id },
    );
  }

  const { compactSetting, helperSetting } = await settings(card, { helpers: asked });
  const unfit = settingRefusal(compactSetting, "compact", allowBlockedCapability)
    ?? settingRefusal(helperSetting, "helper", allowBlockedCapability);
  if (unfit) return unfit;
  const compact = compactSetting.off ? "off" : String(compactSetting.pct);
  const helpers = helperSetting.off ? "off" : String(helperSetting.value);

  const resumed = await resolveResume(payload?.resume, { runsRoot, devPause });
  if (resumed.refused) return resumed.refused;
  const { resume } = resumed;

  // Without a name: the installation's default challenge.
  const challengeId = typeof payload?.challenge === "string" ? payload.challenge.trim() : "";
  const challenge = challengeId ? await findChallenge(BENCH_ROOT, challengeId) : null;
  if (challengeId && !challenge) {
    return refuse("challenge_unknown", `no challenge '${challengeId}': clone it into challenges/ or pick one the board lists`);
  }
  if (challenge && !challenge.ready) {
    return refuse("challenge_not_runnable", `'${challengeId}' cannot be run: ${challenge.blocked_reason}`);
  }

  // Grading machine share; absent = the container's default.
  const target = Number(payload?.graderWorkerTarget);
  const graderWorkerTarget = Number.isFinite(target) && target > 0 && target <= 1 ? target : null;

  const run = { card, harness, spendLimit, compact, helpers, devPause, resume };
  const token = confirmationToken(run);
  if (requireConfirm && payload?.confirm !== token) {
    return refuse(
      "bad_confirmation",
      "this isn't what the preview showed: something changed in between. Look at it again and confirm.",
      { expected_token: token, restatement: restatement(run) },
    );
  }
  return { ok: true, ...run, token, restatement: restatement(run), compactSetting, helperSetting, challenge, graderWorkerTarget };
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
