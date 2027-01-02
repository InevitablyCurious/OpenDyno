// CONTROL PLANE — DOCKER HELPERS: one generic docker exec runner, and the one
// way to name a run's live cell container. Both read the run's own launch log
// (lifecycle.mjs) — no harness is named here.

import { execFile } from "node:child_process";

import { dockerNamesForRun } from "./lifecycle.mjs";

/**
 * Run an argv directly (no shell), bounded at 30 s. Resolves with the exit code
 * on failure too: a missing container is an answer, never a throw.
 *
 * @param {string[]} fullArgv — the full argv, program first
 * @returns {Promise<{stdout: string, stderr: string, code: number}>}
 */
export function runDocker(fullArgv) {
  return new Promise((resolve) => {
    execFile(
      fullArgv[0],
      fullArgv.slice(1),
      { timeout: 30000 },
      (err, stdout, stderr) => {
        resolve({
          stdout: stdout ?? "",
          stderr: stderr ?? "",
          code: err ? (err.code ?? 1) : 0,
        });
      },
    );
  });
}

/**
 * The live cell container of one run: its name is `bench-cell-<label>-<run_identity>`
 * where the identity token comes from the run's own launch log; the identity
 * suffix is matched with the reaper's own exact anchor (`name=-<identity>$`),
 * so it can only ever match THIS run-instance's container. null when the log
 * names no container or nothing is up.
 *
 * @param {string|null} logPath
 * @returns {Promise<string|null>}
 */
export async function containerNameForRun(logPath) {
  const { identity } = await dockerNamesForRun(logPath);
  if (!identity) return null;
  const { stdout } = await runDocker(["docker", "ps", "-aq", "--filter", `name=-${identity}$`]);
  return String(stdout).trim().split(/\s+/)[0] || null;
}
