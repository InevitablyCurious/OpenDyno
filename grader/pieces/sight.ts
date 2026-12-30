// ─────────────────────────────────────────────────────────────────────────────
// SIGHT — the page is looked at once, and every piece's checks read what was seen.
//
// Each check used to open the page and look for itself: 45 seconds for two pieces, and two checks could see two
// different moments of the same page. Now one pass opens the page in each window, lets it come to rest, and writes
// down what it saw; the checks only judge. The pass is kept on disk, because the runner starts a new process after
// every check that fails.
// ─────────────────────────────────────────────────────────────────────────────

import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { expect, test as base, type Browser, type BrowserContext, type Page } from "@playwright/test";

import { BASE_URL, PORT, startServer, stopServer } from "../lib/harness.ts";
import { lookAtCheckers, type CheckerSeen } from "./checkers.ts";
import { LIMITS, RANGE_PX } from "./limits.ts";
import { coloursAround, lookAtControls, namesBeside, type ControlSeen, type NamedBy } from "./controls.ts";
import { lookAtGames, type GameSeen } from "./games.ts";
import { differs, fail, look, pageColours, rest, scrolls, unmeasured, type Look } from "./look.ts";
import { lookAtPoints, type PointSeen } from "./points.ts";

export interface Size { width: number; height: number }

/** A player's two ordinary laptop screens, each opened afresh. */
export const SCREENS: Size[] = [{ width: 1280, height: 800 }, { width: 1440, height: 900 }];
/** One open page, its window made short, smaller, narrow and big, and then the first size again. */
export const CHANGED: Size[] = [[1440, 648], [1152, 720], [1000, 900], [2304, 1440]].map(([width, height]) => ({ width, height }));
export const size = (s: Size): string => `${s.width}×${s.height}`;

/** The hidden names each piece brings: the ones on the starter page first, then the parts that are looked at. */
export const STARTER = [
  "scoreWhite", "scoreBlack", "difficulty", "newGameBtn", "board", "playfield", "checkerLayer", "pointHints",
  "turnIndicator", "pipWhite", "pipBlack", "cube", "cubeVal", "cubeOwner", "dice", "rollBtn", "doubleBtn", "undoBtn",
  "endTurnBtn", "message", "modalOverlay", "modalTitle", "modalBody", "modalBtns",
];
const PARTS = [["board"], ["bar", "off-tray"], [], [], [], [], [], [], []];
/** The piece that brings the 24 points: they are looked at together (points.ts). */
const POINTS_FROM = 3;
/** The buttons and the difficulty box, and the piece that brings them (controls.ts). */
export const BUTTONS = ["rollBtn", "doubleBtn", "undoBtn", "endTurnBtn", "newGameBtn", "difficulty"];
const BUTTONS_FROM = 5;
/** The game info, and the piece that brings it (controls.ts, games.ts). */
export const INFO = ["pipWhite", "pipBlack", "scoreWhite", "scoreBlack", "cube", "turnIndicator"];
const INFO_FROM = 6;
/** The numbers that need a name beside them, and how far off it may stand. */
export const COUNTS = ["scoreWhite", "scoreBlack", "pipWhite", "pipBlack"];
const NAME_REACH = Number(LIMITS["P612.names"].n) + RANGE_PX;
/** Where the game's message is, is judged with the rest of the info; whether it shows isn't, as it may be empty. */
export const PLACED = [...INFO, "message"];
/** The piece that brings the checkers (checkers.ts, stacks.ts). */
const CHECKERS_FROM = 7;
/** What stands beside the board by now. */
const beside = (): string[] => [...(PIECE >= BUTTONS_FROM ? BUTTONS : []), ...(PIECE >= INFO_FROM ? PLACED : [])];
/** How far the board is built: the grade's scope says it (lib/pieces.mjs). A later part is never waited for. */
const PIECE = Math.min(PARTS.length, Number(process.env.BENCH_PIECE ?? PARTS.length));

/** The page in one window, at rest. `doubt`: why nothing can be measured from it. */
export interface Shot {
  parts: Record<string, Look | null>;
  /** The points, in the page's order; absent before the piece that brings them. */
  points?: PointSeen[];
  /** The checkers; absent before the piece that brings them. */
  checkers?: CheckerSeen[];
  /** The buttons and the game info that are on the page, by hidden name; absent before the piece that brings them. */
  controls?: Record<string, ControlSeen>;
  /** The words beside each score and pip count (controls.ts namesBeside). */
  names?: Record<string, NamedBy>;
  /** The page around the board, and the panel the buttons stand on: their colours, the commonest first. */
  page?: { hex: string; share: number }[];
  panel?: { hex: string; share: number }[];
  scrolls: string[];
  doubt: string | null;
}

export interface Sight {
  errors: string[];
  /** Where the checkers stand when a game starts, as the API has it. */
  start: { points: number[] } | null;
  names: Record<string, { tags: number; ids: number }>;
  /** Each screen, the page opened afresh. */
  screens: Record<string, Shot>;
  /** The last screen's page, its window changed. */
  changed: Record<string, Shot>;
  /** That page back at its first size, and how much of the board looks different there. */
  back: Shot;
  differs: number;
  /** Why the first screen's board never held still, or null when it did. */
  still: string | null;
  /** Three games of ours, each on a page of its own; none before the piece that shows them. */
  games: GameSeen[];
}

/** A page that won't come to rest is given up on in time for the rest to be said: seconds for the windows, then for the games. */
const WINDOWS_S = 100, GAMES_S = 130;

async function shoot(page: Page, desk: Page, fresh: boolean, until: number): Promise<Shot> {
  const opened = Date.now();
  for (let tries = 0; ; tries += 1) {
    if (Date.now() > until) return { parts: {}, scrolls: [], doubt: `the page was still changing after ${WINDOWS_S} s` };
    const before = await rest(page, desk, fresh && tries === 0);
    if (before === null) return { parts: {}, scrolls: [], doubt: "the board kept moving for 12 s" };
    const parts: Record<string, Look | null> = {};
    for (const tag of PARTS.slice(0, PIECE).flat()) {
      parts[tag] = (await page.locator(`[data-testid="${tag}"]`).count()) ? await look(page, desk, tag) : null;
    }
    const points = PIECE >= POINTS_FROM ? await lookAtPoints(page, desk) : undefined;
    const controls = beside().length ? await lookAtControls(page, desk, beside()) : undefined;
    const others = [...BUTTONS, ...PLACED.filter((n) => !COUNTS.includes(n))];
    const names = PIECE >= INFO_FROM ? await namesBeside(page, COUNTS, others, NAME_REACH) : undefined;
    // The cube's own words, asked apart: its number is no neighbour of the scores' and pips'. The name
    // stands beside the CUBE, as the spec says: run 1798317116 drew "Cube" 8 px from the cube's box with
    // the number in the middle of it, 76 px off, and was told three times that nothing named it.
    if (names) names.cube = (await namesBeside(page, [...COUNTS, "cube"], others.filter((n) => !n.startsWith("cube")), NAME_REACH)).cube ?? { words: "", away: [], parts: [] };
    const checkers = PIECE >= CHECKERS_FROM ? await lookAtCheckers(page, desk) : undefined;
    const boxes = controls && BUTTONS.flatMap((n) => (controls[n] ? [controls[n].box] : []));
    const panel = boxes?.length ? await coloursAround(page, desk, boxes) : undefined;
    const shot: Shot = { parts, points, checkers, controls, names, panel, page: await pageColours(page, desk, parts.board?.drawn ?? null), scrolls: await scrolls(page, "board"), doubt: null };
    // A part that came while we were looking, or that isn't there yet: look again, but not for ever.
    const after = await rest(page, desk, false);
    const held = after !== null && (after === before || (await differs(desk, after, before)) < 0.002);
    const missing = Object.values(parts).some((p) => p === null || p.seen === "none") || (points && points.filter((p) => p.drawn).length < 24) ||
      (controls && beside().some((n) => n !== "message" && !controls[n]?.drawn)) || (checkers && checkers.filter((c) => c.drawn).length < 30);
    const late = fresh && missing && Date.now() - opened < 9_000;
    if (held && !late) return shot;
    if (!held && tries >= 3) return { ...shot, doubt: "the board kept changing while we looked at it" };
  }
}

async function watch(browser: Browser): Promise<Sight> {
  const windows: BrowserContext[] = [];
  const open = async (viewport: Size) => {
    const context = await browser.newContext({ viewport, baseURL: BASE_URL });
    windows.push(context);
    return { page: await context.newPage(), desk: await context.newPage() };
  };
  const errors: string[] = [], began = Date.now(), until = began + WINDOWS_S * 1000;
  const listen = (page: Page) => {
    const first = (text: string) => text.split("\n")[0].slice(0, 200);
    page.on("console", (m) => { if (m.type() === "error") errors.push(`[aspect: console] ${first(m.text())}`); });
    page.on("pageerror", (e) => errors.push(`[aspect: page] ${first(e.message)}`));
  };
  const start = (await fetch(`${BASE_URL}/api/state`, { method: "POST" }).then((r) => r.json()).catch(() => null)) as { points?: number[] } | null;
  const sight: Sight = { errors, start: start?.points?.length ? { points: start.points } : null, names: {}, screens: {}, changed: {}, back: { parts: {}, scrolls: [], doubt: null }, differs: 0, still: null, games: [] };
  const last = SCREENS.length - 1;
  const pages: (Page | null)[] = new Array(SCREENS.length).fill(null);
  const desks: (Page | null)[] = new Array(SCREENS.length).fill(null);
  await Promise.all([
    ...SCREENS.map(async (screen, i) => {
      const { page, desk } = await open(screen);
      pages[i] = page; desks[i] = desk;
      listen(page);
      await page.goto("/");
      const shot = await shoot(page, desk, true, until);
      sight.screens[size(screen)] = shot;
      if (i !== last) {
        sight.names = await page.evaluate((all) => Object.fromEntries(all.map((n) => [n, {
          tags: document.querySelectorAll(`[data-testid="${n}"]`).length,
          ids: document.querySelectorAll(`[id="${n}"]`).length,
        }])), [...STARTER, ...PARTS.flat()]);
      }
    }),
    // The page's other address: it has to open there without an error too.
    (async () => {
      const { page } = await open(SCREENS[0]);
      listen(page);
      await page.goto(BASE_URL.replace("localhost", "127.0.0.1"));
      await page.waitForTimeout(3_000);
    })(),
  ]);
  // The board must hold still on the first look; if it never did, the later windows and games are skipped.
  sight.still = sight.screens[size(SCREENS[0])].doubt;
  if (!sight.still) {
    const page = pages[last]!, desk = desks[last]!;
    for (const now of CHANGED) {
      await page.setViewportSize(now);
      sight.changed[size(now)] = await shoot(page, desk, false, until);
    }
    await page.setViewportSize(SCREENS[last]);
    sight.back = await shoot(page, desk, false, until);
    const [was, is] = [sight.screens[size(SCREENS[last])].parts.board, sight.back.parts.board];
    sight.differs = was && is ? await differs(desk, was.picture, is.picture, was.drawn) : 1;
  }
  // Last, because they change the game the server holds; and with every window above closed. A page may
  // read the game again by itself, and one left open plays on whatever it finds: run 1798364976's took the
  // computer's turn in a game of ours, and three things were called broken that were right.
  if (PIECE >= INFO_FROM && !sight.still) {
    await Promise.all(windows.splice(0).map((context) => context.close()));
    const { page: desk } = await open(SCREENS[0]);
    sight.games = await lookAtGames(async () => (await open(SCREENS[0])).page, desk, PIECE >= CHECKERS_FROM, began + GAMES_S * 1000);
  }
  return sight;
}

const KEPT = path.join(os.tmpdir(), `bench-sight-${process.ppid}-${PORT}.json`);

/** One more thing wrong in the same look: told beside the finding the check ends on (`fail`). */
export function note(message: string): void {
  expect.soft(false, message).toBe(true);
}

export const test = base.extend<object, { sight: Sight }>({
  sight: [
    async ({ browser }, use) => {
      if (!fs.existsSync(KEPT)) {
        const game = await startServer({ debug: true });
        try {
          fs.writeFileSync(KEPT, JSON.stringify(await watch(browser)));
        } finally {
          await stopServer(game);
        }
      }
      await use(JSON.parse(fs.readFileSync(KEPT, "utf8")) as Sight);
    },
    { scope: "worker", timeout: 150_000 },
  ],
});

/** Judge the page on each screen. A plain fault on the second is told before a doubt on the first. */
export function onEachScreen(sight: Sight, judge: (shot: Shot, at: string) => void): void {
  const doubts: Error[] = [];
  for (const screen of SCREENS) {
    const at = size(screen), shot = sight.screens[at];
    try {
      if (shot.doubt) fail(`[needs: P112] the board never held still at ${at}: ${shot.doubt}`);
      judge(shot, at);
    } catch (e) {
      if (!String((e as Error).message).includes("[needs: P112]")) throw e;
      doubts.push(e as Error);
    }
  }
  if (doubts.length) throw doubts[0];
}
