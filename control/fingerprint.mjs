// FINGERPRINT — what a run ran on, as one short code. The harness writes the record when
// the run starts (harness/fingerprint.py); this turns it into the code. Two runs with the
// same code ran on the same things. docs/comparing.md has the list in words.

import { createHash } from "node:crypto";

/** What goes into the code, in this order. The record's `noted` part never does. */
export const FINGERPRINT_INPUTS = [
  { name: "challenge", reason: "the job" },
  { name: "chunk_plan_hash", reason: "everything the agent is told: steps, rules, answers to a failed check" },
  { name: "scaffold_hash", reason: "the starter files" },
  { name: "golden_hash", reason: "the example solution" },
  { name: "grader_hash", reason: "every file of the grader" },
  { name: "grader_image", reason: "how the grader's container is built" },
  { name: "grader_programs", reason: "every program in it, with its version" },
  { name: "harness", reason: "the harness and its version, like opencode@2.7.0" },
  { name: "worker_source_digest", reason: "how the agent's container is built, the time limit for one command included" },
  { name: "worker_programs", reason: "every program in it, with its version; with tools, theirs too" },
  { name: "harness_hash", reason: "OpenDyno's own code that drives a run" },
  { name: "model_card", reason: "the model: its name, address, context size, longest answer and prices" },
  { name: "reasoning_effort", reason: "how much the model is asked to think" },
  { name: "compaction", reason: "when the context is cleaned up" },
  { name: "helpers", reason: "how many helpers at once, and how deep they go" },
  { name: "limits", reason: "steps in one try, and how long the agent may stay silent" },
  { name: "container", reason: "the processors, memory and processes the agent gets" },
  { name: "setup", reason: "the person's tools: every file, and which agent runs on which model" },
];

/** The same value with its keys in order, so the order in the file doesn't matter. */
const inOrder = (value) => {
  if (Array.isArray(value)) return value.map(inOrder);
  if (value === null || typeof value !== "object") return value;
  return Object.fromEntries(Object.keys(value).sort().map((key) => [key, inOrder(value[key])]));
};

/**
 * The code of a record's `values`. A missing one is an error: "not there" is written down
 * as such by the harness, and a gap would make two different runs look the same.
 */
export function computeFingerprint(values) {
  const parts = FINGERPRINT_INPUTS.map(({ name }) => {
    if (values?.[name] === undefined) throw new Error(`fingerprint input missing: ${name}`);
    return JSON.stringify(inOrder(values[name]));
  });
  return createHash("sha256").update(parts.join("\n"), "utf8").digest("hex");
}
