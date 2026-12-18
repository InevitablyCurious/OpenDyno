#!/usr/bin/env node
// Render a built target directory and snapshot each viewport: the FULL-PAGE
// screenshot's sha256 and the sorted list of every [data-testid] present in the
// DOM. A plant-change guard compares two snapshots of the same page.
//
// Usage:
//   node tools/faults/plant_snapshot.mjs <targetDir>
//        [--viewports 1280x800,1000x900,1440x648] --out <jsonPath>
//
// <targetDir> is a full built copy (golden + board overlay + optional plant)
// containing src/server.ts. Plain node, no installs; Playwright comes from the
// grader's node_modules.

import { createRequire } from "node:module";
import { spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import net from "node:net";
import http from "node:http";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function usage(msg) {
  if (msg) process.stderr.write(`plant_snapshot: ${msg}\n`);
  process.stderr.write(
    "usage: node tools/faults/plant_snapshot.mjs <targetDir> [--viewports 1280x800,1000x900,1440x648] --out <jsonPath>\n",
  );
  process.exit(2);
}

function parseArgs(argv) {
  const out = { targetDir: null, viewports: "1280x800,1000x900,1440x648", out: null };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--viewports") {
      if (i + 1 >= argv.length) usage("--viewports needs a value");
      out.viewports = argv[++i];
    } else if (a === "--out") {
      if (i + 1 >= argv.length) usage("--out needs a value");
      out.out = argv[++i];
    } else if (a === "--help" || a === "-h") {
      usage();
    } else if (a.startsWith("--")) {
      usage(`unknown option ${a}`);
    } else if (out.targetDir === null) {
      out.targetDir = a;
    } else {
      usage(`unexpected argument ${a}`);
    }
  }
  if (!out.targetDir) usage("missing <targetDir>");
  if (!out.out) usage("missing --out");
  const viewports = [];
  for (const part of out.viewports.split(",")) {
    const m = /^(\d+)x(\d+)$/.exec(part.trim());
    if (!m) usage(`bad viewport ${JSON.stringify(part)} (want WIDTHxHEIGHT)`);
    viewports.push([Number(m[1]), Number(m[2])]);
  }
  if (!viewports.length) usage("--viewports needs at least one WIDTHxHEIGHT");
  return { targetDir: path.resolve(out.targetDir), out: path.resolve(out.out), viewports };
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

function healthStatus(port, timeoutMs = 800) {
  return new Promise((resolve) => {
    const req = http.get(
      { host: "127.0.0.1", port, path: "/health", timeout: timeoutMs, headers: { Connection: "close" } },
      (res) => {
        res.resume();
        res.on("end", () => resolve(res.statusCode ?? 0));
      },
    );
    req.on("timeout", () => {
      req.destroy();
      resolve(0);
    });
    req.on("error", () => resolve(0));
  });
}

async function waitForHealth(port, child, timeoutMs = 10000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    if (child.exitCode !== null) return false;
    const status = await healthStatus(port);
    if (status === 200) return true;
    await sleep(120);
  }
  return false;
}

async function settle(page) {
  let prev = null;
  let stable = false;
  for (let i = 0; i < 8; i++) {
    const shot = await page.screenshot({ fullPage: true });
    if (prev && shot.equals(prev)) {
      stable = true;
      break;
    }
    prev = shot;
    await page.waitForTimeout(120);
  }
  if (!stable) await page.waitForTimeout(700);
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (!fs.existsSync(path.join(args.targetDir, "src", "server.ts"))) {
    throw new Error(`target has no src/server.ts: ${args.targetDir}`);
  }

  const port = await freePort();
  const env = { ...process.env, PORT: String(port) };
  delete env.BENCH_PORT;
  let serverErr = "";
  let child = null;
  let browser = null;

  try {
    child = spawn(
      process.execPath,
      ["--experimental-strip-types", "src/server.ts"],
      { cwd: args.targetDir, env, detached: true, stdio: ["ignore", "ignore", "pipe"] },
    );
    child.stderr.on("data", (d) => {
      if (serverErr.length < 4000) serverErr += d.toString();
    });
    child.on("error", (e) => {
      serverErr += `\nspawn error: ${e.message}`;
    });

    const up = await waitForHealth(port, child);
    if (!up) {
      throw new Error(
        `server did not answer /health on 127.0.0.1:${port} within 10s` +
          (serverErr ? ` (stderr: ${serverErr.trim()})` : ""),
      );
    }

    const require = createRequire(path.join(ROOT, "grader", "package.json"));
    const { chromium } = require("@playwright/test");
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: args.viewports[0][0], height: args.viewports[0][1] } });

    const snapshots = [];
    for (const [vw, vh] of args.viewports) {
      await page.setViewportSize({ width: vw, height: vh });
      await page.goto(`http://127.0.0.1:${port}/`);
      await page.addStyleTag({ content: "* { animation: none !important; }" });
      await page.waitForTimeout(1600);
      await settle(page);
      const png = await page.screenshot({ fullPage: true });
      const testids = await page.evaluate(() =>
        [...new Set([...document.querySelectorAll("[data-testid]")].map((e) => e.getAttribute("data-testid")))]
          .filter((v) => v !== null)
          .sort(),
      );
      snapshots.push({
        viewport: `${vw}x${vh}`,
        png_sha256: crypto.createHash("sha256").update(png).digest("hex"),
        testids,
      });
    }

    fs.mkdirSync(path.dirname(args.out), { recursive: true });
    fs.writeFileSync(args.out, JSON.stringify({ viewports: snapshots }, null, 2) + "\n");
  } finally {
    try {
      if (browser) await browser.close();
    } catch {}
    if (child && child.exitCode === null) {
      const pid = child.pid;
      try {
        process.kill(-pid, "SIGTERM");
      } catch {}
      try {
        child.kill("SIGTERM");
      } catch {}
      await sleep(250);
      try {
        process.kill(-pid, "SIGKILL");
      } catch {}
      try {
        child.kill("SIGKILL");
      } catch {}
    }
  }
}

main().catch((err) => {
  process.stderr.write(`plant_snapshot: ${err?.stack || err}\n`);
  process.exitCode = 1;
});
