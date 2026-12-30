// cellServePassword — the cell's agent-serve password (2.7.0 HTTP Basic) comes
// from the SIDE file <cell dir>/serve-password and NEVER from a record. The
// password must not be published on cell.start/live.jsonl, so a `serve_password`
// field on the record is ignored even when the side file is absent: the reader
// has no record path at all, only the side file (or null).

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { cellServePassword } from "../runstate.mjs";

const RECORD_PASSWORD = "record-must-never-supply-the-password";

function cellFixture(t, { sidePassword = undefined } = {}) {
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
