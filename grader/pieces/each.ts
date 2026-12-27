// ─────────────────────────────────────────────────────────────────────────────
// EACH — which of many like parts (the 24 points, the 30 checkers) painted which part of the page.
//
// For one picture every part is filled with a colour of its own, whatever it is painted in, so each pixel says whose it
// is: the part a player sees on top there. A part's shape is then its own paint, whatever its tag's box says, and a tag
// on an empty click column shows as a part that painted nothing.
// ─────────────────────────────────────────────────────────────────────────────

import type { Page } from "@playwright/test";

import { STILL, only, rule, type Rect } from "./look.ts";

export interface Each {
  /** What its tag says: its data- names and what they hold. */
  says: Record<string, string>;
  /** Its tagged element's box. */
  box: Rect;
  /** What it painted: where, how much, and how much of that box it fills. */
  drawn: Rect | null;
  paint: number;
  fill: number;
  /** How wide it is at ten heights from its top to its bottom. */
  widths: number[];
  /** Its colours and their shares of it: the commonest first. */
  colours: { hex: string; share: number }[];
  /** The share of it that what is behind it shows through. */
  through: number;
  /** The share of its solid paint that doesn't show on the page, because something lies over it. */
  covered: number;
  /** Its own style lets it show: what doesn't show of it then is covered, and not hidden. */
  meant: boolean;
  /** How much hiding it changes the page: the share of its paint a player can tell from what is behind it. */
  stands: number;
  /** Text in it or over it. */
  written: string;
}

async function shot(page: Page, css: string): Promise<string> {
  const tag = await page.addStyleTag({ content: STILL + css });
  try {
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    return (await page.screenshot()).toString("base64");
  } finally {
    await tag.evaluate((el) => (el as Element).remove());
  }
}

const tagged = (names: string[]): string => names.map((t) => `[data-testid="${t}"]`).join(",");

/**
 * Every part with this hidden name, in the page's order. `on`: what may stand on one in a game, and is no part of it.
 * `soft`: its softened edge counts, as at the tip of a triangle; without it neither that nor a shadow does.
 */
export async function lookAtEach(page: Page, desk: Page, name: string, on: string[], soft: boolean): Promise<Each[]> {
  const PART = tagged([name]), ON = tagged(on);
  const found = await page.evaluate(([part, name]) => {
    const all = [...document.querySelectorAll<HTMLElement>(part)];
    // As many steps in red, green and blue as it takes to give each part a colour, and the page black.
    const steps = Math.max(2, Math.ceil(Math.cbrt(all.length + 1))), level = (i: number) => Math.round((255 * i) / (steps - 1));
    const codes = all.map((_, i) => [(i + 1) % steps, Math.floor((i + 1) / steps) % steps, Math.floor((i + 1) / steps / steps)].map(level));
    // Two ways to fill a part: where it is solid, and wherever it paints at all, for one that is see-through.
    const fill = (id: string, c: number[], slope: number, from: number) => `<filter id="${id}" filterUnits="userSpaceOnUse" x="-4000" y="-4000" width="8000" height="8000" color-interpolation-filters="sRGB">` +
      `<feComponentTransfer in="SourceAlpha" result="a"><feFuncA type="linear" slope="${slope}" intercept="${from}"/></feComponentTransfer>` +
      `<feFlood flood-color="rgb(${c.join(",")})"/><feComposite in2="a" operator="in"/></filter>`;
    const paints = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    paints.id = "look-paints";
    paints.setAttribute("style", "position:absolute;width:0;height:0");
    paints.innerHTML = codes.map((c, i) => fill(`look-solid-${i + 1}`, c, 20, -18) + fill(`look-any-${i + 1}`, c, 50, -4)).join("");
    document.documentElement.append(paints);
    all.forEach((el, i) => el.setAttribute("data-look", String(i + 1)));
    // Every bit of text a player can see, with where it is, but for the words of the page's other named parts.
    const texts: { x: number; y: number; w: number; h: number; text: string }[] = [];
    const mine = (host: Element) => [name, "board", "playfield", "checkerLayer", "pointHints", undefined].includes(host.closest<HTMLElement>("[data-testid]")?.dataset.testid);
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      const host = n.parentElement, text = (n.textContent ?? "").trim();
      if (!host || !text || !mine(host) || !host.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
      const range = document.createRange();
      range.selectNodeContents(n);
      for (const b of range.getClientRects()) if (b.width > 1 && b.height > 1) texts.push({ x: b.x, y: b.y, w: b.width, h: b.height, text });
    }
    return {
      parts: all.map((el) => { const b = el.getBoundingClientRect(); return { says: { ...el.dataset } as Record<string, string>, box: { x: b.x, y: b.y, w: b.width, h: b.height }, meant: el.checkVisibility({ opacityProperty: true, visibilityProperty: true }) }; }),
      codes, near: 255 / (steps - 1) / 4, texts,
    };
  }, [PART, name] as const);
  const numbers = found.parts.map((_, i) => i + 1);
  try {
    if (!numbers.length) return [];
    const bare = ON ? rule(`${PART} :is(${ON}),${PART} :is(${ON}) *`, "visibility:hidden") : "";
    const alone = (colour: string) => only(PART, colour) + rule(PART, "visibility:visible") + bare;
    const coded = (how: string) => alone("#000000") + numbers.map((k) => rule(`[data-look="${k}"]`, `opacity:1;filter:url(#look-${how}-${k})`)).join("");
    const clear = ON ? rule(ON, "visibility:hidden") : "";
    const pictures = {
      pink: await shot(page, alone("#ff00ff")), green: await shot(page, alone("#00ff00")),
      solid: soft ? "" : await shot(page, coded("solid")), any: await shot(page, coded("any")),
      page: await shot(page, clear), without: await shot(page, clear + rule(PART, "opacity:0")),
    };
    const read = await desk.evaluate(async ({ pics, codes, near, texts }) => {
      const load = async (src: string) => {
        const img = new Image(); img.src = `data:image/png;base64,${src}`; await img.decode();
        const c = document.createElement("canvas"); c.width = img.width; c.height = img.height;
        const x = c.getContext("2d", { willReadFrequently: true })!; x.drawImage(img, 0, 0);
        return { d: x.getImageData(0, 0, c.width, c.height).data, w: c.width, h: c.height };
      };
      const A = await load(pics.pink), B = await load(pics.green), P = await load(pics.page), N = await load(pics.without);
      const { w, h } = A, count = codes.length;
      const apart = (p: Uint8ClampedArray, q: Uint8ClampedArray, i: number) => Math.max(Math.abs(p[i] - q[i]), Math.abs(p[i + 1] - q[i + 1]), Math.abs(p[i + 2] - q[i + 2]));
      /** Whose each pixel is, and how many each has: its main body, and any piece of it a tenth as big. The rest is nobody's, as a blended edge can look like a third one's colour. */
      const whose = async (src: string) => {
        const C = await load(src), owner = new Uint16Array(w * h), size = new Array<number>(count + 1).fill(0);
        const named = new Map<number, number>();
        for (let at = 0; at < w * h; at += 1) {
          const i = 4 * at, c = (C.d[i] << 16) | (C.d[i + 1] << 8) | C.d[i + 2];
          let k = named.get(c);
          if (k === undefined) {
            k = codes.findIndex((m) => Math.abs(m[0] - C.d[i]) <= near && Math.abs(m[1] - C.d[i + 1]) <= near && Math.abs(m[2] - C.d[i + 2]) <= near) + 1;
            named.set(c, k);
          }
          owner[at] = k;
        }
        const done = new Uint8Array(w * h), patches: number[][][] = Array.from({ length: count + 1 }, () => []);
        for (let from = 0; from < w * h; from += 1) {
          if (!owner[from] || done[from]) continue;
          const patch = [from], k = owner[from];
          done[from] = 1;
          for (let n = 0; n < patch.length; n += 1) {
            const x = patch[n] % w, y = (patch[n] - x) / w;
            for (let v = Math.max(0, y - 1); v <= Math.min(h - 1, y + 1); v += 1) for (let u = Math.max(0, x - 1); u <= Math.min(w - 1, x + 1); u += 1) {
              const next = v * w + u;
              if (!done[next] && owner[next] === k) { done[next] = 1; patch.push(next); }
            }
          }
          patches[k].push(patch);
        }
        patches.forEach((all, k) => {
          const most = Math.max(0, ...all.map((p) => p.length));
          for (const patch of all) {
            if (patch.length < 12 || patch.length < 0.1 * most) for (const p of patch) owner[p] = 0;
            else size[k] += patch.length;
          }
        });
        return { owner, size };
      };
      // A part that is solid nowhere, or hardly, is see-through: it is read from all it paints.
      const any = await whose(pics.any), solid = pics.solid ? await whose(pics.solid) : any;
      const glass = solid.size.map((n, k) => n < 0.1 * any.size[k]);
      const owner = solid.owner;
      for (let at = 0; at < w * h; at += 1) if (glass[any.owner[at]]) owner[at] = any.owner[at];
      const seen = Array.from({ length: count + 1 }, () => ({ n: 0, x0: w, y0: h, x1: -1, y1: -1, over: 0, stands: 0, through: 0, tally: new Map<number, number>(), left: new Map<number, number>(), right: new Map<number, number>() }));
      for (let y = 0; y < h; y += 1) for (let x = 0; x < w; x += 1) {
        const i = 4 * (y * w + x), k = owner[y * w + x];
        if (!k) continue;
        const s = seen[k];
        s.n += 1;
        if (x < s.x0) s.x0 = x; if (x > s.x1) s.x1 = x; if (y < s.y0) s.y0 = y; if (y > s.y1) s.y1 = y;
        if (!s.left.has(y)) s.left.set(y, x);
        s.right.set(y, x);
        if (apart(P.d, N.d, i) > 12) s.stands += 1;
        if (apart(A.d, B.d, i) > 4) { s.through += 1; continue; }
        if (apart(P.d, A.d, i) > 16) s.over += 1;
        const c = (A.d[i] << 16) | (A.d[i + 1] << 8) | A.d[i + 2];
        s.tally.set(c, (s.tally.get(c) ?? 0) + 1);
      }
      return seen.slice(1).map((s, at) => {
        const wide = s.x1 - s.x0 + 1, tall = s.y1 - s.y0 + 1, opaque = Math.max(1, s.n - s.through);
        const widths = s.n ? Array.from({ length: 10 }, (_, t) => {
          let sum = 0, rows = 0;
          for (let y = Math.floor(s.y0 + (t * tall) / 10); y < s.y0 + ((t + 1) * tall) / 10; y += 1) { rows += 1; if (s.left.has(y)) sum += s.right.get(y)! - s.left.get(y)! + 1; }
          return rows ? sum / rows : 0;
        }) : [];
        const written = texts.filter((t) => {
          let on = 0, of = 0;
          for (let y = Math.max(0, Math.round(t.y)); y < Math.min(h, t.y + t.h); y += 1) for (let x = Math.max(0, Math.round(t.x)); x < Math.min(w, t.x + t.w); x += 1) { of += 1; if (owner[y * w + x] === at + 1) on += 1; }
          return of > 0 && on >= 0.4 * of;
        }).map((t) => t.text);
        return {
          drawn: s.n ? { x: s.x0, y: s.y0, w: wide, h: tall } : null, paint: s.n, fill: s.n ? s.n / (wide * tall) : 0, widths,
          colours: [...s.tally].sort((a, b) => b[1] - a[1]).slice(0, 6).map(([c, n]) => ({ hex: `#${c.toString(16).padStart(6, "0").toUpperCase()}`, share: n / opaque })),
          through: s.n ? s.through / s.n : 0, covered: s.over / opaque, stands: s.n ? s.stands / s.n : 0, written: [...new Set(written)].join(" "),
        };
      });
    }, { pics: pictures, codes: found.codes, near: found.near, texts: found.texts });
    return found.parts.map((p, i) => ({ ...p, ...read[i] }));
  } finally {
    await page.evaluate(() => { document.getElementById("look-paints")?.remove(); document.querySelectorAll("[data-look]").forEach((el) => el.removeAttribute("data-look")); });
  }
}
