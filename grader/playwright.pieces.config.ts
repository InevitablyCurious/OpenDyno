import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./pieces",
  // The page is looked at once and every check reads from that (pieces/sight.ts), so one worker is enough.
  workers: 1,
  timeout: 180_000,
  // Each grade its own: a run empties this folder when it starts, and grades may run side by side.
  outputDir: `./test-results/pieces-${process.env.BENCH_PORT ?? 8002}`,
  globalTeardown: "./pieces/forget.ts",
  projects: [{ name: "chromium", use: { browserName: "chromium" } }],
});
