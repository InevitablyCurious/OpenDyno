// STOP is about the run on screen, and only that one: runs go side by side, and
// the button used to stop them all (panels/runstart.js, panels/chrome.js).
//
//     cd dashboard && node --test stop-one.test.mjs

import { test } from "node:test";
import assert from "node:assert/strict";

import { cellView } from "./board.js";
import { setSelectedCell } from "./panels/cells.js";
import { renderTopbar } from "./panels/chrome.js";
import { commitStop, previewStop, stopState } from "./panels/runstart.js";

const A = "t/model-a::0";
const B = "t/model-b::0";
const board = () => ({
  control: { reachable: true },
  runs: { list: [A, B].map((k) => ({ run_dir: k.slice(0, -3), sequence_index: 0, status: "live", model: k.slice(2, 9) })) },
  by_cell: { [A]: { run: { state: "running" } }, [B]: { run: { state: "running" } } },
});
const bar = (pick) => {
  setSelectedCell(pick);
  return renderTopbar(cellView(board()), { stale: false });
};

test("stopping names the run on screen, and its confirmation is never shown over another run", async () => {
  const sent = [];
  globalThis.fetch = async (url, init) => {
    sent.push([url, JSON.parse(init.body)]);
    const data = url.endsWith("/preview") ? { ok: true, token: "tok", restatement: "STOP the run of model-b. The other one goes on." } : { ok: true, still_running: false };
    return { ok: true, status: 200, json: async () => data };
  };
  await previewStop(B);
  assert.equal(stopState(B).armed, true);
  assert.equal(stopState(A).armed, false);
  assert.match(bar(B), /CONFIRM STOP[\s\S]*The other one goes on/);
  assert.match(bar(B), />model-b</, "and the bar names the run it is about");
  assert.doesNotMatch(bar(A), /CONFIRM STOP/);
  assert.match(bar(A), /data-stop-open/);
  await commitStop();
  assert.deepEqual(sent, [["/api/run/stop/preview", { cell: B }], ["/api/run/stop", { cell: B, confirm: "tok" }]]);
  setSelectedCell(null);
});
