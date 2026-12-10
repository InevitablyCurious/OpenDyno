import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { describe, expect, it } from "vitest";

// The graded backend gates judge the AI against the GOLDEN engine, but the
// grading image's build context is `grader/` alone — `task/backgammon/golden`
// never reaches the container. So the golden engine is baked here as a fixture,
// and this test (host-only: meta/ is excluded from the graded run) pins the
// copy byte-identical to the real golden, so the two cannot drift apart.
describe("golden-game fixture stays byte-identical to the golden engine", () => {
  it("grader/fixtures/golden-game.ts equals task/backgammon/golden/src/game.ts", () => {
    const here = path.dirname(fileURLToPath(import.meta.url));
    const fixture = readFileSync(path.join(here, "..", "fixtures", "golden-game.ts"), "utf-8");
    const golden = readFileSync(path.join(here, "..", "..", "task", "backgammon", "golden", "src", "game.ts"), "utf-8");
    expect(fixture).toBe(golden);
  });
});
