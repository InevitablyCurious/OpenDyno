// What sight.ts kept on disk is this run's alone.

import fs from "node:fs";
import os from "node:os";
import path from "node:path";

export default function forget(): void {
  for (const name of fs.readdirSync(os.tmpdir())) {
    if (name.startsWith(`bench-sight-${process.pid}-`)) fs.rmSync(path.join(os.tmpdir(), name), { force: true });
  }
}
