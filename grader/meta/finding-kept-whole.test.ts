import { describe, expect, it } from "vitest";
import { truncateFinding } from "../lib/parse.mjs";

// A told line quotes the finding's first line. Tree 1798185872 was about to hear "…your
// engine's allSequences lists a turn that ends with no white chec…": the cut counted the
// markers and fell inside the sentence.
describe("a finding is shortened after its own sentence, never inside it", () => {
  it("keeps a first line longer than the limit whole, and drops the stack below it", () => {
    const line = `AssertionError: [needs: ${"G01 ".repeat(60)}] with ${"2 black checkers on 19, ".repeat(12)}your engine lists it`;
    const kept = truncateFinding(`${line}\n    at file:///x.ts:1:1`, 400);
    expect(line.length).toBeGreaterThan(400);
    expect(kept).toBe(`${line}…`);
  });

  it("cuts the stack at the limit when the first line is short", () => {
    const kept = truncateFinding(`short\n${"at x\n".repeat(200)}`, 400);
    expect(kept.length).toBe(401);
    expect(kept.startsWith("short\n")).toBe(true);
  });

  it("still ends: a first line without end is cut", () => {
    expect(truncateFinding("x".repeat(9000), 400).length).toBe(4001);
  });
});
