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
 * Select the source to move from: the bar's topmost white checker (`from === 0`),
 * or a point's whole column (`from` 1..24). Waits for the move hints to appear.
 */
export async function clickSource(page, from) {
  if (from === 0) {
    // The bar's click target is the checker the page itself marked selectable:
    // `applySelectable()` gives exactly the topmost legal source checker the
    // `.selectable` class AND the onclick that calls selectSource(0). DOM order
    // is NOT that order: `applyLocalMove()` re-packs its per-checker element
    // array with splice (element identity moves in the array while the DOM
    // children keep creation order), so `.last()` by DOM can land on an inert
    // checker whose onclick is null. Wait for the marker instead.
    const bar = page
      .locator('[data-testid="checker"][data-color="white"][data-loc="bar"].selectable')
      .last();
    await bar.waitFor({ state: "visible", timeout: 3000 });
    await clickCentre(page, bar);
  } else {
    const column = page.locator(`[data-testid="point"][data-point="${from}"]`);
    await column.waitFor({ state: "visible", timeout: 3000 });
    await clickCentre(page, column);
  }
  await page
    .locator('[data-testid="hint"]')
    .first()
    .waitFor({ state: "visible", timeout: 3000 });
}

/**
 * Play the first move hint for the selected source. ONE click, nothing else:
 * the hint carries the destination, so a second click on the destination column
 * would re-fire a stale `doMove` and play a second move (a double roll, or two
 * checkers on `from`). Callers that need the destination path use
 * `clickDestColumn` explicitly — never both as one gesture.
 */
export async function clickHintFirst(page) {
  const hint = page.getByTestId("hint").first();
  await hint.waitFor({ state: "visible", timeout: 3000 });
  await clickCentre(page, hint);
}

/**
 * The destination half of a move, for the caller-driven fallback when the hint
 * path did not land: the off tray for `to === 25`, else the column's upper
 * quarter (a click on the centre can land on a checker and turn into a
 * source-select). ONE click, nothing else.
 */
export async function clickDestColumn(page, to) {
  if (to === 25) {
    const tray = page.locator('[data-testid="off-tray"]');
    await tray.waitFor({ state: "visible", timeout: 3000 });
    await clickCentre(page, tray);
    return;
  }

  const dest = page.locator(`[data-testid="point"][data-point="${to}"]`);
  const box = await dest.boundingBox();
  if (!box) {
    throw new Error(`runtime: point column ${to} was not measurable`);
  }
  await page.mouse.click(box.x + box.width / 2, box.y + box.height * 0.25);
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

// ── modals ──────────────────────────────────────────────────────────────────

/** Dismiss the open modal with its primary (last) button. */
export async function dismissModal(page) {
  await page
    .locator("#modalOverlay")
    .waitFor({ state: "visible", timeout: 8000 });
  const primary = page.locator("#modalBtns button").last();
  await primary.waitFor({ state: "visible", timeout: 8000 });
  await clickCentre(page, primary);
}

/** Accept the AI's double offer. */
export async function clickAcceptDouble(page) {
  const accept = page
    .locator("#modalBtns button")
    .filter({ hasText: "Accept" })
    .first();
  await accept.waitFor({ state: "visible", timeout: 10000 });
  await clickCentre(page, accept);
}

/** Start a new game from the win popup. */
export async function clickNewGameModal(page) {
  const btn = page
    .locator("#modalBtns button")
    .filter({ hasText: /^New Game$/ })
    .first();
  await btn.waitFor({ state: "visible", timeout: 8000 });
  await clickCentre(page, btn);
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
}
