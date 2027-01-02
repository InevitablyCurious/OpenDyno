// SCREENS — the control-side screen/text contract (control/screens.mjs).
//
// The contract answers, for one cell and one agent (lead or helper), how to
// open that agent's screen: a CaptureSpec (command + where it runs) or a
// TextSpec (the agent's steps as rows). These pin harness identity (the ONLY
// persisted source is fingerprint.json → values.harness, with the cell.start
// helper_view kind proxy as fallback), each harness's capture / cleanup /
// refresh, both text sources, and the resolver. No docker, no rig, no network:
// `exec` is an injected async mock and the cell fixtures live in a tmpdir.

import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, utimesSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";

import {
  harnessNameFor,
  makeMirrorHome,
  opencodeCapture,
  reapStaleMirrorHomes,
  hermesLeadScreen,
  hermesHelperScreen,
  piLeadScreen,
  piHelperText,
  hermesHelperText,
  agentEventsText,
  newestSteps,
  STEPS_SENT,
  resolveScreen,
} from "../screens.mjs";
import { agentEventsPath } from "../agent-events.mjs";

const PI_SESSION_PATH = "/home/worker/.pi/agent/sessions/--work--/s.jsonl";
const PI_BUNDLE =
  "/usr/local/lib/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js";

/** A throw-away runs root, removed when the test ends. */
function tmpRuns(t, prefix = "screens-") {
  const root = mkdtempSync(join(tmpdir(), prefix));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  return root;
}

/**
 * One cell fixture: <runsRoot>/<runDir>/variantA/cell-<NNNN>/ with the
 * cell.start head of live.jsonl and (optionally) fingerprint.json.
 */
function cellFixture(
  runsRoot,
  runDir,
  {
    sequenceIndex = 0,
    fingerprint = null,
    helperView = "none",
    sessionId = "ses_lead",
    serveUrl = null,
  } = {},
) {
  const dir = join(runsRoot, runDir, "variantA", `cell-${String(sequenceIndex).padStart(4, "0")}`);
  mkdirSync(dir, { recursive: true });
  if (fingerprint !== null) {
    writeFileSync(join(dir, "fingerprint.json"), JSON.stringify(fingerprint));
  }
  const start = {
    kind: "cell.start",
    cell_seq: sequenceIndex,
    session_id: sessionId,
    helper_view: helperView,
    ...(serveUrl ? { serve_url: serveUrl } : {}),
  };
  writeFileSync(join(dir, "live.jsonl"), `${JSON.stringify(start)}\n`);
  return dir;
}

/** A recording async exec mock; `answer(cmd, argv)` supplies the result. */
function execMock(answer = () => ({ stdout: "", stderr: "", code: 0 })) {
  const calls = [];
  const exec = async (argv) => {
    calls.push(argv);
    const cmd = String(argv[argv.length - 1] ?? "");
    return answer(cmd, argv);
  };
  return { exec, calls };
}

// ── harness identity ─────────────────────────────────────────────────────────

test("harnessNameFor: reads values.harness from fingerprint.json, split at the last @", async (t) => {
  const runsRoot = tmpRuns(t);
  const cases = [
    ["hermes@1.1.2", "hermes"],
    ["opencode@2.7.0", "opencode"],
    ["pi@9.9.9", "pi"],
  ];
  for (const [harness, expected] of cases) {
    const runDir = `run-${expected}`;
    cellFixture(runsRoot, runDir, {
      fingerprint: { values: { harness } },
      helperView: "none",
    });
    assert.equal(await harnessNameFor(runsRoot, runDir, 0), expected, harness);
  }
});

test("harnessNameFor: no fingerprint → helper_view proxy; unmapped view → null", async (t) => {
  const runsRoot = tmpRuns(t);
  const cases = [
    ["screen", "opencode"],
    ["text", "hermes"],
    ["none", "pi"],
  ];
  for (const [view, expected] of cases) {
    const runDir = `run-view-${view}`;
    cellFixture(runsRoot, runDir, { helperView: view });
    assert.equal(await harnessNameFor(runsRoot, runDir, 0), expected, view);
  }
  // Neither a fingerprint harness nor a helper_view the proxy can name: null.
  cellFixture(runsRoot, "run-view-unmapped", { helperView: "other" });
  assert.equal(await harnessNameFor(runsRoot, "run-view-unmapped", 0), null);
  // A legacy record with no helper_view at all names nothing by itself: the
  // cell.start default is "screen", so it resolves to opencode.
  const legacy = join(runsRoot, "run-view-legacy", "variantA", "cell-0000");
  mkdirSync(legacy, { recursive: true });
  writeFileSync(
    join(legacy, "live.jsonl"),
    `${JSON.stringify({ kind: "cell.start", cell_seq: 0, session_id: "ses_lead" })}\n`,
  );
  assert.equal(await harnessNameFor(runsRoot, "run-view-legacy", 0), "opencode");
});

// ── captures ─────────────────────────────────────────────────────────────────

test("opencodeCapture: isolated mirror home, script argv, password env, cleanup, no reload", async () => {
  const cap = opencodeCapture({
    bin: "/usr/local/bin/opencode",
    serveUrl: "http://127.0.0.1:57734",
    sessionId: "ses_lead",
    password: "pw",
  });
  assert.equal(cap.target, "host");
  const plan = await cap.prepare();
  const home = plan.home;
  try {
    assert.deepEqual(plan.argv, [
      "-q",
      "/dev/null",
      "sh",
      "-c",
      "stty -echo -echoctl rows 40 cols 130 2>/dev/null; exec '/usr/local/bin/opencode' --server 'http://127.0.0.1:57734' --session 'ses_lead'",
    ]);
    assert.equal(plan.env.OPENCODE_PASSWORD, "pw");
    assert.ok(
      plan.env.HOME.startsWith(join(tmpdir(), "opendyno-mirror-")),
      `HOME is a mirror home: ${plan.env.HOME}`,
    );
    assert.equal(plan.env.OPENCODE_CONFIG_DIR, join(plan.env.HOME, "opencode"));
    assert.equal(home, plan.env.HOME);
    assert.equal(existsSync(home), true);
  } finally {
    await plan.cleanup();
  }
  assert.equal(existsSync(home), false, "cleanup removes the mirror home");
  assert.deepEqual(await cap.refresh(), { changed: false });
});

test("hermesLeadScreen: container argv with driver marker and resume, scoped cleanup, no reload", async () => {
  const { exec, calls } = execMock();
  const cap = hermesLeadScreen({ sessionId: "sid-lead", containerName: "c1", exec });
  assert.equal(cap.target, "container");
  const plan = await cap.prepare();
  assert.deepEqual(plan.argv.slice(0, 8), [
    "-q",
    "/dev/null",
    "docker",
    "exec",
    "-it",
    "c1",
    "sh",
    "-c",
  ]);
  const inner = plan.argv[8];
  assert.ok(inner.includes("hermes-driver.mjs"), inner);
  assert.ok(inner.includes("dist/entry.js"), inner);
  assert.ok(inner.includes("HERMES_TUI_RESUME='sid-lead'"), inner);
  assert.ok(
    inner.includes("HERMES_PYTHON_SRC_ROOT=/opt/bench/hermes/.hermes/hermes-agent"),
    inner,
  );
  assert.ok(inner.includes("stty -echo -echoctl cols 130 rows 40"), inner);
  assert.ok(!inner.includes("hermes --tui"), "the Hermes screen never invokes `hermes --tui`");
  assert.match(inner, /mkdir -p \/tmp\/od-screen-[0-9a-f]+/, "launch writes its own pid dir");
  assert.equal(plan.home, null);

  await plan.cleanup();
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].slice(0, 6), ["docker", "exec", "-i", "c1", "sh", "-c"]);
  assert.ok(
    !String(calls[0][6]).includes("pkill -f 'dist/entry.js hermes-driver.mjs'"),
    "no broad marker pkill",
  );
  assert.match(String(calls[0][6]), /\/tmp\/od-screen-[0-9a-f]+\/pid/, "cleanup targets the capture's own pidfile");
  assert.match(String(calls[0][6]), /rm -rf '\/tmp\/od-screen-[0-9a-f]+'/, "cleanup removes its own pid dir");
  assert.deepEqual(await cap.refresh(), { changed: false });
});

test("hermesHelperScreen: resolves the child session id, baseline then reload on a new step", async () => {
  let count = 4;
  const { exec, calls } = execMock((cmd) => {
    if (cmd.includes("message_count")) return { stdout: `${count}`, stderr: "", code: 0 };
    if (cmd.includes("_subagent_id")) return { stdout: "20270101_0000_abcd", stderr: "", code: 0 };
    return { stdout: "", stderr: "", code: 0 };
  });
  const cap = hermesHelperScreen({ agentId: "call_1_0#0", containerName: "c1", exec });
  const plan = await cap.prepare();
  const inner = plan.argv[8];
  assert.ok(inner.includes("HERMES_TUI_RESUME='20270101_0000_abcd'"), inner);
  assert.ok(inner.includes("hermes-driver.mjs"), inner);
  // prepare resolves the child sid AND reads the launch-time message_count.
  assert.equal(calls.length, 2, "prepare resolved the child sid + read message_count");

  // First successful count read establishes the baseline (or prepare already
  // did, at the same launch count) — no spurious reload.
  assert.deepEqual(await cap.refresh(), { changed: false });
  // A new step moves message_count and asks the caller to reload.
  count = 5;
  assert.deepEqual(await cap.refresh(), { changed: true });
  // The same count again: nothing changed.
  assert.deepEqual(await cap.refresh(), { changed: false });
});

test("hermesHelperScreen: launch-time baseline — a helper that finished before the first refresh reloads", async () => {
  let count = 1;
  const { exec } = execMock((cmd) => {
    if (cmd.includes("message_count")) return { stdout: `${count}`, stderr: "", code: 0 };
    if (cmd.includes("_subagent_id")) return { stdout: "20270101_0000_abcd", stderr: "", code: 0 };
    return { stdout: "", stderr: "", code: 0 };
  });
  const cap = hermesHelperScreen({ agentId: "call_1_0#0", containerName: "c1", exec });
  // prepare() records the launch-time message_count as the baseline.
  await cap.prepare();
  // The helper finished before the first refresh read: the count moved from 1
  // to 5 while the screen was still opening, so the first refresh MUST reload.
  count = 5;
  assert.deepEqual(await cap.refresh(), { changed: true });
  // The same count again: no needless reload loop.
  assert.deepEqual(await cap.refresh(), { changed: false });
});

test("piLeadScreen: private session copy, private models.json, reload on a changed signature", async () => {
  let sig = "1735689600 120";
  const modelLine = JSON.stringify({ type: "model_change", provider: "cloud", modelId: "big" });
  const { exec, calls } = execMock((cmd) => {
    if (cmd.includes("stat -c")) return { stdout: sig, stderr: "", code: 0 };
    if (cmd.includes("grep -m1")) return { stdout: `${modelLine}\n`, stderr: "", code: 0 };
    if (cmd.includes("ls -t")) return { stdout: `${PI_SESSION_PATH}\n`, stderr: "", code: 0 };
    return { stdout: "", stderr: "", code: 0 };
  });
  const cap = piLeadScreen({ containerName: "c1", exec });
  assert.equal(cap.target, "container");
  const plan = await cap.prepare();
  const inner = plan.argv[8];
  const m = inner.match(/PI_CODING_AGENT_DIR='(\/tmp\/od-screen-[0-9a-f]+)\/agent'/);
  assert.ok(m, `inner exports a private agent dir: ${inner}`);
  const privateDir = m[1];
  assert.ok(inner.includes(`node ${PI_BUNDLE} --session '${privateDir}/s.jsonl'`), inner);
  assert.ok(inner.includes("stty -echo -echoctl cols 130 rows 40"), inner);

  const cmds = calls.map((argv) => String(argv[argv.length - 1]));
  const copyCall = cmds.find((c) => c.includes(" cp "));
  assert.ok(copyCall, "prepare copies the session");
  assert.ok(copyCall.includes(`cp '${PI_SESSION_PATH}' '${privateDir}/s.jsonl'`), copyCall);
  assert.ok(/\/tmp\/od-screen-[0-9a-f]+/.test(copyCall), copyCall);

  const writeCall = cmds.find((c) => c.includes("printf ") && c.includes("models.json"));
  assert.ok(writeCall, "prepare writes a private models.json");
  assert.ok(writeCall.includes('"baseUrl":"http://127.0.0.1:1/v1"'), writeCall);
  assert.ok(writeCall.includes('"apiKey":"dead-placeholder"'), writeCall);
  assert.ok(writeCall.includes('"id":"big"'), writeCall);

  // First signature establishes the baseline — no spurious reload.
  assert.deepEqual(await cap.refresh(), { changed: false });
  // The run session grows: a changed signature asks for a reload.
  sig = "1735689600 200";
  assert.deepEqual(await cap.refresh(), { changed: true });

  await plan.cleanup();
  const rmCall = calls.map((argv) => String(argv[argv.length - 1])).find((c) => c.includes("rm -rf"));
  assert.ok(rmCall, "cleanup removes the private dir");
  assert.equal(rmCall, `rm -rf '${privateDir}'`);
});

test("piLeadScreen: no model_change line falls back to the latest assistant message", async () => {
  const assistantLine = JSON.stringify({
    type: "message",
    id: "a1",
    message: { role: "assistant", content: [{ type: "text", text: "hi" }], provider: "cloud", model: "big" },
  });
  const { exec, calls } = execMock((cmd) => {
    if (cmd.includes("ls -t")) return { stdout: `${PI_SESSION_PATH}\n`, stderr: "", code: 0 };
    if (cmd.includes('"type":"model_change"')) return { stdout: "", stderr: "", code: 1 };
    if (cmd.includes('"message":{"role":"assistant"')) return { stdout: `${assistantLine}\n`, stderr: "", code: 0 };
    return { stdout: "", stderr: "", code: 0 };
  });
  const cap = piLeadScreen({ containerName: "c1", exec });
  const plan = await cap.prepare();
  const inner = plan.argv[8];
  assert.ok(inner.includes("PI_OFFLINE=1"), inner);
  assert.ok(inner.includes(PI_BUNDLE), inner);

  const cmds = calls.map((argv) => String(argv[argv.length - 1]));
  const writeCall = cmds.find((c) => c.includes("printf ") && c.includes("models.json"));
  assert.ok(writeCall, "models.json still written via the assistant-message fallback");
  assert.ok(writeCall.includes('"baseUrl":"http://127.0.0.1:1/v1"'), writeCall);
  assert.ok(writeCall.includes('"apiKey":"dead-placeholder"'), writeCall);
  assert.ok(writeCall.includes('"id":"big"'), writeCall);

  await plan.cleanup();
});

// ── text sources ─────────────────────────────────────────────────────────────

test("piHelperText: reads a subagent toolResult's messages from the lead session JSONL", async (t) => {
  const runsRoot = tmpRuns(t, "screens-noruns-");
  const jsonl =
    JSON.stringify({
      role: "toolResult",
      toolCallId: "call_1_0",
      details: {
        results: [
          {
            agent: "gather",
            messages: [
              { role: "assistant", content: "hi" },
              { role: "user", content: "task" },
            ],
          },
        ],
      },
    }) + "\n";
  const { exec, calls } = execMock((cmd) =>
    cmd.includes("xargs cat")
      ? { stdout: jsonl, stderr: "", code: 0 }
      : { stdout: "", stderr: "", code: 0 },
  );
  const text = piHelperText({
    runsRoot,
    runDir: "run-1",
    sequenceIndex: 0,
    agentId: "call_1_0#0",
    containerName: "c1",
    exec,
  });
  assert.equal(text.source, "pi-session");
  const res = await text.read();
  assert.equal(res.available, true);
  assert.equal(res.running, false);
  assert.equal(res.lead, false);
  assert.deepEqual(
    res.rows.map((row) => ({ role: row.role, text: row.text })),
    [
      { role: "assistant", text: "hi" },
      { role: "user", text: "task" },
    ],
  );
  assert.equal(res.rows[0].agent, "gather");
  assert.equal(res.rows[1].agent, "gather");
  assert.equal(calls.length, 1, "one docker exec cat of the newest lead session");
});

test("piHelperText: ended cell reads the exported lead session file", async (t) => {
  const runsRoot = tmpRuns(t);
  const cellDir = cellFixture(runsRoot, "run-pi-export", {
    fingerprint: { values: { harness: "pi@9.9.9" } },
    helperView: "none",
  });
  const sessionsDir = join(cellDir, "pi-session", "sessions");
  mkdirSync(sessionsDir, { recursive: true });
  const end = JSON.stringify({
    role: "toolResult",
    toolCallId: "call_1_0",
    details: {
      results: [
        {
          agent: "gather",
          task: "task",
          status: "completed",
          model: "m",
          messages: [
            { role: "assistant", content: "hi" },
            { role: "user", content: "task" },
          ],
        },
      ],
    },
  });
  writeFileSync(join(sessionsDir, "x.jsonl"), `${end}\n`);

  const text = piHelperText({
    runsRoot,
    runDir: "run-pi-export",
    sequenceIndex: 0,
    agentId: "call_1_0#0",
    containerName: null,
    exec: null,
  });
  assert.equal(text.source, "pi-session");
  const res = await text.read();
  assert.equal(res.available, true);
  assert.equal(res.running, false);
  assert.equal(res.lead, false);
  assert.deepEqual(
    res.rows.map((row) => ({ role: row.role, text: row.text, agent: row.agent })),
    [
      { role: "assistant", text: "hi", agent: "gather" },
      { role: "user", text: "task", agent: "gather" },
    ],
  );
});

test("hermesHelperText: live child message rows through the injected exec", async (t) => {
  const runsRoot = tmpRuns(t, "screens-noruns-");
  const rows = [
    { role: "assistant", content: "hi", timestamp: 1735689600000 },
    { role: "user", content: "task", timestamp: 1735689601000 },
  ];
  const { exec } = execMock((cmd) => {
    if (cmd.includes("FROM messages WHERE session_id")) {
      return { stdout: JSON.stringify(rows), stderr: "", code: 0 };
    }
    if (cmd.includes("_subagent_id")) {
      return { stdout: "20270101_0000_abcd", stderr: "", code: 0 };
    }
    return { stdout: "", stderr: "", code: 0 };
  });
  const text = hermesHelperText({
    runsRoot,
    runDir: "run-1",
    sequenceIndex: 0,
    agentId: "call_1_0#0",
    containerName: "c1",
    exec,
  });
  assert.equal(text.source, "hermes-state-db");
  const res = await text.read();
  assert.equal(res.available, true);
  assert.equal(res.running, false);
  assert.equal(res.lead, false);
  assert.deepEqual(res.rows, [
    { role: "assistant", text: "hi", timestamp: 1735689600000 },
    { role: "user", text: "task", timestamp: 1735689601000 },
  ]);
});

test("hermesHelperText: ended cell reads the exported host state.db", async (t) => {
  const runsRoot = tmpRuns(t);
  const cellDir = cellFixture(runsRoot, "run-hermes-export", {
    fingerprint: { values: { harness: "hermes@1.1.2" } },
    helperView: "text",
  });
  const homeDir = join(cellDir, "hermes-home");
  mkdirSync(homeDir, { recursive: true });
  const db = new DatabaseSync(join(homeDir, "state.db"));
  try {
    db.exec(
      "CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, model_config TEXT, started_at REAL)",
    );
    db.exec(
      "CREATE TABLE messages (session_id TEXT, role TEXT, content TEXT, timestamp INTEGER)",
    );
    db.prepare(
      "INSERT INTO sessions (id, source, model_config, started_at) VALUES (?, ?, ?, ?)",
    ).run(
      "child_sid_1",
      "subagent",
      JSON.stringify({ _subagent_id: "call_1_0#0" }),
      1735689600,
    );
    const insertMsg = db.prepare(
      "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?, ?, ?, ?)",
    );
    insertMsg.run("child_sid_1", "assistant", "hi", 1735689600000);
    insertMsg.run("child_sid_1", "user", "task", 1735689601000);
  } finally {
    db.close();
  }

  const text = hermesHelperText({
    runsRoot,
    runDir: "run-hermes-export",
    sequenceIndex: 0,
    agentId: "call_1_0#0",
    containerName: null,
    exec: null,
  });
  assert.equal(text.source, "hermes-state-db");
  const res = await text.read();
  assert.equal(res.available, true);
  assert.equal(res.running, false);
  assert.equal(res.lead, false);
  assert.deepEqual(res.rows, [
    { role: "assistant", text: "hi", timestamp: 1735689600000 },
    { role: "user", text: "task", timestamp: 1735689601000 },
  ]);
});

test("newestSteps: the pieces of one thought are one step, and only the newest steps go to the board", () => {
  const piece = (text, at) => ({ kind: "thinking", type: "session.reasoning.delta", at, text });
  const tool = (at) => ({ kind: "tool", type: "session.tool.called", at, text: null, detail: "ls" });
  const recorded = [piece("Let", 1), piece(" me", 2), tool(3), tool(4), piece("Done", 5)];
  const { rows, earlier } = newestSteps(recorded);
  assert.deepEqual(rows.map((r) => [r.at, r.text]), [[1, "Let me"], [3, null], [4, null], [5, "Done"]]);
  assert.equal(earlier, 0);
  assert.equal(recorded[0].text, "Let", "what was recorded stays as it is");

  const long = newestSteps(Array.from({ length: 40000 }, (_, i) => tool(i)));
  assert.equal(long.rows.length, STEPS_SENT);
  assert.equal(long.rows.at(-1).at, 39999);
  assert.equal(long.earlier, 40000 - STEPS_SENT);
});

test("agentEventsText: read() filters recorded rows by session id (lead and helper)", async (t) => {
  const runsRoot = tmpRuns(t);
  cellFixture(runsRoot, "run-filter", { sessionId: "ses_lead" });
  const rows = [
    { seq: 1, session_id: "ses_lead", kind: "tool", name: "a" },
    { seq: 2, session_id: "ses_h", kind: "tool", name: "b" },
    { seq: 3, session_id: "ses_other", kind: "tool", name: "c" },
    { seq: 4, session_id: "ses_lead", kind: "tool", name: "d" },
  ];
  writeFileSync(
    agentEventsPath(runsRoot, "run-filter"),
    rows.map((r) => JSON.stringify(r)).join("\n") + "\n",
  );

  const lead = await agentEventsText({
    runsRoot,
    runDir: "run-filter",
    sequenceIndex: 0,
    agentId: null,
  }).read();
  assert.equal(lead.available, true);
  assert.ok(lead.rows.length > 0);
  assert.deepEqual(
    lead.rows.map((r) => r.session_id),
    ["ses_lead", "ses_lead"],
  );

  const helper = await agentEventsText({
    runsRoot,
    runDir: "run-filter",
    sequenceIndex: 0,
    agentId: "ses_h",
  }).read();
  assert.equal(helper.available, true);
  assert.ok(helper.rows.length > 0);
  assert.deepEqual(
    helper.rows.map((r) => r.session_id),
    ["ses_h"],
  );
});

// ── the resolver ─────────────────────────────────────────────────────────────

test("resolveScreen: per harness and agent — screen vs text fallback", async (t) => {
  const runsRoot = tmpRuns(t);
  cellFixture(runsRoot, "run-opencode", {
    fingerprint: { values: { harness: "opencode@2.7.0" } },
    helperView: "screen",
    serveUrl: "http://127.0.0.1:57734",
  });
  cellFixture(runsRoot, "run-hermes", {
    fingerprint: { values: { harness: "hermes@1.1.2" } },
    helperView: "text",
  });
  cellFixture(runsRoot, "run-pi", {
    fingerprint: { values: { harness: "pi@9.9.9" } },
    helperView: "none",
  });
  cellFixture(runsRoot, "run-unknown", { helperView: "other" });

  const { exec } = execMock();
  const base = { runsRoot, bin: "/usr/local/bin/opencode" };
  const remote = { containerName: "c1", exec };

  // opencode: the host mirror, lead or helper.
  const ocLead = await resolveScreen({
    ...base,
    runDir: "run-opencode",
    sequenceIndex: 0,
    agentId: null,
    serveUrl: "http://127.0.0.1:57734",
    password: "pw",
  });
  assert.equal(ocLead.mode, "screen");
  assert.equal(ocLead.harness, "opencode");
  assert.equal(ocLead.target, "host");
  assert.equal(ocLead.sessionId, "ses_lead");

  const ocHelper = await resolveScreen({
    ...base,
    runDir: "run-opencode",
    sequenceIndex: 0,
    agentId: "helper-1",
    serveUrl: "http://127.0.0.1:57734",
    password: "pw",
  });
  assert.equal(ocHelper.mode, "screen");
  assert.equal(ocHelper.harness, "opencode");
  assert.equal(ocHelper.target, "host");
  assert.equal(ocHelper.sessionId, "helper-1");

  // hermes lead: screen in the container when there is one, text otherwise.
  const heLead = await resolveScreen({
    ...base,
    ...remote,
    runDir: "run-hermes",
    sequenceIndex: 0,
    agentId: null,
  });
  assert.equal(heLead.mode, "screen");
  assert.equal(heLead.harness, "hermes");
  assert.equal(heLead.target, "container");
  assert.equal(heLead.sessionId, "ses_lead");

  const heLeadText = await resolveScreen({
    ...base,
    runDir: "run-hermes",
    sequenceIndex: 0,
    agentId: null,
  });
  assert.equal(heLeadText.mode, "text");
  assert.equal(heLeadText.harness, "hermes");
  assert.equal(heLeadText.text.source, "agent-events");

  // hermes helper: screen in the container.
  const heHelper = await resolveScreen({
    ...base,
    ...remote,
    runDir: "run-hermes",
    sequenceIndex: 0,
    agentId: "call_1_0#0",
  });
  assert.equal(heHelper.mode, "screen");
  assert.equal(heHelper.harness, "hermes");
  assert.equal(heHelper.target, "container");
  assert.equal(heHelper.sessionId, "call_1_0#0");

  // pi lead: screen in the container.
  const piLead = await resolveScreen({
    ...base,
    ...remote,
    runDir: "run-pi",
    sequenceIndex: 0,
    agentId: null,
  });
  assert.equal(piLead.mode, "screen");
  assert.equal(piLead.harness, "pi");
  assert.equal(piLead.target, "container");
  assert.equal(piLead.sessionId, "ses_lead");

  // pi helper: always text, even with a container.
  const piHelper = await resolveScreen({
    ...base,
    ...remote,
    runDir: "run-pi",
    sequenceIndex: 0,
    agentId: "call_1_0#0",
  });
  assert.equal(piHelper.mode, "text");
  assert.equal(piHelper.harness, "pi");
  assert.equal(piHelper.text.source, "pi-session");

  // Unknown harness: the steps as recorded today.
  const unknown = await resolveScreen({
    ...base,
    ...remote,
    runDir: "run-unknown",
    sequenceIndex: 0,
    agentId: null,
  });
  assert.equal(unknown.mode, "text");
  assert.equal(unknown.harness, null);
  assert.equal(unknown.text.source, "agent-events");
});

test("resolveScreen: an ended opencode cell resolves to text (recorded steps) or none (no record)", async (t) => {
  const runsRoot = tmpRuns(t);
  cellFixture(runsRoot, "run-opencode-ended", {
    fingerprint: { values: { harness: "opencode@2.7.0" } },
    helperView: "screen",
    sessionId: "ses_lead",
  });
  const recordRows = [
    { seq: 1, session_id: "ses_lead", kind: "tool", name: "step-1" },
    { seq: 2, session_id: "ses_lead", kind: "tool", name: "step-2" },
    { seq: 3, session_id: "ses_h", kind: "tool", name: "helper-step" },
  ];
  writeFileSync(
    agentEventsPath(runsRoot, "run-opencode-ended"),
    recordRows.map((r) => JSON.stringify(r)).join("\n") + "\n",
  );

  const base = {
    runsRoot,
    sequenceIndex: 0,
    bin: "/usr/local/bin/opencode",
    serveUrl: null,
    password: null,
    containerName: null,
    exec: execMock().exec,
    running: false,
  };

  // Case A: an ended opencode cell with a recorded transcript resolves to text.
  const endedLead = await resolveScreen({ ...base, runDir: "run-opencode-ended", agentId: null });
  assert.equal(endedLead.mode, "text");
  assert.equal(endedLead.harness, "opencode");
  assert.equal(endedLead.sessionId, "ses_lead");
  assert.equal(endedLead.text.source, "agent-events");
  const leadRead = await endedLead.text.read();
  assert.equal(leadRead.available, true);
  assert.deepEqual(
    leadRead.rows.map((r) => r.seq),
    [1, 2],
  );

  // Case B: an ended opencode cell with NO agent-events.jsonl resolves to none.
  cellFixture(runsRoot, "run-opencode-norecord", {
    fingerprint: { values: { harness: "opencode@2.7.0" } },
    helperView: "screen",
    sessionId: "ses_lead",
  });
  const endedNone = await resolveScreen({ ...base, runDir: "run-opencode-norecord", agentId: null });
  assert.equal(endedNone.mode, "none");
  assert.equal(endedNone.harness, "opencode");
  assert.equal(endedNone.text, null);
  assert.equal(endedNone.sessionId, "ses_lead");

  // Case C: an ended opencode helper resolves to text filtered by its own id.
  const endedHelper = await resolveScreen({
    ...base,
    runDir: "run-opencode-ended",
    agentId: "ses_h",
  });
  assert.equal(endedHelper.mode, "text");
  assert.equal(endedHelper.harness, "opencode");
  assert.equal(endedHelper.sessionId, "ses_h");
  assert.equal(endedHelper.text.source, "agent-events");
  const helperRead = await endedHelper.text.read();
  assert.equal(helperRead.available, true);
  assert.deepEqual(
    helperRead.rows.map((r) => r.session_id),
    ["ses_h"],
  );
});

// ── throwaway mirror home ownership + startup reaper ─────────────────────────

test("makeMirrorHome writes an owner marker with the control pid", () => {
  const dir = mkdtempSync(join(tmpdir(), "screens-mirror-owner-"));
  const home = makeMirrorHome(dir);
  try {
    assert.equal(readFileSync(join(home, ".owner"), "utf8").trim(), String(process.pid));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("reapStaleMirrorHomes removes a dead-owner home but keeps a live-owner home", () => {
  const dir = mkdtempSync(join(tmpdir(), "screens-reap-owner-"));
  const dead = spawnSync(process.execPath, ["-e", ""]); // child exited → dead pid
  const deadHome = makeMirrorHome(dir);
  writeFileSync(join(deadHome, ".owner"), `${dead.pid}\n`);
  const liveHome = makeMirrorHome(dir); // .owner = process.pid (alive)
  try {
    const res = reapStaleMirrorHomes(dir, Date.now());
    assert.equal(existsSync(deadHome), false, "dead-owner home removed");
    assert.equal(existsSync(liveHome), true, "live-owner home kept");
    assert.ok(res.removed >= 1, "removed count reflects the dead-owner home");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("reapStaleMirrorHomes removes an old unmarked home but keeps a fresh one", () => {
  const dir = mkdtempSync(join(tmpdir(), "screens-reap-unmarked-"));
  const oldHome = join(dir, "opendyno-mirror-old");
  mkdirSync(oldHome);
  const oldTime = new Date(Date.now() - 2 * 60 * 60 * 1000); // 2 h ago
  utimesSync(oldHome, oldTime, oldTime);
  const freshHome = join(dir, "opendyno-mirror-fresh");
  mkdirSync(freshHome);
  try {
    reapStaleMirrorHomes(dir, Date.now());
    assert.equal(existsSync(oldHome), false, "old unmarked home removed");
    assert.equal(existsSync(freshHome), true, "fresh unmarked home kept");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("opencode capture pins TERM/COLUMNS/LINES/NO_COLOR/CI env", async () => {
  const spec = opencodeCapture({ bin: "/usr/bin/true", serveUrl: "http://127.0.0.1:9", sessionId: "ses_e", password: "pw" });
  const plan = await spec.prepare();
  assert.equal(plan.env.TERM, "xterm-256color");
  assert.equal(plan.env.COLUMNS, "130");
  assert.equal(plan.env.LINES, "40");
  assert.equal(plan.env.NO_COLOR, "");
  assert.equal(plan.env.CI, "");
  await plan.cleanup();
});
