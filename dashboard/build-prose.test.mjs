// The Live Build problem lists are the harness's own lines, split by shape.
import test from "node:test";
import assert from "node:assert/strict";
import { parseFeedback, groupKind, KIND_LABEL } from "./panels/build-prose.js";

const MSG = [
  "That fixed it — I'm not running into this any more:",
  "",
  "1) I have to scroll to see the whole game.",
  "",
  "Before the list: every time I check, I run your latest code from scratch.",
  "",
  "These were working last time, and they're broken now:",
  "",
  "1) The pieces are too small — I expect each one about 80% as wide.",
  "2) Pieces in a stack are drawn on the same spot.",
  "",
  "I've checked your work thoroughly, and I want to list the issues that I've encountered while playing the game:",
  "",
  "1) The bar splits the board in the wrong place.",
  "",
  "Also, my software team is trying to integrate your app into their own software and they hit some problems on their side:",
  "",
  "1) They sent the turn-over flag and it still ignores it.",
  "",
  "They work from the written spec for this app.",
  "",
  "While you fix these, keep what the team's software depends on exactly as it is:",
  "- the data-testid tags: scoreWhite",
].join("\n");

test("lists are verbatim, boilerplate is held, nothing is dropped", () => {
  const { groups, held } = parseFeedback(MSG);
  assert.deepEqual(groups.map((g) => g.kind), ["fixed", "regressed", "new", "team"]);
  assert.deepEqual(groups.map((g) => g.items.length), [1, 2, 1, 1]);
  assert.equal(groups[1].items[0], "1) The pieces are too small — I expect each one about 80% as wide.");
  assert.equal(groups[1].lead, "These were working last time, and they're broken now:");
  assert.equal(held.length, 3);
  assert.ok(held[0].startsWith("Before the list"));
  assert.ok(held[2].startsWith("While you fix these"));
});

test("an unrecognised lead-in is still shown, with its own words", () => {
  const { groups } = parseFeedback("Something new I say:\n\n1) a thing");
  assert.equal(groups[0].kind, "other");
  assert.equal(groups[0].lead, "Something new I say:");
  assert.equal(groupKind("My software team had these working last time, and they're broken now on their side:"), "team-regressed");
});

test("the 'N other things' tail attaches to its list", () => {
  const { groups, held } = parseFeedback("That fixed it — x:\n\n1) a\n\n(3 other things I mentioned look fine now too.)");
  assert.equal(groups[0].note, "(3 other things I mentioned look fine now too.)");
  assert.equal(held.length, 0);
});

import { promptForTab } from "./panels/build-prose.js";
const M = (attempt, text) => ({ kind: "feedback", attempt, at: 1790955701112, text });

test("an attempt tab shows the prompt its grading produced (delivered into N+1)", () => {
  const msgs = [M(2, "two"), M(3, "three")];
  assert.equal(promptForTab(msgs, "1", { completed: 3, max: 5 }).text, "two");
  assert.equal(promptForTab(msgs, "2", { completed: 3, max: 5 }).text, "three");
  assert.match(promptForTab(msgs, "2", { completed: 3, max: 5 }).meta, /prompt sent into attempt 3/);
});

test("live shows the newest prompt", () => {
  assert.equal(promptForTab([M(2, "two"), M(3, "three")], "live", { completed: 3, max: 5 }).text, "three");
});

test("empty states are stated, never another tab's prompt", () => {
  const none = promptForTab([], "live", { completed: 0, max: 5 });
  assert.equal(none.text, undefined);
  assert.match(none.empty, /not been graded/);
  assert.match(promptForTab([M(2, "x")], "5", { completed: 5, max: 5 }).empty, /last attempt/);
  assert.match(promptForTab([M(2, "x")], "3", { completed: 2, max: 5 }).empty, /not been graded yet/);
  assert.match(promptForTab([M(2, "x")], "3", { completed: 4, max: 5 }).empty, /nothing was reported/);
  assert.match(promptForTab([], "live", { completed: 2, max: 5 }).empty, /nothing to report/);
});

test("a message without an attempt number takes its place in order", () => {
  assert.equal(promptForTab([{ kind: "feedback", text: "a" }, { kind: "feedback", text: "b" }], "2", { completed: 3, max: 5 }).text, "b");
});

// `max` is the OBSERVED latest round, not a configured cap: there is no round
// count the board stops at. So a cell that ran seven rounds treats round 7 — and
// only round 7 — as the terminal one, and round 5's grading still produced a prompt.
test("seven rounds are read as seven rounds — round 5 is not the last one", () => {
  const msgs = [M(6, "x")];
  assert.equal(
    promptForTab(msgs, "5", { completed: 7, max: 7 }).text,
    "x",
    "round 5's grading produced the prompt into round 6",
  );
  assert.match(promptForTab(msgs, "7", { completed: 7, max: 7 }).empty, /last attempt/);
  assert.match(promptForTab(msgs, "6", { completed: 7, max: 7 }).empty, /nothing was reported/);
});

// 2026-12-07 (the operator's audit): the team's fixed lead-in read as a problem
// ("INTEGRATION"), and fixed engine faults stayed under "what's still wrong"
// after the engine and AI phases had passed.
test("the team's 'checks pass now' and the player's 'that fixed it' are both FIXED", () => {
  assert.equal(groupKind("The team's checks pass now — this doesn't happen any more:"), "fixed");
  assert.equal(groupKind("The team's checks pass now — these don't happen any more:"), "fixed");
  assert.equal(groupKind("That fixed it — this doesn't happen any more:"), "fixed");
  assert.equal(groupKind("Hang on a minute — you broke something that was working before. It was right until you started the pieces:"), "regressed");
  assert.equal(groupKind("My software team checked the engine's code and found these problems:"), "team");
  assert.equal(KIND_LABEL.team, "TEAM");
  assert.equal(KIND_LABEL["team-regressed"], "TEAM · REGRESSED");
});

test("after a pass, live says nothing is wrong and points at the old prompt's tab", () => {
  const msgs = [M(3, "three"), M(5, "five")];
  const passed = promptForTab(msgs, "live", { completed: 6, max: 6, latest: 6, latestPassed: true });
  assert.equal(passed.text, undefined);
  assert.match(passed.empty, /Nothing is wrong right now — attempt 6 passed/);
  assert.match(passed.empty, /attempt 4 tab/);
  // The old prompt is still there under its own tab.
  assert.equal(promptForTab(msgs, "4", { completed: 6, max: 6, latest: 6, latestPassed: true }).text, "five");
  // A failed newest round, or a prompt newer than the pass, still shows the prompt.
  assert.equal(promptForTab(msgs, "live", { completed: 6, max: 6, latest: 6, latestPassed: false }).text, "five");
  assert.equal(promptForTab([M(7, "seven")], "live", { completed: 6, max: 6, latest: 6, latestPassed: true }).text, "seven");
});
