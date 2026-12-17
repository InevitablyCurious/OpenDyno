// ─────────────────────────────────────────────────────────────────────────────
// LOOK — how every piece check sees a part of the page.
//
// A part's box on the page is not what a player sees. On our own game the element
// tagged "board" is 1166×575 in a 1440×648 window; what is drawn is 805×576. So a
// part is read from pictures, and its box only says where to look.
//
// TWO QUESTIONS, TWO PAIRS OF PICTURES.
//   What is it?   The part ALONE, on a plain colour no page has, then the same
//                 without it. Nothing else on the page can get into this picture:
//                 no panel, no pattern behind it, no button that never stops
//                 glowing. Where it starts and ends is read here.
//   Is it seen?   The page as it is, then the same with the part see-through. What
//                 changed is what a player sees of it.
// A soft shadow isn't the part: an edge is a straight line where the colour jumps
// from one pixel to the next, and a shadow fades.
//
// THREE ANSWERS. `fail` is told to the model, so it says what was measured and
// never why. `unsure` goes to the operator and is never told.
// ─────────────────────────────────────────────────────────────────────────────

import { test as base, type Page } from "@playwright/test";

import { BASE_URL, startServer, stopServer, type ServerHandle } from "../lib/harness.ts";

// One game for each worker, not one for each check: seven starting at once made a good one
// miss its time to come up. A check that needs a position puts the game in it first.
export const test = base.extend<object, { game: ServerHandle }>({
  game: [
    async ({}, use) => {
      const handle = await startServer({ debug: true });
      await use(handle);
      await stopServer(handle);
    },
    { scope: "worker", auto: true },
  ],
  baseURL: [
    async ({ game }, use) => {
      void game;
      await use(BASE_URL);
    },
    { scope: "test" },
  ],
});

export interface Rect { x: number; y: number; w: number; h: number }

export interface Look {
  /** What is drawn, as far as the window shows it. */
  drawn: Rect;
  /** `drawn`, and every even frame line inside it: a player may or may not count the frame. */
  outlines: Rect[];
  /** How clearly it stands in the picture: "clear", "faint" or "none". */
  seen: "clear" | "faint" | "none";
  /** The share of it that something else lies over, 0..1. */
  covered: number;
  /** The sides where it goes on past what the window (or a clipping part) shows. */
  cut: string[];
  window: { w: number; h: number };
  /** The part alone, for comparing two looks at it (`changed`). */
  picture: string;
}

export const shape = (r: Rect): number => r.w / r.h;
export const percent = (n: number): string => `${Math.round(n * 100)}%`;

/**
 * A fault the model hears. The message carries its own markers, as every check's does: `[aspect: …]`,
 * `[needs: …]` for the checks whose fault this one may only follow from, `[seen: …]` for a player's words.
 */
export function fail(message: string): never {
  throw new Error(message);
}

/** We can't tell: for the operator, never for the model. */
export function unsure(measured: string): never {
  throw new Error(`[cannot-tell] ${measured}`);
}

const part = (tag: string): string => `[data-testid="${tag}"]`;

/** Parts of the game that belong on the board wherever the page keeps them: never "something over it". */
const ON_THE_BOARD = ["point", "bar", "off-tray", "checker", "checkerCount", "die", "dice", "hint", "cube"];

/** Run `read` with extra style on the page, then take it off again. */
async function dressed<T>(page: Page, css: string, read: () => Promise<T>): Promise<T> {
  const tag = await page.addStyleTag({ content: `*,*::before,*::after{transition:none!important}${css}` });
  try {
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    return await read();
  } finally {
    await tag.evaluate((el) => (el as Element).remove());
  }
}

const picture = async (page: Page): Promise<string> => (await page.screenshot()).toString("base64");

/** The part alone on a plain colour. */
function alone(page: Page, tag: string, colour: string, shown = true): Promise<string> {
  const p = part(tag);
  return dressed(
    page,
    `html,body{background:${colour}!important}` +
      `html::before,html::after,body::before,body::after,body *:not(${p}):not(${p} *){visibility:hidden!important}` +
      `${p}{visibility:visible!important${shown ? "" : ";opacity:0!important"}}`,
    () => picture(page),
  );
}

interface Pictures { alone: string; alone2: string; without: string; page: string; hidden: string; page2: string }

/** Everything read from the pictures. Runs in a blank page of its own, so the game's page is left alone. */
async function read(page: Page, pictures: Pictures): Promise<Omit<Look, "cut" | "window" | "picture"> | null> {
  const desk = await page.context().newPage();
  try {
    return await desk.evaluate(async (pics: Pictures) => {
      const load = async (src: string) => {
        const img = new Image();
        img.src = `data:image/png;base64,${src}`;
        await img.decode();
        const c = document.createElement("canvas");
        c.width = img.width;
        c.height = img.height;
        const g = c.getContext("2d", { willReadFrequently: true })!;
        g.drawImage(img, 0, 0);
        return { d: g.getImageData(0, 0, c.width, c.height).data, w: c.width, h: c.height };
      };
      const A = await load(pics.alone);
      const A2 = await load(pics.alone2);
      const none = await load(pics.without);
      const { w, h } = A;
      const apart = (p: Uint8ClampedArray, i: number, q: Uint8ClampedArray, j: number) =>
        Math.max(Math.abs(p[i] - q[j]), Math.abs(p[i + 1] - q[j + 1]), Math.abs(p[i + 2] - q[j + 2]));

      // Where anything of it is drawn at all, its shadow too.
      let x0 = w, y0 = h, x1 = -1, y1 = -1;
      for (let y = 0; y < h; y += 1) {
        for (let x = 0; x < w; x += 1) {
          if (apart(A.d, 4 * (y * w + x), none.d, 4 * (y * w + x)) > 16) {
            if (x < x0) x0 = x;
            if (x > x1) x1 = x;
            if (y < y0) y0 = y;
            if (y > y1) y1 = y;
          }
        }
      }
      if (x1 < 0) return null;

      // Straight edges: places where the colour jumps along most of a line. Read across the
      // middle six tenths, so round corners and a shadow's ends don't blur them. Outside the
      // window counts as the plain colour, so a board against the very edge has an edge there.
      const JUMP = 24;
      const edges = (vertical: boolean): number[] => {
        const long = vertical ? w : h;
        const [a, b] = vertical ? [y0, y1] : [x0, x1];
        const from = Math.round(a + (b - a) * 0.2), to = Math.round(a + (b - a) * 0.8);
        const at = (along: number, across: number) => 4 * (vertical ? across * w + along : along * w + across);
        const out: number[] = [];
        for (let p = 0; p <= long; p += 1) {
          let jumps = 0;
          for (let q = from; q <= to; q += 1) {
            const i = at(Math.min(p, long - 1), q);
            // At the window's own edge only solid paint counts: a shadow that gets there isn't an edge.
            const step = p === 0 || p === long
              ? (apart(A.d, i, A2.d, i) <= 4 ? apart(A.d, i, none.d, i) : 0)
              : apart(A.d, i, A.d, at(p - 1, q));
            if (step > JUMP) jumps += 1;
          }
          if (jumps >= 0.6 * (to - from + 1)) out.push(p);
        }
        return out;
      };
      const ex = edges(true), ey = edges(false);
      const drawn = ex.length > 1 && ey.length > 1
        ? { x: ex[0], y: ey[0], w: ex[ex.length - 1] - ex[0], h: ey[ey.length - 1] - ey[0] }
        : { x: x0, y: y0, w: x1 - x0 + 1, h: y1 - y0 + 1 };

      // A frame is as thick on every side, or nearly. A tray's edge or a bar's isn't.
      const outlines = [drawn];
      const right = drawn.x + drawn.w, bottom = drawn.y + drawn.h, reach = 0.12 * drawn.w;
      for (const l of ex) {
        const thick = l - drawn.x;
        if (thick < 2 || thick > reach) continue;
        const near = (list: number[], want: number) =>
          list.find((v) => Math.abs(v - want) <= Math.max(3, 0.3 * thick));
        const r = near(ex, right - thick), t = near(ey, drawn.y + thick), b = near(ey, bottom - thick);
        if (r !== undefined && t !== undefined && b !== undefined) outlines.push({ x: l, y: t, w: r - l, h: b - t });
      }

      // Seen: what hiding it changes on the real page, where the page holds still by itself.
      const P = await load(pics.page), H = await load(pics.hidden), P2 = await load(pics.page2);
      const CELL = 24;
      let cells = 0, clear = 0, faint = 0, solid = 0, over = 0;
      const side = [0, 0, 0, 0], sideOf = [0, 0, 0, 0];
      for (let cy = drawn.y; cy < bottom; cy += CELL) {
        for (let cx = drawn.x; cx < right; cx += CELL) {
          let strong = 0, weak = 0, opaque = 0, hides = 0, n = 0;
          for (let y = cy; y < Math.min(bottom, cy + CELL); y += 2) {
            for (let x = cx; x < Math.min(right, cx + CELL); x += 2) {
              const i = 4 * (y * w + x);
              n += 1;
              if (apart(P.d, i, P2.d, i) > 4) continue;
              const change = apart(P.d, i, H.d, i);
              if (change > 12) strong += 1;
              else if (change > 4) weak += 1;
              // The same on two different plain colours: the part itself, not what's behind it.
              if (apart(A.d, i, A2.d, i) <= 4 && apart(A.d, i, none.d, i) > 16) {
                opaque += 1;
                if (apart(P.d, i, A.d, i) > 16) hides += 1;
              }
            }
          }
          cells += 1;
          const shows = strong >= 0.05 * n, shimmers = strong + weak >= 0.05 * n;
          if (shows) clear += 1;
          if (shimmers) faint += 1;
          if (opaque >= 0.5 * n) {
            solid += 1;
            if (hides >= 0.6 * opaque) over += 1;
          }
          const edge = [cx === drawn.x, cy === drawn.y, cx + CELL >= right, cy + CELL >= bottom];
          edge.forEach((on, k) => {
            if (!on) return;
            sideOf[k] += 1;
            if (shows) side[k] += 1;
          });
        }
      }
      // A board in the page's own colour is seen by its frame: three sides are enough to see it.
      const framed = side.filter((n, k) => n >= 0.6 * sideOf[k]).length >= 3;
      const seen = clear >= 0.5 * cells || framed ? "clear" : faint >= 0.25 * cells ? "faint" : "none";
      return { drawn, outlines, seen, covered: solid ? over / solid : 0 } as const;
    }, pictures) as Omit<Look, "cut" | "window" | "picture"> | null;
  } finally {
    await desk.close();
  }
}

/** The sides where the part is drawn on past what shows: its own boxes say how far it goes. */
function cutSides(page: Page, tag: string, drawn: Rect): Promise<string[]> {
  return page.evaluate(([selector, d]) => {
    const el = document.querySelector(selector as string)!;
    const r = d as { x: number; y: number; w: number; h: number };
    const paints = (node: Element): boolean => {
      const ink = (s: CSSStyleDeclaration) =>
        !/^(transparent|rgba\(.*, 0\))$/.test(s.backgroundColor) || s.backgroundImage !== "none" ||
        ["Top", "Right", "Bottom", "Left"].some((k) => parseFloat(s.getPropertyValue(`border-${k.toLowerCase()}-width`)) > 0);
      const s = getComputedStyle(node);
      if (s.display === "none" || s.visibility === "hidden") return false;
      if (node instanceof SVGElement) return !(node instanceof SVGSVGElement) && s.fill !== "none";
      return ink(s) || ["IMG", "CANVAS"].includes(node.tagName) ||
        ["::before", "::after"].some((k) => { const p = getComputedStyle(node, k); return p.content !== "none" && ink(p); });
    };
    // The window, less whatever a clipping part around it takes away.
    const show = { l: 0, t: 0, r: innerWidth, b: innerHeight };
    for (let a = el.parentElement; a; a = a.parentElement) {
      const s = getComputedStyle(a), b = a.getBoundingClientRect();
      if (a === document.body || a === document.documentElement) continue;
      if (s.overflowX !== "visible") { show.l = Math.max(show.l, b.left); show.r = Math.min(show.r, b.right); }
      if (s.overflowY !== "visible") { show.t = Math.max(show.t, b.top); show.b = Math.min(show.b, b.bottom); }
    }
    const cut = new Set<string>();
    for (const node of [el, ...el.querySelectorAll("*")]) {
      const b = node.getBoundingClientRect();
      // Only what makes up the board itself: a small thing sticking out isn't its edge.
      if (b.width * b.height < 0.5 * r.w * r.h || !paints(node)) continue;
      if (b.left < show.l - 2) cut.add("left");
      if (b.top < show.t - 2) cut.add("top");
      if (b.right > show.r + 2) cut.add("right");
      if (b.bottom > show.b + 2) cut.add("bottom");
    }
    return ["top", "right", "bottom", "left"].filter((k) => cut.has(k));
  }, [part(tag), drawn] as const);
}

async function once(page: Page, tag: string): Promise<Look | null> {
  const p = part(tag);
  const loose = ON_THE_BOARD.map((t) => `${part(t)}:not(${p} *)`).join(",");
  const still = `${loose}{visibility:hidden!important}`;
  const pictures: Pictures = {
    alone: await alone(page, tag, "#ff00ff"),
    alone2: await alone(page, tag, "#00ff00"),
    without: await alone(page, tag, "#ff00ff", false),
    page: await dressed(page, still, () => picture(page)),
    hidden: await dressed(page, `${still}${p}{opacity:0!important}`, () => picture(page)),
    page2: await dressed(page, still, () => picture(page)),
  };
  const found = await read(page, pictures);
  if (!found) return null;
  const size = page.viewportSize()!;
  return { ...found, cut: await cutSides(page, tag, found.drawn), window: { w: size.width, h: size.height }, picture: pictures.alone };
}

/** The share of a part that looks different between two looks at it in the same window, 0..1. */
export async function changed(page: Page, a: Look, b: Look): Promise<number> {
  const desk = await page.context().newPage();
  try {
    return await desk.evaluate(async ([one, two, r]) => {
      const load = async (src: string) => {
        const img = new Image();
        img.src = `data:image/png;base64,${src}`;
        await img.decode();
        const c = document.createElement("canvas");
        c.width = img.width;
        c.height = img.height;
        const g = c.getContext("2d", { willReadFrequently: true })!;
        g.drawImage(img, 0, 0);
        return g.getImageData(r.x, r.y, r.w, r.h).data;
      };
      const [p, q] = [await load(one), await load(two)];
      let n = 0;
      for (let i = 0; i < p.length; i += 4) {
        if (Math.max(Math.abs(p[i] - q[i]), Math.abs(p[i + 1] - q[i + 1]), Math.abs(p[i + 2] - q[i + 2])) > 16) n += 1;
      }
      return n / (p.length / 4);
    }, [a.picture, b.picture, a.drawn] as const);
  } finally {
    await desk.close();
  }
}

/**
 * Look at a part once the page has come to rest, as a player does: the same part, in the same
 * place, two looks running. A page may draw late or fade in, so "nothing there" is only believed
 * after PATIENCE. Null: nothing of it is drawn.
 */
export async function look(page: Page, tag: string): Promise<Look | null> {
  const PATIENCE_MS = 8_000;
  const until = Date.now() + PATIENCE_MS;
  const same = (a: Look, b: Look) =>
    a.seen === b.seen && (["x", "y", "w", "h"] as const).every((k) => Math.abs(a.drawn[k] - b.drawn[k]) <= 1);
  let last: Look | null = null;
  for (;;) {
    // Anything that ends by itself is let finish first; what never ends isn't waited for.
    await page.evaluate(() => Promise.race([
      Promise.allSettled(document.getAnimations()
        .filter((a) => a.effect?.getComputedTiming().endTime !== Infinity && a.playState === "running")
        .map((a) => a.finished)),
      new Promise((r) => setTimeout(r, 3_000)),
    ]).then(() => undefined));
    const now = await once(page, tag);
    if (now && last && same(now, last) && now.seen !== "none") return now;
    if (Date.now() > until) {
      if (now && last && !same(now, last)) unsure(`the part tagged "${tag}" kept moving for ${PATIENCE_MS / 1000} s`);
      return now;
    }
    last = now;
    await page.waitForTimeout(300);
  }
}

/** What a player would have to scroll to see all of it: "down", "sideways" or nothing. */
export function scrolls(page: Page, tag: string): Promise<string[]> {
  return page.evaluate((selector) => {
    const found = new Set<string>();
    const el = document.querySelector(selector);
    const moves = (o: string) => !["hidden", "clip"].includes(o);
    const root = document.documentElement, rs = getComputedStyle(root), bs = getComputedStyle(document.body);
    // The body's own overflow speaks for the window unless the root sets one.
    const winX = rs.overflowX !== "visible" ? rs.overflowX : bs.overflowX;
    const winY = rs.overflowY !== "visible" ? rs.overflowY : bs.overflowY;
    if (root.scrollHeight > innerHeight + 1 && moves(winY)) found.add("down");
    if (root.scrollWidth > innerWidth + 1 && moves(winX)) found.add("sideways");
    for (let a = el?.parentElement; a && a !== document.body; a = a.parentElement) {
      const s = getComputedStyle(a);
      if (a.scrollHeight > a.clientHeight + 1 && ["auto", "scroll"].includes(s.overflowY)) found.add("down");
      if (a.scrollWidth > a.clientWidth + 1 && ["auto", "scroll"].includes(s.overflowX)) found.add("sideways");
    }
    return [...found];
  }, part(tag));
}
