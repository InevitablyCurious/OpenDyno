import { defineConfig } from "@playwright/test";
import { resolveWorkers } from "./lib/workers.mjs";

export default defineConfig({
  testDir: "./pieces",
  // Every check starts its own game on its own port (look.ts), so they can run together.
  workers: resolveWorkers(),
  fullyParallel: true,
  timeout: 120_000,
  use: {
    viewport: { width: 1280, height: 800 },
  },
  projects: [
    {
      name: "chromium",
      use: {
        browserName: "chromium",
      },
    },
  ],
});
