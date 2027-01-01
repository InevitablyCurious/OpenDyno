// CONTROL PLANE — START VALIDATION: everything a start must satisfy, each with its
// own reason. Preview and start run the same checks; only the start needs the
// token, because handing it out is what the preview is for.

import { readFile, stat } from "node:fs/promises";
import { isAbsolute, join, relative, resolve } from "node:path";
import { findChallenge } from "../challenges.mjs";
import { confirmationToken, restatement, refuse } from "../contract.mjs";
import { readKey } from "../env-file.mjs";
import { hasPrice, modelCard } from "../providers.mjs";
import { readSetup, setupModels } from "../setups.mjs";
import { substrateRefreshInFlight } from "../tooljobs.mjs";
import { BENCH_ROOT } from "../state.mjs";

/** The proven harnesses, from the one place that says them (harness_versions.py VERSIONS). */
async function readHarnessRegistry() {
  try {
    const text = await readFile(join(BENCH_ROOT, "harness", "harness_versions.py"), "utf8");
    const opencode = /^OPENCODE_VERSION = "([^"]+)"/m.exec(text)?.[1] ?? null;
    const hermes = /^HERMES_VERSION = "([^"]+)"/m.exec(text)?.[1] ?? null;
    const out = [];
    const entry = /ProvenVersion\(\s*harness="([^"]+)",\s*version=([^,\n)]+),/g;
    let m;
    while ((m = entry.exec(text)) !== null) {
      const harness = m[1];
      let version = m[2].trim();
      if (version === "OPENCODE_VERSION") version = opencode ?? "";
      else if (version === "HERMES_VERSION") version = hermes ?? "";
      else version = version.replace(/^["']|["']$/g, "");
      if (harness && version) out.push({ id: harness, name: harness, version });
    }
    return out;
  } catch {
    return [];
  }
}

/** The harnesses a run can use, with the version each pins, for the start screen. */
export async function readHarnesses() {
  return readHarnessRegistry();
}

/** How many helpers a setup that brings some may use if nobody says (harness/helpers_setting.py). */
const SETUP_HELPERS = "unlimited";

/** Harnesses whose older-run resume keeps the legacy "older opencode" wording. */
const OLDER_RESUME_HARNESSES = new Set(["opencode"]);

/** What a start gets that doesn't say how many helpers: BENCH_HELPERS as the harness reads it. */
export async function usualHelpers({ setupHasHelpers = false } = {}) {
  return (await readKey("BENCH_HELPERS", { benchRoot: BENCH_ROOT })) ?? (setupHasHelpers ? SETUP_HELPERS : "off");
}

/** How many helpers may work at once: what the request says, or null for the usual. */
function readHelpers(raw) {
  if (raw === undefined || raw === null || raw === "") return { asked: null };
  const asked = String(raw).toLowerCase();
  if (/^([1-8]|off|unlimited)$/.test(asked)) return { asked };
  return { refused: refuse("helpers", "helpers at once is a whole number from 1 to 8, unlimited, or off") };
}

/** Dollars a run may cost, or null for no limit. */
function readSpendLimit(raw, cards) {
  if (raw === undefined || raw === null || raw === "") return { spendLimit: null };
  const limit = Number(raw);
  if (!Number.isFinite(limit) || limit <= 0) {
    return { refused: refuse("spend_limit", "the spend limit is dollars above 0, like 20, or empty") };
  }
  const unknown = cards.find((card) => !hasPrice(card));
  if (unknown) {
    return { refused: refuse("spend_limit", `a spend limit needs the price of ${unknown.model} for in and out: without them nobody can tell when it is reached`) };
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
 * Check a start request. `settings(card, { helpers, setupHasHelpers })` reads the
 * compaction and helpers settings for what was asked for. `devPause` is the SERVER's
 * dev mode, never a request field; it is part of the token, so a preview shown in one
 * mode cannot start a run in the other.
 */
export async function validateStart(
  payload,
  { settings, requireConfirm = true, runsRoot = null, allowRefresh = false, allowBlockedCapability = false, devPause = false },
) {
  const harnesses = await readHarnesses();
  const harness = payload?.harness ?? harnesses[0]?.id;
  if (!harnesses.some((h) => h.id === harness)) {
    return refuse("harness_unknown", `"${harness}" can't be used yet. Possible today: ${harnesses.map((h) => h.id).join(", ")}`);
  }
  const chosen = await modelCard(payload?.model, { benchRoot: BENCH_ROOT });
  if (!chosen.ok) return refuse(chosen.code, chosen.reason);
  const { card } = chosen;
  let setup = null;
  if (payload?.tools) {
    const found = await readSetup(payload.tools);
    if (!found.ok) return found;
    if (found.setup.harness !== harness) {
      return refuse("setup_harness", `${found.setup.name} is made for ${found.setup.harness}, and this start is on ${harness}`);
    }
    const { agents, cards, wrong } = await setupModels(found.setup, card);
    if (wrong.length) return refuse("setup_models", wrong.join("\n"));
    setup = { ...found.setup, agents, cards };
  }
  const { spendLimit, refused } = readSpendLimit(payload?.spend_limit, [card, ...(setup?.cards ?? [])]);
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

  const { compactSetting, helperSetting } = await settings(card, { helpers: asked, setupHasHelpers: Boolean(setup?.helpers.length), harness });
  const unfit = settingRefusal(compactSetting, "compact", allowBlockedCapability)
    ?? settingRefusal(helperSetting, "helper", allowBlockedCapability);
  if (unfit) return unfit;
  const compact = compactSetting.off ? "off" : String(compactSetting.pct);
  const helpers = helperSetting.off ? "off" : String(helperSetting.value);

  const resumed = await resolveResume(payload?.resume, { runsRoot, devPause, harness });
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

  // A setup starts only as it was checked. The preview is shown all the same.
  if (setup && requireConfirm) {
    const { check } = setup;
    if (!check?.holds) return refuse("setup_unchecked", `${setup.name} hasn't been checked as it is now: make check TOOLS=${setup.name}`);
    if (!check.ready) return refuse("setup_not_ready", `${setup.name} isn't ready:\n${check.lines.join("\n")}`);
  }

  const run = { card, harness, spendLimit, compact, helpers, helpersAtOnce: helperSetting.harness?.helpers_at_once ?? null, devPause, resume, setup, challenge: challenge?.id ?? null };
  const token = confirmationToken(run);
  if (requireConfirm && payload?.confirm !== token) {
    return refuse(
      "bad_confirmation",
      "this isn't what the preview showed: something changed in between. Look at it again and confirm.",
      { expected_token: token, restatement: restatement(run) },
    );
  }
  return { ...run, ok: true, token, restatement: restatement(run), compactSetting, helperSetting, challenge, graderWorkerTarget };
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
export async function resolveResume(raw, { runsRoot, devPause, harness = "opencode" }) {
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
  const at = recordedHarness ? recordedHarness.lastIndexOf("@") : -1;
  const recordedName = at > 0 ? recordedHarness.slice(0, at) : null;
  const recordedVersion = at >= 0 ? recordedHarness.slice(at + 1) : null;
  const selected = (await readHarnesses()).find((h) => h.id === harness) ?? null;
  if (!recordedName || !recordedVersion || !selected || recordedName !== harness || recordedVersion !== selected.version) {
    // The exact older-opencode wording stays for a harness in
    // OLDER_RESUME_HARNESSES (or with no recorded harness, which reads the same
    // way); any other harness, or a run recorded on a different one, gets its
    // own harness named.
    const sameKind = recordedName === null || OLDER_RESUME_HARNESSES.has(recordedName);
    const reason = OLDER_RESUME_HARNESSES.has(harness) && sameKind
      ? "This run was made on an older opencode and cannot be resumed — start a new run."
      : `This run was made on a different ${harness} or version and cannot be resumed — start a new run.`;
    return { refused: refuse("resume_older_opencode", reason) };
  }
  return { resume: { checkpoint: abs, rel, phase, attempt: meta?.attempt ?? null } };
}
