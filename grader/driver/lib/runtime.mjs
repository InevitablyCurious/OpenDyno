/**
 * Runtime for a whole-game driver: one golden server on a SAFE, non-reserved
 * port, one browser, one context, one page — reused for the whole game.
 *
 * ── WHY THE PORT DANCE ──────────────────────────────────────────────────────
 *
 * `lib/harness.ts` computes `PORT`/`BASE_URL` AT IMPORT from
 * `BENCH_PORT + WORKER_INDEX`. So the environment must be settled BEFORE the
 * dynamic `import()` below, never after: a static top-level import would freeze
 * the default 8002 (or whichever worker slot the caller's runner set) and the
 * server would bind a port nobody chose. For the same reason this module can
 * serve ONE server per process: the harness module is cached after the first
 * import, so a second `startDriverServer` cannot move `PORT`. That is checked
 * and refused loudly rather than silently binding the first port again.
 *
 * 8700–8730, 4545 and 8811 are the operator's reserved services. A driver must
 * never take one, so candidates are drawn from 20000–59999 and refused if
 * reserved. `freePort()` is the final gate: on the host it throws HARNESS INFRA
 * if something grabbed the port between the probe and the boot.
 */

import { chromium } from "@playwright/test";
import net from "node:net";
import path from "node:path";

// Reaper state: the server child's pid, and whether a clean stop already ran.
let serverPid = null;
let serverStopped = false;

/** Ports a driver must never bind: the reserved service block 8700–8730 + two singletons. */
export const RESERVED_PORTS = new Set([
  ...Array.from({ length: 31 }, (_, i) => 8700 + i),
  4545,
  8811,
]);

/** Whether `port` can be bound on loopback right now (the same probe the harness uses). */
export async function isPortFree(port) {
  return await new Promise((resolve) => {
    const server = net.createServer();
    let settled = false;
    const finish = (free) => {
      if (settled) return;
      settled = true;
      server.removeAllListeners();
      try {
        server.close();
      } catch {
        // Never listened — nothing to close.
      }
      resolve(free);
    };
    server.once("error", () => finish(false));
    server.once("listening", () => finish(true));
    try {
      server.listen({ port, host: "127.0.0.1", exclusive: true });
    } catch {
      finish(false);
    }
  });
}

/** A free port outside the reserved block. Bounded: throws after 200 misses. */
export async function pickFreePort() {
  for (let attempt = 0; attempt < 200; attempt += 1) {
    const candidate = 20000 + Math.floor(Math.random() * 40000);
    if (RESERVED_PORTS.has(candidate)) continue;
    if (await isPortFree(candidate)) return candidate;
  }
  throw new Error(
    "runtime: no free port outside 8700-8730/4545/8811 after 200 tries",
  );
}

/**
 * Boot the driver's server through the grader harness.
 *
 * `targetDir` — absolute dir to run (a planted fault); null/undefined runs the
 * repo golden (`task/backgammon/golden`), which `harness.ts` resolves itself.
 */
export async function startDriverServer(targetDir) {
  const port = await pickFreePort();

  // Settle the environment BEFORE the harness module is evaluated.
  process.env.BENCH_PORT = String(port);
  delete process.env.TEST_PARALLEL_INDEX;
  delete process.env.VITEST_POOL_ID;
  if (targetDir) process.env.BENCH_TARGET = path.resolve(targetDir);
  else delete process.env.BENCH_TARGET;

  const harness = await import(new URL("../../lib/harness.ts", import.meta.url).href);

  // The harness module is cached for the whole process floor: a second call
  // could never re-bind PORT, and would boot the OLD port while returning the
  // new one. Refuse instead of lying.
  if (harness.PORT !== port) {
    throw new Error(
      `runtime: harness already bound port ${harness.PORT}; one driver server per process (asked for ${port})`,
    );
  }

  // Final gate — throws HARNESS INFRA if the port was taken since the probe.
  await harness.freePort(port);

  const handle = await harness.startServer({ debug: true });
  serverPid = handle?.proc?.pid ?? null;
  serverStopped = false;
  return { port, handle, baseUrl: handle.baseUrl, harness };
}

/** One headless browser for the whole game. */
export async function launchBrowser(headless = true) {
  return chromium.launch({ headless });
}

/** One page on the board, ready to click. */
export async function openPage(browser, baseUrl) {
  const page = await browser.newPage();
  page.setDefaultTimeout(8000);
  await page.goto(`${baseUrl}/`, { waitUntil: "domcontentloaded" });
  await page
    .locator('[data-testid="board"]')
    .waitFor({ state: "visible", timeout: 10000 });
  return page;
}

// ── state, through the API (independent of the page) ─────────────────────────

export async function readState(baseUrl) {
  const res = await fetch(`${baseUrl}/api/state`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: "{}",
  });
  return res.json();
}

export async function queueDice(baseUrl, dice) {
  const res = await fetch(`${baseUrl}/api/debug/roll`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ dice }),
  });
  return res.json();
}

// ── click plumbing ──────────────────────────────────────────────────────────

/** Poll until `locator` is enabled, then throw a named error if it never is. */
async function waitEnabled(locator, timeoutMs, what) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    if (await locator.isEnabled().catch(() => false)) return;
    if (Date.now() > deadline) {
      throw new Error(`runtime: ${what} never became enabled within ${timeoutMs}ms`);
    }
    await locator.page().waitForTimeout(50);
  }
}

/** A real mouse click on the element's centre (the app binds DOM onclick). */
async function clickCentre(page, locator) {
  const box = await locator.boundingBox();
  if (!box) {
    await locator.click();
    return;
  }
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
}

/** Press Roll once it is enabled. */
export async function clickRoll(page) {
  const btn = page.locator('[data-testid="rollBtn"]');
  await waitEnabled(btn, 10000, "Roll button");
  await clickCentre(page, btn);
}

/**
 * What actually sits at viewport (x, y)? A move hint hijacks a click on the
 * board: a hint left over from an earlier move sits over the point column it
 * was drawn for, so a source click on that column replays the OLD move. The
 * driver inspects the exact point it is about to click, BEFORE clicking, so a
 * hijack is reported instead of silently taken.
 *
 * Returns one of:
 *   { kind: "none" }                     — nothing drawn there
 *   { kind: "hint", dataMove, text, title, center }
 *   { kind: "checker" } | { kind: "point" }
 *   { kind: "other", tag, cls }
 */
export async function inspectClickPoint(page, x, y) {
  return page.evaluate(({ x, y }) => {
    const el = document.elementFromPoint(x, y);
    if (!el) return { kind: "none" };
    const hint = el.closest('[data-testid="hint"]');
    if (hint) {
      const raw = hint.getAttribute("data-move");
      let dataMove = null;
      if (raw) {
        try {
          dataMove = JSON.parse(raw);
        } catch {
          // A data-move that does not parse is not a claim we can check.
        }
      }
      const r = hint.getBoundingClientRect();
      return {
        kind: "hint",
        dataMove,
        text: (hint.textContent || "").trim(),
        title: (hint.getAttribute("title") || "").trim(),
        center: { x: r.x + r.width / 2, y: r.y + r.height / 2 },
      };
    }
    if (el.closest('[data-testid="checker"]')) return { kind: "checker" };
    if (el.closest('[data-testid="point"]')) return { kind: "point" };
    return { kind: "other", tag: String(el.tagName), cls: String(el.className || "") };
  }, { x, y });
}

/**
 * Select the source to move from: the bar's topmost white checker (`from === 0`),
 * or a point's whole column (`from` 1..24). Waits for the move hints to appear.
 *
 * For a column point this RETURNS what sat at the exact click point before the
 * click — a `{ kind: "hint", … }` means a stale hint was about to take the click
 * (see `inspectClickPoint`). The bar path returns null.
 */
export async function clickSource(page, from) {
  let inspection = null;
  if (from === 0) {
    // The bar's white piece a player's mouse would land on: the last one whose middle no other
    // piece covers. The click may be taken by the piece or by the bar under it: a page can let
    // clicks through its pieces, as run 1798150386's does. Never a class of the page's own
    // (`selectable` was our page's, and in no spec), though where it is given it says which.
    const spot = await page.evaluate(() =>
      [...document.querySelectorAll('[data-testid="checker"][data-color="white"][data-loc="bar"]')]
        .filter((el) => el.checkVisibility())
        .map((el) => {
          const r = el.getBoundingClientRect();
          const x = r.x + r.width / 2, y = r.y + r.height / 2;
          const over = document.elementFromPoint(x, y)?.closest('[data-testid="checker"]');
          return { x, y, clear: !over || over === el, marked: el.classList.contains("selectable") };
        }),
    );
    if (!spot.length) throw new Error("runtime: no white piece on the bar could be clicked");
    // With several on the bar a page may lift only the top one, and which that is, is the
    // page's to draw: a player whose click does nothing tries the next.
    const order = [...spot].reverse().sort((a, b) => Number(b.marked) - Number(a.marked) || Number(b.clear) - Number(a.clear));
    const hint = page.locator('[data-testid="hint"]').first();
    for (const at of order) {
      await page.mouse.click(at.x, at.y);
      if (await hint.waitFor({ state: "visible", timeout: 700 }).then(() => true, () => false)) break;
    }
  } else {
    const column = page.locator(`[data-testid="point"][data-point="${from}"]`);
    await column.waitFor({ state: "visible", timeout: 3000 });
    const box = await column.boundingBox();
    if (box) {
      inspection = await inspectClickPoint(
        page,
        box.x + box.width / 2,
        box.y + box.height / 2,
      );
    }
    await clickCentre(page, column);
  }
  await page
    .locator('[data-testid="hint"]')
    .first()
    .waitFor({ state: "visible", timeout: 3000 });
  return inspection;
}

/** End the turn once it is enabled. */
export async function clickEndTurn(page) {
  const btn = page.locator('[data-testid="endTurnBtn"]');
  await waitEnabled(btn, 10000, "End Turn button");
  await clickCentre(page, btn);
}

/** Offer a double once the button is enabled. */
export async function clickDouble(page) {
  const btn = page.locator('[data-testid="doubleBtn"]');
  await waitEnabled(btn, 10000, "Double button");
  await clickCentre(page, btn);
}

/** Undo the last move via the page's own Undo button (server + page sync in one gesture). */
export async function clickUndo(page) {
  const btn = page.locator('[data-testid="undoBtn"]');
  await waitEnabled(btn, 10000, "Undo button");
  await clickCentre(page, btn);
}

// ── modals ──────────────────────────────────────────────────────────────────

/** Close a pop-up the page may show after a taken double. The spec asks for the answer to be said, not for a pop-up. */
export async function dismissModal(page) {
  const overlay = page.locator('[data-testid="modalOverlay"]');
  const shown = await overlay.waitFor({ state: "visible", timeout: 1500 }).then(() => true, () => false);
  if (!shown) return;
  const primary = overlay.getByRole("button").filter({ visible: true }).last();
  if ((await primary.count()) === 0) return;
  await clickCentre(page, primary);
}

/** Take the computer's double: the spec's button reads Accept or Take, wherever the page puts it. */
export async function clickAcceptDouble(page) {
  const accept = page.getByRole("button", { name: /\baccept|\btake\b(?!\s*back)/i }).filter({ visible: true }).first();
  await accept.waitFor({ state: "visible", timeout: 10000 });
  await clickCentre(page, accept);
}

/** Start a new game once it is won: from the pop-up if it offers one, else the page's own button. */
export async function clickNewGameModal(page) {
  const overlay = page.locator('[data-testid="modalOverlay"]');
  const inside = overlay.getByRole("button", { name: /new game|play again/i }).filter({ visible: true }).first();
  if (await inside.waitFor({ state: "visible", timeout: 2000 }).then(() => true, () => false)) {
    await clickCentre(page, inside);
    return;
  }
  const close = overlay.getByRole("button").filter({ visible: true }).last();
  if ((await close.count()) > 0) await clickCentre(page, close);
  const own = page.locator('[data-testid="newGameBtn"]');
  await own.waitFor({ state: "visible", timeout: 8000 });
  await clickCentre(page, own);
}

// ── reading the drawn board ─────────────────────────────────────────────────

/**
 * Count the drawn checkers by colour and location. Numeric locations are keys
 * `1..24`; the bar and off tray keep the strings `"bar"` / `"off"`.
 */
export async function readDomBoard(page) {
  const drawn = await page.$$eval('[data-testid="checker"]', (els) =>
    els.map((el) => [el.dataset.color, el.dataset.loc]),
  );
  const counts = { white: {}, black: {} };
  for (const [color, loc] of drawn) {
    if ((color !== "white" && color !== "black") || !loc) continue;
    const key = loc === "bar" || loc === "off" ? loc : Number(loc);
    const bucket = counts[color];
    bucket[key] = (bucket[key] ?? 0) + 1;
  }
  return counts;
}

// ── teardown ────────────────────────────────────────────────────────────────

/** Close the browser and stop the server. Idempotent; never throws. */
export async function closeAll(browser, handle, harness) {
  if (browser) {
    try {
      await browser.close();
    } catch {
      // Already closed.
    }
  }
  if (handle && harness) {
    try {
      await harness.stopServer(handle);
    } catch {
      // Already stopped.
    }
  }
  serverStopped = true;
}

// ── geometry + cleanup hooks ──

/** The destination point's column box + orientation. isTop = wide end at the board edge (points 13..24). */
export async function readPointBox(page, num) {
  const box = await page.locator(`[data-testid="point"][data-point="${num}"]`).boundingBox();
  if (!box) throw new Error(`runtime: point column ${num} was not measurable`);
  return {
    x: box.x, y: box.y, width: box.width, height: box.height,
    centerX: box.x + box.width / 2, centerY: box.y + box.height / 2,
    isTop: num >= 13,
  };
}

/**
 * A click point in the destination point's column that the POINT div itself
 * receives (elementFromPoint === the point) — i.e. not covered by a hint or a
 * selectable checker. `kind === "triangle"` → inside the triangle (the ::before
 * clip-path); `kind === "rect"` → inside the column but OUTSIDE the triangle
 * (the bare margin beyond the apex). Returns viewport {x,y} or null if no
 * candidate is clear.
 */
export async function findColumnClickPoint(page, num, kind) {
  return page.evaluate(({ num, kind }) => {
    const point = document.querySelector(`[data-testid="point"][data-point="${num}"]`);
    if (!point) return null;
    const r = point.getBoundingClientRect();
    const isTop = Number(num) >= 13;
    const triLeft = r.x + 0.08 * r.width;
    const triRight = r.x + 0.92 * r.width;
    const triHalf = (triRight - triLeft) / 2;
    const triCx = (triLeft + triRight) / 2;
    const triH = 0.88 * r.height;
    const triTop = isTop ? r.y : r.y + 0.12 * r.height;
    const triBottom = triTop + triH;
    const inTri = (x, y) => {
      if (y < triTop || y > triBottom) return false;
      const depth = (y - triTop) / triH;
      return Math.abs(x - triCx) <= triHalf * (1 - depth);
    };
    const inColumn = (x, y) => x >= r.x && x <= r.x + r.width && y >= r.y && y <= r.y + r.height;
    // The point or anything drawn inside it, never a piece or a hint lying on it. A page may
    // draw the triangle as an element of its own: run 1798150386's does, no spot ever "hit the
    // point", and a board that plays was about to be told its click did nothing.
    const hitsPoint = (x, y) => {
      const el = document.elementFromPoint(x, y);
      return !!el && point.contains(el) && !el.closest('[data-testid="hint"], [data-testid="checker"]');
    };
    const candidates = [];
    if (kind === "triangle") {
      for (const f of [0.20, 0.35, 0.50, 0.65, 0.80]) candidates.push({ x: triCx, y: triTop + f * triH });
    } else {
      const y = isTop ? r.y + 0.94 * r.height : r.y + 0.06 * r.height;
      for (const fx of [0.5, 0.30, 0.70, 0.20, 0.80]) candidates.push({ x: r.x + fx * r.width, y });
    }
    for (const c of candidates) {
      if (!inColumn(c.x, c.y)) continue;
      if (kind === "triangle" && !inTri(c.x, c.y)) continue;
      if (kind === "rect" && inTri(c.x, c.y)) continue;
      if (hitsPoint(c.x, c.y)) return { x: c.x, y: c.y };
    }
    return null;
  }, { num, kind });
}

/** Click the off tray's centre (bear-off destination). */
export async function clickOffTray(page) {
  const tray = page.locator('[data-testid="off-tray"]');
  await tray.waitFor({ state: "visible", timeout: 3000 });
  await clickCentre(page, tray);
}

/**
 * The hint whose centre lies inside the destination: the point column for
 * to 1..24, or the off tray for to 25. Returns {x,y} or null.
 */
export async function findHintPoint(page, to) {
  const box = to === 25
    ? await page.locator('[data-testid="off-tray"]').boundingBox()
    : await page.locator(`[data-testid="point"][data-point="${to}"]`).boundingBox();
  if (!box) throw new Error(`runtime: destination ${to} was not measurable`);
  const hints = await page.locator('[data-testid="hint"]').evaluateAll((els) =>
    els.map((el) => {
      const r = el.getBoundingClientRect();
      return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
    }),
  );
  return (
    hints.find((p) => p.x >= box.x && p.x <= box.x + box.width && p.y >= box.y && p.y <= box.y + box.height) ?? null
  );
}

/** Click the hint for destination `to`. Throws if no hint is at that destination. */
export async function clickHintAtDestination(page, to) {
  const p = await findHintPoint(page, to);
  if (!p) throw new Error(`runtime: no hint at destination ${to}`);
  await page.mouse.click(p.x, p.y);
}

/** Synchronous reaper: SIGKILL the server child if it was never cleanly stopped. */
export function reapServerSync() {
  if (serverPid && !serverStopped) {
    try { process.kill(serverPid, "SIGKILL"); } catch {}
    serverStopped = true;
  }
}

/**
 * Register process-level cleanup hooks. Call once per game after browser+server
 * are up: on normal exit the reaper SIGKILLs a still-live server child; on
 * SIGTERM/SIGINT/SIGHUP it runs closeAll (browser + server) then exits.
 */
export function registerCleanupHooks(browser, handle, harness) {
  process.on("exit", () => reapServerSync());
  let shuttingDown = false;
  const shutdown = async (signal) => {
    if (shuttingDown) return;
    shuttingDown = true;
    try { await closeAll(browser, handle, harness); } catch {}
    serverStopped = true;
    process.exit(signal === "SIGINT" ? 130 : 143);
  };
  process.once("SIGTERM", () => { shutdown("SIGTERM"); });
  process.once("SIGINT", () => { shutdown("SIGINT"); });
  process.once("SIGHUP", () => { shutdown("SIGHUP"); });
}
