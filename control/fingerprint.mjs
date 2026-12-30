// FINGERPRINT — what a run ran on, as one short code. The harness writes every input
// into the run's fingerprint.json when it starts (harness/fingerprint.py); this turns
// that record into the code. Two runs with the same code ran on the same things.

import { createHash } from "node:crypto";

/** The inputs, in the order they go into the code. */
export const FINGERPRINT_INPUTS = [
  {
    name: "chunk_plan_hash",
    reason: "build prompts + AGENTS.md notes + failure prompts (the whole prompts dir)",
  },
  {
    name: "grader_hash",
    reason: "grader/gate suite — a changed test changes what a failure count means",
  },
  { name: "model", reason: "which model was measured" },
  { name: "model_card", reason: "where it was served, its context size and its prices" },
  { name: "challenge", reason: "which task was measured" },
  {
    name: "compaction",
    reason: "the compaction rule in force (e.g. new phases, and above 70% of 262144, or off)",
  },
  {
    name: "helpers",
    reason: "the helper switch in force (off, or the max helpers at once)",
  },
  { name: "scaffold_hash", reason: "the starter files" },
  { name: "golden_hash", reason: "the reference solution" },
  {
    name: "worker_image",
    reason: "the container build (pinned opencode/node/playwright/chromium)",
  },
  {
    name: "harness_hash",
    reason: "the harness code that drove the cell (git status is not enough alone)",
  },
  {
    name: "source_commit",
    reason: "the commit the tree stood on when the cell started",
  },
  {
    name: "source_dirty",
    reason: "uncommitted changes — a dirty run is not reproducible from its commit",
  },
  {
    name: "worker_source_digest",
    reason: "what was baked into the worker image from this source tree",
  },
  { name: "harness", reason: "the agent harness name@version inside the worker (e.g. opencode@2.7.0)" },
  {
    name: "grader_image",
    reason: "the grader container that turns a run into a failure count",
  },
  {
    name: "helper_kind",
    reason: "how helpers work relative to the lead (lead-waits or background) — helpers on only",
  },
  {
    name: "helper_levels",
    reason: "how many levels of helpers are allowed or knowable — helpers on only",
  },
  {
    name: "helper_models",
    reason: "the sorted allowed models for lead + helpers, comma-joined — helpers on only",
  },
  {
    name: "harness_version",
    reason: "the running harness version behind the harness@version input — helpers on only",
  },
  { name: "setup", reason: "the person's tools: name, files, and which agent ran on which model — with a setup only" },
];

/**
 * Inputs whose ABSENCE is a recorded fact, not a gap. Runs from before the model card
 * have no `model_card`, a run without a setup has no `setup`; Python writes `helpers`
 * and the four helper fields (`helper_kind`, `helper_levels`, `helper_models`,
 * `harness_version`) only when the helpers setting is on
 * (harness/fingerprint.py), so a helpers-off cell and every cell recorded
 * before the setting existed carry none of those keys and must still
 * fingerprint — the hash omits them, byte-identical to before.
 */
const OPTIONAL_INPUTS = new Set([
  "model_card",
  "helpers",
  "helper_kind",
  "helper_levels",
  "helper_models",
  "harness_version",
  "setup",
]);

/**
 * Canonical fingerprint: values copied in FINGERPRINT_INPUTS order, hash over
 * the JSON.stringify of each value joined with "\n" in that same order — so
 * the hash is independent of the caller's key insertion order. Fails loud on
 * a missing required input rather than hashing an empty slot; an optional
 * input that is absent (`helpers` off) is left out of both copy and hash.
 */
export function computeFingerprint(values) {
  const canonical = {};
  const parts = [];
  for (const { name } of FINGERPRINT_INPUTS) {
    const value = values == null ? undefined : values[name];
    if (value === undefined) {
      if (OPTIONAL_INPUTS.has(name)) continue;
      throw new Error("fingerprint input missing: " + name);
    }
    canonical[name] =
      typeof value === "object" && value !== null ? structuredClone(value) : value;
    parts.push(JSON.stringify(value));
  }
  const hash = createHash("sha256").update(parts.join("\n"), "utf8").digest("hex");
  return { values: canonical, hash };
}
