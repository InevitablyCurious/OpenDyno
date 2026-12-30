// ─────────────────────────────────────────────────────────────────────────────
// EVENT PROXY MAP + SNAPSHOT FILTER TESTS
//
//   cd control && node --test events-map.test.mjs
//
// Pins the opencode 1.18.20 shapes for helpers:
//   - session.status carries an OBJECT ({type:"busy"}) as well as a string;
//   - session.created carries the helper's birth/parent (info.* in 1.18.20,
//     direct on properties in 2.x);
//   - EventRing.snapshot accepts a `session` filter parallel to `kinds`,
//     while whole-ring counts/total/mapped/cursor stay unfiltered facts.
// ─────────────────────────────────────────────────────────────────────────────

import { test } from "node:test";
import assert from "node:assert/strict";

import { mapEvent, EventRing } from "./events.mjs";

// ── session.status ───────────────────────────────────────────────────────────

test("session.status: object form ({type:'busy'}) maps to name/text/detail 'busy'", () => {
  const row = mapEvent({
    type: "session.status",
    properties: { sessionID: "ses_h", status: { type: "busy" } },
  });
  assert.ok(row, "object status must not be dropped");
  assert.equal(row.name, "status");
  assert.equal(row.text, "busy");
  assert.equal(row.detail, "busy");
  assert.equal(row.kind, "lifecycle");
  assert.equal(row.session_id, "ses_h");
});

test("session.status: text form ('idle') still maps", () => {
  const row = mapEvent({
    type: "session.status",
    properties: { sessionID: "ses_h", status: "idle" },
  });
  assert.ok(row);
  assert.equal(row.name, "status");
  assert.equal(row.text, "idle");
  assert.equal(row.detail, "idle");
  assert.equal(row.session_id, "ses_h");
});

test("session.status: null/empty status returns null", () => {
  assert.equal(
    mapEvent({ type: "session.status", properties: { status: null } }),
    null,
  );
  assert.equal(
    mapEvent({ type: "session.status", properties: { sessionID: "ses_h" } }),
    null,
  );
  assert.equal(
    mapEvent({ type: "session.status", properties: { status: { type: "" } } }),
    null,
  );
});

// ── session.created ──────────────────────────────────────────────────────────

test("session.created: 1.18.20 info shape maps birth + parent", () => {
  const row = mapEvent({
    type: "session.created",
    properties: {
      info: { id: "ses_h", parentID: "ses_lead", title: "Write the rules", agent: "general" },
    },
  });
  assert.ok(row, "session.created must be mapped, not counted unmapped");
  assert.equal(row.session_id, "ses_h");
  assert.equal(row.parent_id, "ses_lead");
  assert.equal(row.kind, "lifecycle");
  assert.equal(row.name, "created");
  assert.equal(row.detail, "Write the rules");
  assert.equal(row.agent, "general");
});

test("session.created: 2.x direct shape maps birth + parent", () => {
  const row = mapEvent({
    type: "session.created",
    properties: { sessionID: "ses_h", parentID: "ses_lead" },
  });
  assert.ok(row);
  assert.equal(row.session_id, "ses_h");
  assert.equal(row.parent_id, "ses_lead");
  assert.equal(row.kind, "lifecycle");
  assert.equal(row.name, "created");
  assert.equal(row.agent, null);
});

// ── EventRing.snapshot session filter ────────────────────────────────────────

test("EventRing.snapshot: session filter returns only that session; unfiltered returns all", () => {
  const ring = new EventRing();
  ring.push({ type: "session.status", properties: { sessionID: "ses_h", status: { type: "busy" } } });
  ring.push({ type: "session.status", properties: { sessionID: "ses_lead", status: { type: "busy" } } });
  ring.push({ type: "session.created", properties: { info: { id: "ses_h", parentID: "ses_lead" } } });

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
