// ─────────────────────────────────────────────────────────────────────────────
// EVENT PROXY MAP + SNAPSHOT FILTER TESTS
//
//   cd control && node --test events-map.test.mjs
//
// Pins the opencode 2.7.0 shapes for helpers:
//   - `/api/event` envelope `{id, created, type, location, data}` (no
//     `properties`), `created` epoch ms and `data.sessionID` the session;
//   - `session.execution.*` status events (started busy, ended idle), with
//     missing data tolerated;
//   - `session.created` carries the helper's birth/parent/agent
//     (`{sessionID, title, parentID, agent}`);
//   - `session.tool.failed` is an error row and `session.reasoning.delta` a
//     thinking row;
//   - EventRing.snapshot accepts a `session` filter parallel to `kinds`,
//     while whole-ring counts/total/mapped/cursor stay unfiltered facts.
// ─────────────────────────────────────────────────────────────────────────────

import { test } from "node:test";
import assert from "node:assert/strict";

import { mapEvent, EventRing } from "./events.mjs";
import { EVENT_TEXT_MAX } from "./contract.mjs";

const envelope = (type, data, extra = {}) => ({
  id: "evt_1",
  created: 1798293885098,
  type,
  location: { directory: "/work" },
  data,
  ...extra,
});

// ── session.execution.* status ──────────────────────────────────────────────

test("session.execution.started maps to lifecycle 'busy'", () => {
  const row = mapEvent(envelope("session.execution.started", { sessionID: "ses_h" }));
  assert.ok(row, "started must not be dropped");
  assert.equal(row.kind, "lifecycle");
  assert.equal(row.type, "session.execution.started");
  assert.equal(row.text, "busy");
  assert.equal(row.detail, "busy");
  assert.equal(row.session_id, "ses_h");
  assert.equal(row.at, 1798293885098);
});

test("session.execution.succeeded/interrupted map to lifecycle 'idle'", () => {
  for (const type of ["session.execution.succeeded", "session.execution.interrupted"]) {
    const row = mapEvent(envelope(type, { sessionID: "ses_h" }));
    assert.ok(row);
    assert.equal(row.kind, "lifecycle");
    assert.equal(row.type, type);
    assert.equal(row.text, "idle");
    assert.equal(row.session_id, "ses_h");
  }
});

test("session.execution.* tolerates missing data (no throw, session null)", () => {
  const row = mapEvent({ type: "session.execution.started" });
  assert.ok(row);
  assert.equal(row.kind, "lifecycle");
  assert.equal(row.session_id, null);
  assert.equal(row.at, null);
});

// ── session.created ──────────────────────────────────────────────────────────

test("session.created: 2.7.0 {sessionID,title} maps birth", () => {
  const row = mapEvent(
    envelope("session.created", { sessionID: "ses_h", title: "Write the rules" }),
  );
  assert.ok(row, "session.created must be mapped, not counted unmapped");
  assert.equal(row.type, "session.created");
  assert.equal(row.session_id, "ses_h");
  assert.equal(row.kind, "lifecycle");
  assert.equal(row.name, "Write the rules");
  assert.equal(row.text, "ses_h");
  assert.equal(row.parent_id, null);
  assert.equal(row.agent, null);
});

test("session.created: parent/agent map when present", () => {
  const row = mapEvent(
    envelope("session.created", {
      sessionID: "ses_h",
      title: "Write the rules",
      parentID: "ses_lead",
      agent: "general",
    }),
  );
  assert.ok(row);
  assert.equal(row.session_id, "ses_h");
  assert.equal(row.parent_id, "ses_lead");
  assert.equal(row.kind, "lifecycle");
  assert.equal(row.agent, "general");
});

// ── session.tool.failed / session.reasoning.delta ──────────────────────────

test("session.tool.failed maps to error kind with name and error text", () => {
  const row = mapEvent(
    envelope("session.tool.failed", {
      sessionID: "ses_h",
      id: "toolu_1",
      name: "shell",
      error: { type: "ToolError", message: "exit code 1" },
    }),
  );
  assert.ok(row);
  assert.equal(row.kind, "error");
  assert.equal(row.type, "session.tool.failed");
  assert.equal(row.name, "shell");
  assert.equal(row.tool, "shell");
  assert.equal(row.text, "ToolError: exit code 1");
  assert.equal(row.detail, "ToolError: exit code 1");
  assert.equal(row.session_id, "ses_h");
});

test("session.reasoning.delta maps to thinking kind and truncates", () => {
  const row = mapEvent(
    envelope("session.reasoning.delta", { sessionID: "ses_h", delta: "weighing move 1" }),
  );
  assert.ok(row);
  assert.equal(row.kind, "thinking");
  assert.equal(row.type, "session.reasoning.delta");
  assert.equal(row.text, "weighing move 1");
  assert.equal(row.truncated, false);

  const long = "x".repeat(EVENT_TEXT_MAX + 10);
  const cut = mapEvent(envelope("session.reasoning.delta", { sessionID: "ses_h", delta: long }));
  assert.equal(cut.text.length, EVENT_TEXT_MAX);
  assert.equal(cut.truncated, true);
});

// ── step + tool rows ────────────────────────────────────────────────────────

test("session.step.ended summarises tokens and sets context", () => {
  const row = mapEvent(
    envelope("session.step.ended", {
      sessionID: "ses_h",
      finish: "tool-calls",
      // As 2.7.0 stated it for the second step of a real session; its own screen
      // showed "8,684 tokens" for it.
      tokens: { input: 1925, output: 72, reasoning: 31, cache: { read: 6656, write: 0 } },
    }),
  );
  assert.ok(row);
  assert.equal(row.kind, "lifecycle");
  assert.equal(row.name, "step");
  assert.equal(row.text, "in 1925 · out 72 · reason 31");
  assert.equal(row.detail, row.text);
  assert.deepEqual(row.context, { sent: 8581, used: 8684 });
});

test("a clean-up shows what was kept; asking for one with nothing new to sum up is no failure", () => {
  // As 2.7.0 sends them (trial 1798601854).
  const done = mapEvent(envelope("session.compaction.ended", { sessionID: "ses_h", reason: "manual", text: "\n\n<template>\n## Objective\nBuild it" }));
  assert.deepEqual([done.kind, done.name, done.text], ["lifecycle", "compaction", "context compacted · <template>\n## Objective\nBuild it"]);
  const nothing = { type: "compaction.unavailable", message: "Nothing to compact yet" };
  assert.equal(mapEvent(envelope("session.compaction.failed", { sessionID: "ses_h", reason: "manual", error: nothing })), null);
  const broken = { type: "unknown", message: "Compaction summary did not match the required template" };
  assert.equal(mapEvent(envelope("session.compaction.failed", { sessionID: "ses_h", reason: "manual", error: broken })).kind, "error");
});

test("a command that didn't end well says how; one that did adds no row", () => {
  // As 2.7.0 sends it (trial 1798601854).
  const row = mapEvent(envelope("shell.exited", { id: "sh_1", exit: 1, status: "exited" }));
  assert.deepEqual([row.kind, row.name, row.detail], ["lifecycle", "shell", "exit 1"]);
  assert.equal(mapEvent(envelope("shell.exited", { id: "sh_1", exit: 0, status: "exited" })), null);
  // The tool's own row already shows the command, and a job says nothing more.
  assert.equal(mapEvent(envelope("shell.created", { info: { id: "sh_1", command: "npm test" } })), null);
  assert.equal(mapEvent(envelope("experimental.job.updated", { info: { kind: "shell", status: "completed" } })), null);
});

test("session.tool.called and success map to tool kind with input summary", () => {
  const called = mapEvent(
    envelope("session.tool.called", {
      sessionID: "ses_h",
      id: "toolu_1",
      name: "read",
      input: { path: "/work/a.js" },
    }),
  );
  assert.ok(called);
  assert.equal(called.kind, "tool");
  assert.equal(called.name, "read");
  assert.equal(called.tool, "read");
  assert.equal(called.text, "/work/a.js");

  const done = mapEvent(
    envelope("session.tool.success", {
      sessionID: "ses_h",
      id: "toolu_1",
      name: "read",
      input: { path: "/work/a.js" },
    }),
  );
  assert.ok(done);
  assert.equal(done.kind, "tool");
  assert.equal(done.text, "status completed · /work/a.js");
});

test("ignored 2.7.0 noise events map to null", () => {
  assert.equal(mapEvent(envelope("session.text.delta", { sessionID: "ses_h", delta: "a" })), null);
  assert.equal(mapEvent(envelope("server.connected", {})), null);
});

// ── EventRing.snapshot session filter ────────────────────────────────────────

test("EventRing.snapshot: session filter returns only that session; unfiltered returns all", () => {
  const ring = new EventRing();
  ring.push(envelope("session.execution.started", { sessionID: "ses_h" }));
  ring.push(envelope("session.execution.started", { sessionID: "ses_lead" }));
  ring.push(envelope("session.created", { sessionID: "ses_h", parentID: "ses_lead" }));

  const all = ring.snapshot();
  assert.equal(all.events.length, 3);
  assert.equal(all.hidden_by_filter, 0);
  assert.equal(all.returned, 3);
  assert.equal(all.retained, 3);

  const onlyH = ring.snapshot({ session: "ses_h" });
  assert.equal(onlyH.events.length, 2);
  assert.ok(onlyH.events.every((e) => e.session_id === "ses_h"));
  // Filtering hides rows but never rewrites whole-ring facts.
  assert.equal(onlyH.total, all.total);
  assert.equal(onlyH.mapped, all.mapped);
  assert.equal(onlyH.cursor, all.cursor);
  assert.equal(onlyH.retained, all.retained);
  assert.deepEqual(onlyH.counts, all.counts);
  assert.equal(onlyH.hidden_by_filter, 1);

  const onlyLead = ring.snapshot({ session: "ses_lead" });
  assert.equal(onlyLead.events.length, 1);
  assert.equal(onlyLead.events[0].session_id, "ses_lead");
  assert.equal(onlyLead.hidden_by_filter, 2);

  const none = ring.snapshot({ session: "ses_absent" });
  assert.equal(none.events.length, 0);
  assert.equal(none.hidden_by_filter, 3);
});
