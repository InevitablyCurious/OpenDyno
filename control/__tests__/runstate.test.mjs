// cellServePassword — the cell's agent-serve password (2.7.0 HTTP Basic) comes
// from the SIDE file <cell dir>/serve-password and NEVER from a record. The
// password must not be published on cell.start/live.jsonl, so a `serve_password`
// field on the record is ignored even when the side file is absent: the reader
// has no record path at all, only the side file (or null).

import { spawn } from "node:child_process";
import { once } from "node:events";
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { cellHasScreen, cellHelperView, cellServePassword, findHarnessProcs, ofAnotherFolder } from "../runstate.mjs";

const RECORD_PASSWORD = "record-must-never-supply-the-password";

function cellFixture(t, { sidePassword = undefined, helperView = undefined } = {}) {
  const runsRoot = mkdtempSync(join(tmpdir(), "runstate-cell-pw-"));
  t.after(() => rmSync(runsRoot, { recursive: true, force: true }));
  const runDir = "run-A";
  const dir = join(runsRoot, runDir, "variantA", "cell-0000");
  mkdirSync(dir, { recursive: true });
  // The cell.start record at the head of the cell's own live.jsonl carries a
  // decoy serve_password field; the real password, if any, is the side file.
  writeFileSync(
    join(dir, "live.jsonl"),
    JSON.stringify({
      kind: "cell.start",
      cell_seq: 0,
      session_id: "ses_lead",
      serve_url: "http://127.0.0.1:1",
      serve_password: RECORD_PASSWORD,
      ...(helperView !== undefined ? { helper_view: helperView } : {}),
    }) + "\n",
  );
  if (sidePassword !== undefined) {
    writeFileSync(join(dir, "serve-password"), sidePassword);
  }
  return { runsRoot, runDir, sequenceIndex: 0 };
}

test("cellServePassword takes the password from the side file, never from the cell.start record", async (t) => {
  const { runsRoot, runDir, sequenceIndex } = cellFixture(t, { sidePassword: "side-file-password\n" });
  const password = await cellServePassword(runsRoot, runDir, sequenceIndex);
  assert.equal(password, "side-file-password", "the side file (trimmed) is the only source");
  assert.notEqual(password, RECORD_PASSWORD, "the cell.start serve_password field is ignored");
});

test("cellServePassword is null when the side file is absent, even if cell.start carries a serve_password", async (t) => {
  const { runsRoot, runDir, sequenceIndex } = cellFixture(t);
  assert.equal(
    await cellServePassword(runsRoot, runDir, sequenceIndex),
    null,
    "no side file means no password — never a fallback to cell.start",
  );
});

test("cellHelperView reads helper_view from cell.start; absent defaults to screen", async (t) => {
  const opencode = cellFixture(t);
  assert.equal(
    await cellHelperView(opencode.runsRoot, opencode.runDir, opencode.sequenceIndex),
    "screen",
    "an opencode/legacy record without helper_view reads as a screen",
  );
  assert.equal(await cellHasScreen(opencode.runsRoot, opencode.runDir, opencode.sequenceIndex), true);

  const noScreen = cellFixture(t, { helperView: "none" });
  assert.equal(await cellHelperView(noScreen.runsRoot, noScreen.runDir, noScreen.sequenceIndex), "none");
  assert.equal(await cellHasScreen(noScreen.runsRoot, noScreen.runDir, noScreen.sequenceIndex), false);

  const textOnly = cellFixture(t, { helperView: "text" });
  assert.equal(await cellHelperView(textOnly.runsRoot, textOnly.runDir, textOnly.sequenceIndex), "text");
  assert.equal(
    await cellHasScreen(textOnly.runsRoot, textOnly.runDir, textOnly.sequenceIndex),
    false,
    "a text-only helper (Hermes) is not a screen to mirror",
  );
});

test("a run of another OpenDyno folder is not this board's, and no stop here can reach it", () => {
  const cmd = (folder) => `python ${folder}/scripts/run_cumulative.py --manifest ${folder}/runs/1/p/m/run-1/manifest.json run`;
  const mine = "/home/me/My Projects/OpenDyno";
  assert.equal(ofAnotherFolder(cmd(mine), `${mine}/runs`), false);
  assert.equal(ofAnotherFolder(cmd("/home/me/other/OpenDyno"), `${mine}/runs`), true);
  // A copy kept INSIDE this folder is another folder too.
  assert.equal(ofAnotherFolder(cmd(`${mine}/dev/copy/OpenDyno`), `${mine}/runs`), true);
  // Nothing on the line says where it belongs: it counts as this folder's.
  assert.equal(ofAnotherFolder("python scripts/run_cumulative.py run", `${mine}/runs`), false);
  assert.equal(ofAnotherFolder("python scripts/run_cumulative.py --manifest runs/1/p/m/run-1/manifest.json run", `${mine}/runs`), false);
});

test("the scan of this machine leaves another folder's run out", async (t) => {
  const [here, there] = ["here", "there"].map((n) => mkdtempSync(join(tmpdir(), `scan-${n}-`)));
  const procs = [here, there].map((root) => {
    const script = join(root, "run_cumulative.py");
    writeFileSync(script, "process.stdout.write('up'); setInterval(() => {}, 1000);\n");
    return spawn(process.execPath, [script, "--manifest", join(root, "runs", "1", "p", "m", "run-1", "manifest.json")], { stdio: ["ignore", "pipe", "ignore"] });
  });
  t.after(() => {
    for (const p of procs) p.kill();
    for (const root of [here, there]) rmSync(root, { recursive: true, force: true });
  });
  await Promise.all(procs.map((p) => once(p.stdout, "data")));
  const found = await findHarnessProcs({ runsRoot: join(here, "runs") });
  const pids = [...found.bound, ...found.other].map((p) => p.pid);
  assert.ok(pids.includes(procs[0].pid), "this folder's run is found");
  assert.ok(!pids.includes(procs[1].pid), "another folder's run is not");
  assert.equal(found.other.find((p) => p.pid === procs[0].pid).run_dir, "1/p/m/run-1");
});
