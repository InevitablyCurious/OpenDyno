// ─────────────────────────────────────────────────────────────────────────────
// GAMES — what the page shows of games we set up: three that are different in every number, one with tall stacks, and
// one with checkers on the bar and borne off.
//
// Each is set up through the spec's own debug route, and the page opened on it. Its own moves are held, so the
// computer doesn't play on while we read. What its parts say is compared with what the API says, never with what
// we sent.
// ─────────────────────────────────────────────────────────────────────────────

import type { Page } from "@playwright/test";

import { BASE_URL } from "../lib/harness.ts";
import { lookAtCheckers, type CheckerSeen } from "./checkers.ts";
import { lookAtEach, type Each } from "./each.ts";
import { rest } from "./look.ts";

/** The parts that say something about the game. */
export const SAYS = ["pipWhite", "pipBlack", "scoreWhite", "scoreBlack", "cubeVal", "cubeOwner", "turnIndicator", "message"];

/** This machine being slow, or a game that somebody else played on: ours, never told. The harness grades again. */
export const timedOut = (doubt: string | null): boolean => /^(there was no time left|the page was still changing after|the game moved on)/.test(doubt ?? "");

export interface GameSeen {
  api: { points: number[]; bar: Record<string, number>; off: Record<string, number>; pip: { white: number; black: number }; score: { white: number; black: number }; cube: { value: number; owner: string | null }; turn: string; message: string };
  says: Record<string, string | null>;
  /** The checkers and the counts on the tall stacks; absent before the piece that brings the checkers. */
  checkers?: CheckerSeen[];
  counts?: (Each & { words: string })[];
  /** Why this game can't be judged: it couldn't be set up, which is the server's to answer for. */
  doubt: string | null;
}

/** A board with these stacks: positive ours, negative the computer's, fifteen each. */
function board(stacks: Record<number, number>): number[] {
  const points = Array<number>(25).fill(0);
  for (const [n, count] of Object.entries(stacks)) points[Number(n)] = count;
  return points;
}

const still = { bar: { white: 0, black: 0 }, off: { white: 0, black: 0 }, phase: "roll", dice: [], remainingDice: [], winner: null, doubleOfferedBy: null, turnOver: false };
const GAMES = [
  { ...still, points: board({ 24: 2, 13: 4, 8: 3, 6: 6, 1: -2, 12: -5, 17: -3, 19: -5 }), turn: "white", cube: { value: 2, owner: "white" }, score: { white: 3, black: 5 }, message: "Your turn. Roll the dice." },
  { ...still, points: board({ 20: 2, 13: 3, 8: 4, 6: 6, 1: -1, 12: -6, 17: -3, 19: -5 }), turn: "black", cube: { value: 4, owner: "black" }, score: { white: 12, black: 7 }, message: "The computer is thinking." },
  { ...still, points: board({ 10: 2, 7: 3, 5: 4, 6: 6, 14: -1, 18: -6, 17: -3, 19: -5 }), turn: "white", cube: { value: 1, owner: null }, score: { white: 0, black: 11 }, message: "Back to you." },
  // Stacks of six, seven, eight and ten.
  { ...still, points: board({ 13: 2, 8: 6, 6: 7, 12: -1, 17: -4, 19: -10 }), turn: "white", cube: { value: 1, owner: null }, score: { white: 1, black: 2 }, message: "Your turn." },
  { ...still, points: board({ 4: 6, 5: 1, 13: 8, 20: -8, 21: -6, 12: -1 }), turn: "white", cube: { value: 1, owner: null }, score: { white: 1, black: 2 }, message: "Your turn." },
  // On the bar and borne off.
  { ...still, points: board({ 2: 3, 3: 4, 5: 4, 18: -3, 20: -3, 22: -3 }), bar: { white: 1, black: 2 }, off: { white: 3, black: 4 }, turn: "white", cube: { value: 1, owner: null }, score: { white: 1, black: 2 }, message: "Your turn." },
];
/** The games that show the numbers; the ones after them are only for their checkers. */
export const NUMBERS = 3, TALL = [3, 4], OFF_AND_BAR = 5;

async function read(page: Page): Promise<Record<string, string | null>> {
  const out: Record<string, string | null> = {};
  for (const name of SAYS) {
    const part = page.locator(`[data-testid="${name}"]`).first();
    if (!(await part.count())) { out[name] = null; continue; }
    out[name] = (await part.innerText({ timeout: 1_000 }).catch(() => "")).replace(/\s+/g, " ").trim();
  }
  return out;
}

export async function lookAtGames(open: () => Promise<Page>, desk: Page, checkers: boolean, until: number): Promise<GameSeen[]> {
  const seen: GameSeen[] = [];
  for (const game of checkers ? GAMES : GAMES.slice(0, NUMBERS)) {
    const none = { points: [], bar: {}, off: {}, pip: { white: 0, black: 0 }, score: { white: 0, black: 0 }, cube: { value: 0, owner: null }, turn: "", message: "" };
    if (Date.now() > until) { seen.push({ api: none, says: {}, doubt: "there was no time left to look at a game of ours" }); continue; }
    const answer = await fetch(`${BASE_URL}/api/debug/state`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(game) }).catch(() => null);
    const api = answer?.ok ? ((await fetch(`${BASE_URL}/api/state`, { method: "POST" }).then((r) => r.json()).catch(() => null)) as GameSeen["api"] | null) : null;
    if (!api?.pip || !api.score || !api.cube) { seen.push({ api: none, says: {}, doubt: "the server didn't take a game we set up" }); continue; }
    const page = await open();
    // Only reading the game goes through, whichever way the page asks for it: a roll or a move of its own waits for ever.
    await page.route("**/api/**", (route) => {
      const ask = route.request(), reads = ask.method() === "GET" || new URL(ask.url()).pathname.replace(/\/$/, "") === "/api/state";
      return reads ? route.continue() : new Promise<void>(() => undefined);
    });
    await page.goto("/");
    // Read till it says the same twice, and has had the time a page needs to fetch the game and draw it.
    const opened = Date.now();
    let says = await read(page), before = "";
    const words = () => JSON.stringify(says);
    while (Date.now() - opened < 8_000 && (Date.now() - opened < 3_000 || words() !== before)) {
      before = words();
      await page.waitForTimeout(500);
      says = await read(page);
    }
    const one: GameSeen = { api, says, doubt: null };
    if (checkers) {
      await rest(page, desk, false);
      one.checkers = await lookAtCheckers(page, desk);
      const words = await page.locator('[data-testid="checkerCount"]').allInnerTexts();
      one.counts = (await lookAtEach(page, desk, "checkerCount", [], true)).map((c, i) => ({ ...c, words: words[i] ?? "" }));
    }
    await page.context().close();
    // The page could only read. A game that isn't as it was set up was played on by somebody else, and
    // nothing the page shows of it can be held against it.
    const after = (await fetch(`${BASE_URL}/api/state`, { method: "POST" }).then((r) => r.json()).catch(() => null)) as GameSeen["api"] | null;
    const stands = (g: GameSeen["api"] | null) => JSON.stringify([g?.points, g?.bar, g?.off, g?.turn, g?.cube, g?.score]);
    if (stands(after) !== stands(api)) one.doubt = "the game moved on while we looked at it";
    seen.push(one);
  }
  return seen;
}
