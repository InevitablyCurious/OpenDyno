// ─────────────────────────────────────────────────────────────────────────────
// CONTROLS — the buttons and the game info beside the board.
//
// The page is photographed as it is, then once with each control hidden: what changed is what a player saw of it.
// All of them alone on a plain colour tell whether something else on the page lies over one.
// ─────────────────────────────────────────────────────────────────────────────

import type { Page } from "@playwright/test";

import { STILL, only, rule, type Rect } from "./look.ts";

export interface ControlSeen {
  /** Its element's box: what a player can press. */
  box: Rect;
  /** What hiding it changed in the window. Null: nothing. */
  drawn: Rect | null;
  /** The share of its own paint that something else lies over. */
  covered: number;
  /** The words on it, CSS ones too. */
  words: string;
  /** How many px its words stick out past it, across and down. */
  out: { x: number; y: number };
  /** The colour most of it is painted in on the page, with its share; and the colour of its words. */
  face: { hex: string; share: number };
  ink: string;
  /** The page lets a player use it. */
  usable: boolean;
  /** It is on the page somewhere, even where a player has to scroll. */
  somewhere: boolean;
}

/** Nothing that beats or blinks by itself counts as a change. */
const CALM = STILL + rule("*", "animation-play-state:paused;caret-color:transparent");

async function shot(page: Page, css: string): Promise<string> {
  const tag = await page.addStyleTag({ content: CALM + css });
  try {
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    return (await page.screenshot()).toString("base64");
  } finally {
    await tag.evaluate((el) => (el as Element).remove());
  }
}

/** The colours right around these boxes, the boxes and their shadows aside: the panel they stand on. */
export async function coloursAround(page: Page, desk: Page, boxes: Rect[]): Promise<{ hex: string; share: number }[]> {
  return desk.evaluate(async ([src, all]) => {
    const img = new Image(); img.src = `data:image/png;base64,${src}`; await img.decode();
    const c = document.createElement("canvas"); c.width = img.width; c.height = img.height;
    const g = c.getContext("2d", { willReadFrequently: true })!; g.drawImage(img, 0, 0);
    const { data } = g.getImageData(0, 0, c.width, c.height), tally = new Map<number, number>();
    const near = (x: number, y: number, by: number) => all.some((b) => x >= b.x - by && x < b.x + b.w + by && y >= b.y - by && y < b.y + b.h + by);
    let sum = 0;
    for (let y = 0; y < c.height; y += 1) for (let x = 0; x < c.width; x += 1) {
      if (!near(x, y, 4) || near(x, y, 1)) continue;
      const i = 4 * (y * c.width + x), k = (data[i] << 16) | (data[i + 1] << 8) | data[i + 2];
      tally.set(k, (tally.get(k) ?? 0) + 1); sum += 1;
    }
    return [...tally].sort((p, q) => q[1] - p[1]).slice(0, 6).map(([k, n]) => ({ hex: `#${k.toString(16).padStart(6, "0").toUpperCase()}`, share: n / Math.max(1, sum) }));
  }, [await shot(page, rule("*", "box-shadow:none")), boxes] as const);
}

export type Side = "above" | "below" | "left" | "right";

/**
 * The words that name a number: those within reach, and those of its own that stand too far, nearest
 * first. `parts` are the ones within reach apart, each with the side of the number it stands on.
 */
export interface NamedBy { words: string; away: { words: string; px: number }[]; parts: { words: string; side: Side }[] }

/**
 * The words that name each number: what stands in its own part of the page with none of
 * the other numbers in it, and what is nearer to it than to any of them. Within `reach`
 * px of it either way; further off they are kept apart, with how far, so a name that is
 * there is never told as missing. Another named part's words (a button's, the turn's, the
 * message's) are that part's own.
 */
export async function namesBeside(page: Page, numbers: string[], others: string[], reach: number): Promise<Record<string, NamedBy>> {
  return page.evaluate(([all, not, far]) => {
    const at = (n: string) => document.querySelector<HTMLElement>(`[data-testid="${n}"]`);
    const here = all.flatMap((n) => { const el = at(n); return el ? [{ n, el, box: el.getBoundingClientRect() }] : []; });
    const board = at("board"), taken = not.flatMap((n) => at(n) ?? []);
    const gap = (a: DOMRect, b: DOMRect) => Math.hypot(Math.max(0, a.left - b.right, b.left - a.right), Math.max(0, a.top - b.bottom, b.top - a.bottom));
    const texts: { words: string; el: Element; box: DOMRect }[] = [];
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      const el = n.parentElement!, words = (n.textContent ?? "").replace(/\s+/g, " ").trim();
      if (!/[a-z]/i.test(words) || el.closest("script,style,option,select,button") || !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
      const range = document.createRange(); range.selectNodeContents(n);
      texts.push({ words, el, box: range.getBoundingClientRect() });
    }
    // Names written by the stylesheet.
    for (const el of document.body.querySelectorAll<HTMLElement>("*")) for (const which of ["::before", "::after"]) {
      const c = getComputedStyle(el, which).content, words = /^(["']).*\1$/.test(c) ? c.slice(1, -1).trim() : "";
      if (/[a-z]/i.test(words) && el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) texts.push({ words, el, box: el.getBoundingClientRect() });
    }
    const free = texts.filter((t) => !board?.contains(t.el) && !taken.some((x) => x.contains(t.el)) && t.box.width > 0);
    return Object.fromEntries(here.map(({ n, el, box }) => {
      let own: Element = el;
      while (own.parentElement && own.parentElement !== document.body && !here.some((o) => o.n !== n && own.parentElement!.contains(o.el))) own = own.parentElement;
      const mine = free.flatMap((t) => {
        const px = gap(t.box, box);
        return (own !== el && own.contains(t.el)) || el.contains(t.el) || here.every((o) => gap(t.box, o.box) >= px) ? [{ words: t.words, px, box: t.box }] : [];
      });
      // The side is the number's: the cube's name may stand inside the cube, over its value.
      const num = (n === "cube" ? at("cubeVal")?.getBoundingClientRect() : null) ?? box;
      const side = (t: DOMRect) => {
        // A line of text is taller than its letters, so a quarter of the number's height may overlap.
        if (t.bottom <= num.top + num.height / 4) return "above" as const;
        if (t.top >= num.bottom - num.height / 4) return "below" as const;
        return t.left + t.width / 2 < num.left + num.width / 2 ? ("left" as const) : ("right" as const);
      };
      const near = mine.filter((t) => t.px <= far);
      const away = mine.filter((t) => t.px > far).sort((a, b) => a.px - b.px).slice(0, 6).map((t) => ({ words: t.words, px: Math.round(t.px) }));
      const parts = [...near].sort((a, b) => gap(a.box, num) - gap(b.box, num)).map((t) => ({ words: t.words, side: side(t.box) }));
      return [n, { words: near.map((t) => t.words).join(" "), away, parts }];
    }));
  }, [numbers, others, reach] as const);
}

/** The named controls that are on the page. One that isn't is left out: its name is another check's. */
export async function lookAtControls(page: Page, desk: Page, names: string[]): Promise<Record<string, ControlSeen>> {
  const found = await page.evaluate((all) => {
    const out: Record<string, { box: { x: number; y: number; w: number; h: number }; words: string; ink: string; out: { x: number; y: number }; usable: boolean; somewhere: boolean }> = {};
    for (const name of all) {
      const el = document.querySelector<HTMLElement>(`[data-testid="${name}"]`);
      if (!el) continue;
      const b = el.getBoundingClientRect();
      const css = (pseudo: string) => {
        const c = getComputedStyle(el, pseudo).content;
        return !c || c === "none" || c === "normal" ? "" : c.replace(/^(["'])(.*)\1$/, "$2");
      };
      const own = el instanceof HTMLInputElement ? el.value : el.innerText ?? el.textContent ?? "";
      // How far its words reach past it. A line of text is taller than its letters, so down only counts past a quarter of it.
      let x = 0, y = 0, speaks: Element = el;
      const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      for (let n = walk.nextNode(); n; n = walk.nextNode()) {
        if (!(n.textContent ?? "").trim() || n.parentElement!.closest("option") || !n.parentElement!.checkVisibility({ visibilityProperty: true })) continue;
        speaks = n.parentElement!;
        const range = document.createRange();
        range.selectNodeContents(n);
        for (const t of range.getClientRects()) {
          if (t.width < 1) continue;
          x = Math.max(x, b.left - t.left, t.right - b.right);
          y = Math.max(y, b.top - (t.top + t.height / 4), t.bottom - t.height / 4 - b.bottom);
        }
      }
      // An input's words are its value, not text of its own: what doesn't fit shows as how far it scrolls.
      if (el instanceof HTMLInputElement && el.value.trim()) x = Math.max(x, el.scrollWidth - el.clientWidth);
      const style = getComputedStyle(el);
      out[name] = {
        box: { x: b.x, y: b.y, w: b.width, h: b.height },
        words: [css("::before"), own, css("::after")].join(" ").replace(/\s+/g, " ").trim(),
        out: { x, y },
        ink: `#${(getComputedStyle(speaks).color.match(/[\d.]+/g) ?? []).slice(0, 3).map((v) => Math.round(Number(v)).toString(16).padStart(2, "0")).join("").toUpperCase()}`,
        usable: !el.matches(":disabled") && el.getAttribute("aria-disabled") !== "true" && !el.closest("[inert]") && style.pointerEvents !== "none",
        somewhere: el.checkVisibility({ opacityProperty: true, visibilityProperty: true }) && b.width > 1 && b.height > 1 &&
          b.right + scrollX > 0 && b.bottom + scrollY > 0 && b.left + scrollX < document.documentElement.scrollWidth && b.top + scrollY < document.documentElement.scrollHeight,
      };
    }
    return out;
  }, names);
  const here = Object.keys(found);
  if (!here.length) return {};
  const at = (n: string) => `[data-testid="${n}"]`;
  const set = `:is(${here.map(at).join(",")})`;
  // A checker over a button is the checkers' fault to tell (P708), never the button's.
  const loose = rule('[data-testid="checker"],[data-testid="checkerCount"],[data-testid="hint"]', "visibility:hidden");
  const pictures = {
    page: await shot(page, loose), again: "",
    pink: await shot(page, only(set, "#ff00ff") + rule(set, "visibility:visible")), green: await shot(page, only(set, "#00ff00") + rule(set, "visibility:visible")),
    without: [] as string[],
  };
  for (const n of here) pictures.without.push(await shot(page, loose + rule(at(n), "opacity:0")));
  pictures.again = await shot(page, loose);
  const read = await desk.evaluate(async ({ pics, boxes }) => {
    const load = async (src: string) => {
      const img = new Image(); img.src = `data:image/png;base64,${src}`; await img.decode();
      const c = document.createElement("canvas"); c.width = img.width; c.height = img.height;
      const g = c.getContext("2d", { willReadFrequently: true })!; g.drawImage(img, 0, 0);
      return { d: g.getImageData(0, 0, c.width, c.height).data, w: c.width, h: c.height };
    };
    const P = await load(pics.page), P2 = await load(pics.again), A = await load(pics.pink), B = await load(pics.green);
    const apart = (p: Uint8ClampedArray, q: Uint8ClampedArray, i: number) => Math.max(Math.abs(p[i] - q[i]), Math.abs(p[i + 1] - q[i + 1]), Math.abs(p[i + 2] - q[i + 2]));
    const { w, h } = P;
    const out = [];
    for (const [k, b] of boxes.entries()) {
      const N = await load(pics.without[k]);
      const left = Math.max(0, Math.floor(b.x)), top = Math.max(0, Math.floor(b.y)), right = Math.min(w, Math.ceil(b.x + b.w)), bottom = Math.min(h, Math.ceil(b.y + b.h));
      let x0 = w, y0 = h, x1 = -1, y1 = -1, solid = 0, over = 0;
      const tally = new Map<number, number>();
      let all = 0;
      for (let y = top; y < bottom; y += 1) for (let x = left; x < right; x += 1) {
        const i = 4 * (y * w + x);
        const c = (P.d[i] << 16) | (P.d[i + 1] << 8) | P.d[i + 2];
        tally.set(c, (tally.get(c) ?? 0) + 1);
        all += 1;
        if (apart(P.d, P2.d, i) <= 4 && apart(P.d, N.d, i) > 8) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
        // Its own paint: the same on both plain colours. Something lies over it where the page shows another colour.
        if (apart(A.d, B.d, i) <= 4) { solid += 1; if (apart(P.d, A.d, i) > 16) over += 1; }
      }
      const [most, n] = [...tally].reduce((a, c) => (c[1] > a[1] ? c : a), [0, 0]);
      out.push({ drawn: x1 < 0 ? null : { x: x0, y: y0, w: x1 - x0 + 1, h: y1 - y0 + 1 }, covered: solid ? over / solid : 0, face: { hex: `#${most.toString(16).padStart(6, "0").toUpperCase()}`, share: n / Math.max(1, all) } });
    }
    return out;
  }, { pics: pictures, boxes: here.map((n) => found[n].box) });
  return Object.fromEntries(here.map((n, i) => [n, { ...found[n], ...read[i] }]));
}
