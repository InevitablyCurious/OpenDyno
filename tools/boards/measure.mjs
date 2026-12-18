#!/usr/bin/env node
// Measure a board page at six window sizes: save full-page screenshots and
// print hide-and-look drawn geometry (board/playfield/bar/off-tray), the flat
// colour share of board/bar/off-tray, the page and frame colours (P110), plus
// the piece-2 derived metrics. Plain node, no installs.
//
// Usage:
//   node tools/boards/measure.mjs <board-path-rel> [--css "<extra css>"]
//        [--shots-dir <dir>] [--tag <WO-TAG>]

import { createRequire } from "node:module";
import { spawn } from "node:child_process";
import fs from "node:fs";
import fsp from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import net from "node:net";
import http from "node:http";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const GOLDEN = path.join(ROOT, "task", "backgammon", "golden");
const BOARDS = path.join(ROOT, "tools", "boards");
const VIEWPORTS = [
  [1280, 800],
  [1440, 900],
  [1440, 648],
  [1152, 720],
  [1000, 900],
  [2304, 1440],
];
const SELECTORS = [
  ["board", '[data-testid="board"]'],
  ["playfield", '[data-testid="playfield"]'],
  ["bar", '[data-testid="bar"]'],
  ["off-tray", '[data-testid="off-tray"]'],
];
// Flat spec colours, keyed like the output boxes (`offTray` mirrors the
// `off-tray` selector). The frame and the parts that lie on a part are not the
// part's own fill: the spec leaves the frame to the page and gives each part
// its own colour, so a frame is skipped and on-board parts are hidden while a
// part is measured.
const COLOUR_PARTS = [
  ["board", '[data-testid="board"]', "#1E6B4A"],
  ["bar", '[data-testid="bar"]', "#4A2C17"],
  ["offTray", '[data-testid="off-tray"]', "#9C7A54"],
];
const ON_BOARD = ["bar", "off-tray", "point", "checker", "checkerCount", "die", "dice", "hint", "cube"];
// P110 spec colours: the page around the board and the board's frame.
const PAGE_HEX = "#0F1720";
const FRAME_HEX = "#6B4423";
const BOARD_SEL = '[data-testid="board"]';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function usage(msg) {
  if (msg) process.stderr.write(`measure: ${msg}\n`);
  process.stderr.write(
    'usage: node tools/boards/measure.mjs <board-path-rel> [--css "<extra css>"] [--shots-dir <dir>] [--tag <WO-TAG>]\n',
  );
  process.exit(2);
}

function parseArgs(argv) {
  const out = { board: null, css: null, shotsDir: "dev/shots", tag: "WO-PIECE2" };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--css") {
      if (i + 1 >= argv.length) usage("--css needs a value");
      out.css = argv[++i];
    } else if (a === "--shots-dir") {
      if (i + 1 >= argv.length) usage("--shots-dir needs a value");
      out.shotsDir = argv[++i];
    } else if (a === "--tag") {
      if (i + 1 >= argv.length) usage("--tag needs a value");
      out.tag = argv[++i];
    } else if (a === "--help" || a === "-h") {
      usage();
    } else if (a.startsWith("--")) {
      usage(`unknown option ${a}`);
    } else if (out.board === null) {
      out.board = a;
    } else {
      usage(`unexpected argument ${a}`);
    }
  }
  if (!out.board) usage("missing <board-path-rel>");
  return out;
}

function stampNow(d = new Date()) {
  const p = (n) => String(n).padStart(2, "0");
  return (
    `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-` +
    `${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`
  );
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

function copyGolden(dest) {
  fs.cpSync(GOLDEN, dest, {
    recursive: true,
    filter: (src) => {
      const base = path.basename(src);
      return base !== "node_modules" && base !== ".git";
    },
  });
}

function walkFiles(dir, base = dir) {
  const entries = fs.readdirSync(dir, { withFileTypes: true });
  const files = [];
  for (const ent of entries) {
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) files.push(...walkFiles(full, base));
    else if (ent.isFile()) files.push(path.relative(base, full));
  }
  return files;
}

function overlayBoard(boardDir, publicDir) {
  for (const rel of walkFiles(boardDir)) {
    const target = path.join(publicDir, rel);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.copyFileSync(path.join(boardDir, rel), target);
  }
}

function zeroBox() {
  return { x0: 0, y0: 0, w: 0, h: 0, filled: 0 };
}

async function diffScreenshots(diffPage, aBase64, cBase64) {
  return diffPage.evaluate(
    async ([a, c]) => {
      const px = async (d) => {
        const i = new Image();
        i.src = "data:image/png;base64," + d;
        await i.decode();
        const k = document.createElement("canvas");
        k.width = i.width;
        k.height = i.height;
        const x = k.getContext("2d");
        x.drawImage(i, 0, 0);
        return [x.getImageData(0, 0, i.width, i.height).data, i.width, i.height];
      };
      const [A, w, h] = await px(a);
      const [C] = await px(c);
      const row = new Array(h).fill(0);
      const col = new Array(w).fill(0);
      let n = 0;
      for (let y = 0; y < h; y++) {
        for (let x = 0; x < w; x++) {
          const i = 4 * (y * w + x);
          const d = Math.max(
            Math.abs(A[i] - C[i]),
            Math.abs(A[i + 1] - C[i + 1]),
            Math.abs(A[i + 2] - C[i + 2]),
          );
          if (d > 12) {
            row[y]++;
            col[x]++;
            n++;
          }
        }
      }
      const span = (v, min) => [
        v.findIndex((t) => t >= min),
        v.length - 1 - [...v].reverse().findIndex((t) => t >= min),
      ];
      const [y0, y1] = span(row, Math.max(2, Math.floor(w * 0.01)));
      const [x0, x1] = span(col, Math.max(2, Math.floor(h * 0.01)));
      if (n === 0 || x0 < 0 || y0 < 0 || x1 < 0 || y1 < 0) {
        return { x0: 0, y0: 0, w: 0, h: 0, filled: 0 };
      }
      return {
        x0,
        y0,
        w: x1 - x0 + 1,
        h: y1 - y0 + 1,
        filled: +(n / ((x1 - x0 + 1) * (y1 - y0 + 1))).toFixed(3),
      };
    },
    [aBase64, cBase64],
  );
}

async function measureSelector(page, diffPage, selector) {
  const exists = await page.evaluate((s) => !!document.querySelector(s), selector);
  if (!exists) return { drawn: zeroBox(), tagged: null };

  const before = (await page.screenshot()).toString("base64");
  const tagged = await page.evaluate((s) => {
    const e = document.querySelector(s);
    if (!e) return null;
    e.style.setProperty("transition", "none", "important");
    e.style.setProperty("opacity", "0", "important");
    const r = e.getBoundingClientRect();
    return [r.x, r.y, r.width, r.height].map(Math.round);
  }, selector);
  const after = (await page.screenshot()).toString("base64");
  await page.evaluate((s) => {
    const e = document.querySelector(s);
    if (!e) return;
    e.style.removeProperty("opacity");
    void e.offsetWidth;
    e.style.removeProperty("transition");
  }, selector);
  const drawn = await diffScreenshots(diffPage, before, after);
  return { drawn, tagged };
}

// Colours of the drawn part: the pixels that vanish when the element is hidden,
// read in the picture where it is shown. A narrow single-colour band on all four
// sides is a frame and is skipped. Returns null when the part draws nothing.
async function diffColours(diffPage, aBase64, cBase64, targetHex) {
  return diffPage.evaluate(
    async ([a, c, target]) => {
      const load = async (d) => {
        const i = new Image();
        i.src = "data:image/png;base64," + d;
        await i.decode();
        const k = document.createElement("canvas");
        k.width = i.width;
        k.height = i.height;
        const x = k.getContext("2d", { willReadFrequently: true });
        x.drawImage(i, 0, 0);
        return { d: x.getImageData(0, 0, i.width, i.height).data, w: i.width, h: i.height };
      };
      const shown = await load(a);
      const hidden = await load(c);
      const { w, h } = shown;
      const t = [1, 3, 5].map((i) => parseInt(target.slice(i, i + 2), 16));
      const within = (r, g, b, rgb) =>
        Math.abs(r - rgb[0]) <= 2 && Math.abs(g - rgb[1]) <= 2 && Math.abs(b - rgb[2]) <= 2;
      const rgbAt = (x, y) => {
        const i = 4 * (y * w + x);
        return [shown.d[i], shown.d[i + 1], shown.d[i + 2]];
      };
      const sameRgb = (u, v) => within(u[0], u[1], u[2], v);

      const mask = new Uint8Array(w * h);
      let x0 = w, y0 = h, x1 = -1, y1 = -1, painted = 0;
      for (let y = 0; y < h; y++) {
        for (let x = 0; x < w; x++) {
          const i = 4 * (y * w + x);
          const d = Math.max(
            Math.abs(shown.d[i] - hidden.d[i]),
            Math.abs(shown.d[i + 1] - hidden.d[i + 1]),
            Math.abs(shown.d[i + 2] - hidden.d[i + 2]),
          );
          if (d > 12) {
            const p = y * w + x;
            mask[p] = 1;
            painted++;
            if (x < x0) x0 = x;
            if (x > x1) x1 = x;
            if (y < y0) y0 = y;
            if (y > y1) y1 = y;
          }
        }
      }
      if (painted === 0) return null;
      const bw = x1 - x0 + 1, bh = y1 - y0 + 1;
      const fps = [0.35, 0.5, 0.65];
      const median = (v) => [...v].sort((p, q) => p - q)[Math.floor(v.length / 2)];

      // Run of the edge colour inward from one side, along three sample lines.
      const hRun = (fromLeft) => {
        const runs = [];
        for (const f of fps) {
          const y = y0 + Math.min(bh - 1, Math.round(bh * f));
          let x = fromLeft ? x0 : x1;
          const step = fromLeft ? 1 : -1;
          if (!mask[y * w + x]) continue;
          const edge = rgbAt(x, y);
          let n = 0;
          while (x >= x0 && x <= x1 && mask[y * w + x] && sameRgb(rgbAt(x, y), edge)) {
            n++;
            x += step;
          }
          runs.push(n);
        }
        return runs.length ? median(runs) : 0;
      };
      const vRun = (fromTop) => {
        const runs = [];
        for (const f of fps) {
          const x = x0 + Math.min(bw - 1, Math.round(bw * f));
          let y = fromTop ? y0 : y1;
          const step = fromTop ? 1 : -1;
          if (!mask[y * w + x]) continue;
          const edge = rgbAt(x, y);
          let n = 0;
          while (y >= y0 && y <= y1 && mask[y * w + x] && sameRgb(rgbAt(x, y), edge)) {
            n++;
            y += step;
          }
          runs.push(n);
        }
        return runs.length ? median(runs) : 0;
      };
      const band = (n, dim) => (n > 0 && n < 0.35 * dim ? n + 1 : 0);
      const ins = {
        l: band(hRun(true), bw),
        r: band(hRun(false), bw),
        t: band(vRun(true), bh),
        b: band(vRun(false), bh),
      };

      const tally = new Map();
      let total = 0, ok = 0;
      const scan = (l, r, tp, bt) => {
        tally.clear();
        total = 0;
        ok = 0;
        for (let y = y0 + tp; y <= y1 - bt; y++) {
          if (y < 0 || y >= h) continue;
          for (let x = x0 + l; x <= x1 - r; x++) {
            if (x < 0 || x >= w) continue;
            const p = y * w + x;
            if (!mask[p]) continue;
            const i = 4 * p;
            const rr = shown.d[i], gg = shown.d[i + 1], bb = shown.d[i + 2];
            total++;
            if (within(rr, gg, bb, t)) ok++;
            const key = (rr << 16) | (gg << 8) | bb;
            tally.set(key, (tally.get(key) || 0) + 1);
          }
        }
      };
      if (bw - ins.l - ins.r >= 2 && bh - ins.t - ins.b >= 2) scan(ins.l, ins.r, ins.t, ins.b);
      if (total === 0) scan(0, 0, 0, 0);
      if (total === 0) return null;
      let top = 0, topN = -1;
      for (const [k, n] of tally) {
        if (n > topN) {
          top = k;
          topN = n;
        }
      }
      return {
        fraction_within_2steps: +(ok / total).toFixed(3),
        dominant: "#" + top.toString(16).padStart(6, "0"),
        distinct_colours: tally.size,
      };
    },
    [aBase64, cBase64, targetHex],
  );
}

// P110 frame colours: the band between the board's measured outer bbox and the
// inner felt edge, read from the same shown/hidden pair as diffColours. The
// edge colour runs inward from each side give the frame thickness; the band is
// the masked pixels outside that inset. Returns null when the drawn edge is not
// a frame (a solid board, whose edge colour runs far into the felt).
async function diffFrameColour(diffPage, aBase64, cBase64, targetHex) {
  return diffPage.evaluate(
    async ([a, c, target]) => {
      const load = async (d) => {
        const i = new Image();
        i.src = "data:image/png;base64," + d;
        await i.decode();
        const k = document.createElement("canvas");
        k.width = i.width;
        k.height = i.height;
        const x = k.getContext("2d", { willReadFrequently: true });
        x.drawImage(i, 0, 0);
        return { d: x.getImageData(0, 0, i.width, i.height).data, w: i.width, h: i.height };
      };
      const shown = await load(a);
      const hidden = await load(c);
      const { w, h } = shown;
      const t = [1, 3, 5].map((i) => parseInt(target.slice(i, i + 2), 16));
      const within = (r, g, b, rgb) =>
        Math.abs(r - rgb[0]) <= 2 && Math.abs(g - rgb[1]) <= 2 && Math.abs(b - rgb[2]) <= 2;
      const rgbAt = (x, y) => {
        const i = 4 * (y * w + x);
        return [shown.d[i], shown.d[i + 1], shown.d[i + 2]];
      };
      const sameRgb = (u, v) => within(u[0], u[1], u[2], v);

      const mask = new Uint8Array(w * h);
      let x0 = w, y0 = h, x1 = -1, y1 = -1, painted = 0;
      for (let y = 0; y < h; y++) {
        for (let x = 0; x < w; x++) {
          const i = 4 * (y * w + x);
          const d = Math.max(
            Math.abs(shown.d[i] - hidden.d[i]),
            Math.abs(shown.d[i + 1] - hidden.d[i + 1]),
            Math.abs(shown.d[i + 2] - hidden.d[i + 2]),
          );
          if (d > 12) {
            const p = y * w + x;
            mask[p] = 1;
            painted++;
            if (x < x0) x0 = x;
            if (x > x1) x1 = x;
            if (y < y0) y0 = y;
            if (y > y1) y1 = y;
          }
        }
      }
      if (painted === 0) return null;
      const bw = x1 - x0 + 1, bh = y1 - y0 + 1;
      const fps = [0.35, 0.5, 0.65];
      const median = (v) => [...v].sort((p, q) => p - q)[Math.floor(v.length / 2)];

      const hRun = (fromLeft) => {
        const runs = [];
        for (const f of fps) {
          const y = y0 + Math.min(bh - 1, Math.round(bh * f));
          let x = fromLeft ? x0 : x1;
          const step = fromLeft ? 1 : -1;
          if (!mask[y * w + x]) continue;
          const edge = rgbAt(x, y);
          let n = 0;
          while (x >= x0 && x <= x1 && mask[y * w + x] && sameRgb(rgbAt(x, y), edge)) {
            n++;
            x += step;
          }
          runs.push(n);
        }
        return runs.length ? median(runs) : 0;
      };
      const vRun = (fromTop) => {
        const runs = [];
        for (const f of fps) {
          const x = x0 + Math.min(bw - 1, Math.round(bw * f));
          let y = fromTop ? y0 : y1;
          const step = fromTop ? 1 : -1;
          if (!mask[y * w + x]) continue;
          const edge = rgbAt(x, y);
          let n = 0;
          while (y >= y0 && y <= y1 && mask[y * w + x] && sameRgb(rgbAt(x, y), edge)) {
            n++;
            y += step;
          }
          runs.push(n);
        }
        return runs.length ? median(runs) : 0;
      };
      const frameSide = (n, dim) => (n > 0 && n < 0.35 * dim ? n : 0);
      const ins = {
        l: frameSide(hRun(true), bw),
        r: frameSide(hRun(false), bw),
        t: frameSide(vRun(true), bh),
        b: frameSide(vRun(false), bh),
      };
      if (ins.l + ins.r + ins.t + ins.b === 0) return null;

      const tally = new Map();
      let total = 0, ok = 0;
      for (let y = y0; y <= y1; y++) {
        for (let x = x0; x <= x1; x++) {
          if (
            x >= x0 + ins.l &&
            x <= x1 - ins.r &&
            y >= y0 + ins.t &&
            y <= y1 - ins.b
          )
            continue;
          const p = y * w + x;
          if (!mask[p]) continue;
          const i = 4 * p;
          const rr = shown.d[i], gg = shown.d[i + 1], bb = shown.d[i + 2];
          total++;
          if (within(rr, gg, bb, t)) ok++;
          const key = (rr << 16) | (gg << 8) | bb;
          tally.set(key, (tally.get(key) || 0) + 1);
        }
      }
      if (total === 0) return null;
      let top = 0, topN = -1;
      for (const [k, n] of tally) {
        if (n > topN) {
          top = k;
          topN = n;
        }
      }
      return {
        fraction_within_2steps: +(ok / total).toFixed(3),
        dominant: "#" + top.toString(16).padStart(6, "0"),
        distinct_colours: tally.size,
      };
    },
    [aBase64, cBase64, targetHex],
  );
}

// P110 page colour: the outermost 2px ring of the full-page screenshot, the
// board's own box (plus 2px) skipped as P110's page scan does.
async function measurePageColour(diffPage, shotBase64, targetHex, boardBox) {
  return diffPage.evaluate(
    async ([a, target, b]) => {
      const i = new Image();
      i.src = "data:image/png;base64," + a;
      await i.decode();
      const k = document.createElement("canvas");
      k.width = i.width;
      k.height = i.height;
      const x = k.getContext("2d", { willReadFrequently: true });
      x.drawImage(i, 0, 0);
      const { data, width: w, height: h } = x.getImageData(0, 0, i.width, i.height);
      const t = [1, 3, 5].map((j) => parseInt(target.slice(j, j + 2), 16));
      const within = (r, g, bl) =>
        Math.abs(r - t[0]) <= 2 && Math.abs(g - t[1]) <= 2 && Math.abs(bl - t[2]) <= 2;
      const skip =
        b && b.w > 0
          ? (px, py) => px > b.x0 - 2 && px < b.x0 + b.w + 2 && py > b.y0 - 2 && py < b.y0 + b.h + 2
          : () => false;
      const tally = new Map();
      let total = 0, ok = 0;
      for (let py = 0; py < h; py++) {
        for (let px = 0; px < w; px++) {
          if (px >= 2 && py >= 2 && px < w - 2 && py < h - 2) continue;
          if (skip(px, py)) continue;
          const j = 4 * (py * w + px);
          const rr = data[j], gg = data[j + 1], bb = data[j + 2];
          total++;
          if (within(rr, gg, bb)) ok++;
          const key = (rr << 16) | (gg << 8) | bb;
          tally.set(key, (tally.get(key) || 0) + 1);
        }
      }
      if (total === 0) return null;
      let top = 0, topN = -1;
      for (const [key, n] of tally) {
        if (n > topN) {
          top = key;
          topN = n;
        }
      }
      return {
        fraction_within_2steps: +(ok / total).toFixed(3),
        dominant: "#" + top.toString(16).padStart(6, "0"),
        distinct_colours: tally.size,
      };
    },
    [shotBase64, targetHex, boardBox],
  );
}

async function measureColour(page, diffPage, selector, targetHex, diffFn = diffColours) {
  const targetTag = await page.evaluate((s) => {
    const e = document.querySelector(s);
    return e ? (e.getAttribute("data-testid") || "") : null;
  }, selector);
  if (targetTag === null) return null;

  const hideTags = ON_BOARD.filter((t) => t !== targetTag);
  const css =
    "*,*::before,*::after{transition:none!important}" +
    hideTags.map((t) => `[data-testid="${t}"]`).join(",") +
    "{visibility:hidden!important}";
  const styleTag = await page.addStyleTag({ content: css });
  let before, after;
  try {
    await page.evaluate(
      () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))),
    );
    before = (await page.screenshot()).toString("base64");
    await page.evaluate((s) => {
      const e = document.querySelector(s);
      if (!e) return;
      e.style.setProperty("transition", "none", "important");
      e.style.setProperty("opacity", "0", "important");
    }, selector);
    await page.evaluate(
      () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))),
    );
    after = (await page.screenshot()).toString("base64");
  } finally {
    await page.evaluate((s) => {
      const e = document.querySelector(s);
      if (!e) return;
      e.style.removeProperty("opacity");
      void e.offsetWidth;
      e.style.removeProperty("transition");
    }, selector);
    await styleTag.evaluate((el) => el.remove());
  }
  return diffFn(diffPage, before, after, targetHex);
}

async function settle(page) {
  let prev = null;
  let stable = false;
  for (let i = 0; i < 8; i++) {
    const shot = await page.screenshot();
    if (prev && shot.equals(prev)) {
      stable = true;
      break;
    }
    prev = shot;
    await page.waitForTimeout(120);
  }
  if (!stable) await page.waitForTimeout(700);
}

const round3 = (n) => (Number.isFinite(n) ? +n.toFixed(3) : null);

function derive(vw, vh, board, playfield, bar, tray) {
  void playfield;
  const noBarTray = bar.w <= 0 || tray.w <= 0;
  const rawPointPx = noBarTray ? board.w / 12 : (board.w - bar.w - tray.w) / 12;
  const point_px = Number.isFinite(rawPointPx) && rawPointPx > 0 ? rawPointPx : 0;
  const bar_points = point_px > 0 ? bar.w / point_px : 0;
  const tray_points = point_px > 0 ? tray.w / point_px : 0;

  let left_half = null;
  let right_half = null;
  let halves_ratio = null;
  if (bar.w > 0 && board.w > 0) {
    left_half = bar.x0 - board.x0;
    right_half =
      tray.w > 0
        ? tray.x0 - (bar.x0 + bar.w)
        : board.x0 + board.w - (bar.x0 + bar.w);
    const mn = Math.min(left_half, right_half);
    const mx = Math.max(left_half, right_half);
    halves_ratio = mn > 0 ? mx / mn : null;
  }

  const d = {
    point_px: round3(point_px),
    bar_points: round3(bar_points),
    tray_points: round3(tray_points),
    left_half: left_half === null ? null : round3(left_half),
    right_half: right_half === null ? null : round3(right_half),
    halves_ratio: halves_ratio === null ? null : round3(halves_ratio),
    bar_h_frac: board.h > 0 ? round3(bar.h / board.h) : null,
    tray_h_frac: board.h > 0 ? round3(tray.h / board.h) : null,
    tray_right_gap:
      tray.w > 0 && board.w > 0
        ? round3(board.x0 + board.w - (tray.x0 + tray.w))
        : null,
    board_shape: board.h > 0 ? round3(board.w / board.h) : null,
    board_left_share: vw > 0 ? round3(board.x0 / vw) : null,
    board_right_share: vw > 0 ? round3((board.x0 + board.w) / vw) : null,
    board_width_share: vw > 0 ? round3(board.w / vw) : null,
    vw,
    vh,
  };
  if (noBarTray) d.note = "no bar/tray";
  return d;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const boardDir = path.join(BOARDS, args.board);
  if (!fs.existsSync(boardDir) || !fs.statSync(boardDir).isDirectory()) {
    throw new Error(`board folder not found: ${boardDir}`);
  }
  if (!fs.existsSync(GOLDEN)) throw new Error(`golden not found: ${GOLDEN}`);
  const boardName = path.basename(path.normalize(args.board));
  const shotsDir = path.isAbsolute(args.shotsDir)
    ? args.shotsDir
    : path.join(ROOT, args.shotsDir);
  fs.mkdirSync(shotsDir, { recursive: true });

  const workDir = fs.mkdtempSync(path.join(os.tmpdir(), "measure-board-"));
  let child = null;
  let browser = null;
  const pageErrors = [];

  try {
    copyGolden(workDir);
    overlayBoard(boardDir, path.join(workDir, "public"));
    if (args.css !== null) {
      fs.appendFileSync(path.join(workDir, "public", "style.css"), "\n" + args.css + "\n");
    }

    const port = await freePort();
    const env = { ...process.env, PORT: String(port) };
    delete env.BENCH_PORT;
    let serverErr = "";
    child = spawn(
      process.execPath,
      ["--experimental-strip-types", "src/server.ts"],
      { cwd: workDir, env, detached: true, stdio: ["ignore", "ignore", "pipe"] },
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

    const require = createRequire("/Users/jerrysmith/Desktop/OpenDyno/grader/package.json");
    const { chromium } = require("@playwright/test");
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: VIEWPORTS[0][0], height: VIEWPORTS[0][1] } });
    page.on("console", (m) => {
      if (m.type() === "error") pageErrors.push(`console: ${m.text()}`);
    });
    page.on("pageerror", (e) => pageErrors.push(`pageerror: ${e.message}`));
    page.on("requestfailed", (r) =>
      pageErrors.push(`requestfailed: ${r.url()} ${r.failure()?.errorText ?? ""}`),
    );
    const diffPage = await browser.newPage();

    const windows = [];
    for (const [vw, vh] of VIEWPORTS) {
      await page.setViewportSize({ width: vw, height: vh });
      await page.goto(`http://127.0.0.1:${port}/`);
      await page.addStyleTag({ content: '* { animation: none !important; }' });
      await page.waitForTimeout(1600);
      await settle(page);

      const base = `${stampNow()}_${args.tag}_${boardName}_good_${vw}x${vh}`;
      let shotName = `${base}.png`;
      for (let r = 1; fs.existsSync(path.join(shotsDir, shotName)); r++) {
        shotName = `${base}_r${r}.png`;
      }
      const shotPath = path.join(shotsDir, shotName);
      const fullShot = await page.screenshot({ fullPage: true });
      fs.writeFileSync(shotPath, fullShot);

      const boxes = {};
      let boardTagged = null;
      for (const [name, sel] of SELECTORS) {
        const { drawn, tagged } = await measureSelector(page, diffPage, sel);
        boxes[name] = drawn;
        if (name === "board") boardTagged = tagged;
      }

      const colour = {};
      for (const [name, sel, hex] of COLOUR_PARTS) {
        colour[name] = await measureColour(page, diffPage, sel, hex);
      }
      const frame = await measureColour(page, diffPage, BOARD_SEL, FRAME_HEX, diffFrameColour);
      const pageColour = await measurePageColour(
        diffPage,
        fullShot.toString("base64"),
        PAGE_HEX,
        boxes.board,
      );

      const scroll = await page.evaluate(() => ({
        scrollX: document.documentElement.scrollWidth > innerWidth,
        scrollY: document.documentElement.scrollHeight > innerHeight,
      }));

      const b = boxes.board;
      const clipped =
        (boardTagged !== null &&
          (boardTagged[0] < -0.5 ||
            boardTagged[1] < -0.5 ||
            boardTagged[0] + boardTagged[2] > vw + 0.5 ||
            boardTagged[1] + boardTagged[3] > vh + 0.5)) ||
        (b.w > 0 && (b.x0 < 0 || b.y0 < 0 || b.x0 + b.w > vw || b.y0 + b.h > vh));

      const offTray = boxes["off-tray"];
      windows.push({
        viewport: `${vw}x${vh}`,
        shot: shotPath,
        board: b,
        playfield: boxes.playfield,
        bar: boxes.bar,
        offTray,
        colour,
        page: pageColour,
        frame,
        scrollX: scroll.scrollX,
        scrollY: scroll.scrollY,
        clipped,
        derived: derive(vw, vh, b, boxes.playfield, boxes.bar, offTray),
      });
    }

    process.stdout.write(JSON.stringify({ board: args.board, windows }, null, 2) + "\n");
    if (pageErrors.length) {
      process.stderr.write(`[measure] page errors: ${JSON.stringify(pageErrors)}\n`);
    }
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
    try {
      await fsp.rm(workDir, { recursive: true, force: true });
    } catch {}
  }
}

main().catch((err) => {
  process.stderr.write(`measure: ${err?.stack || err}\n`);
  process.exitCode = 1;
});
