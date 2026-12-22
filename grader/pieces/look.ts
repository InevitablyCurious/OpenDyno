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
// never why. `unmeasured` goes to the operator for the harness to decide whose
// fault it is.
// ─────────────────────────────────────────────────────────────────────────────

import type { Page } from "@playwright/test";

export interface Rect { x: number; y: number; w: number; h: number }

export interface Look {
  /** What is drawn, as far as the window shows it. */
  drawn: Rect;
  /** `drawn`, and every even frame line inside it: a player may or may not count the frame. */
  outlines: Rect[];
  /** Its box on the page. It says where to look and no more: a box may be far bigger than what it draws. */
  box: Rect;
  /** The colours it is painted in, inside its frame and without the parts that lie on it: the commonest first. */
  colours: { hex: string; share: number }[];
  /** The colours of the frame around it, or null where it has none to speak of. */
  frame: { hex: string; share: number }[] | null;
  /** The frame's thickness in px on each side, measured through the solid frame colour from the board's outer line.
   *  A side with no frame band reads 0; the whole field is null where the board has no frame to speak of (frame === null). */
  frameSides: { left: number; right: number; top: number; bottom: number } | null;
  /** The share of it that what is behind it shows through. */
  through: number;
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

/** Nothing can be measured from this look: the harness decides whose fault it is. */
export function unmeasured(owner: string, aspect: string, observed: string): never {
  throw new Error(`[unmeasured: ${owner}.${aspect}] ${observed}`);
}

const part = (tag: string): string => `[data-testid="${tag}"]`;

/** Parts of the game that belong on the board wherever the page keeps them: never "something over it". */
const ON_THE_BOARD = ["point", "bar", "off-tray", "checker", "checkerCount", "die", "dice", "hint", "cube"];
/** Of these, what moves about in a game: never looked at as a piece of the board, so one over its edge doesn't hide it. */
const MOVES = ON_THE_BOARD.slice(3).map((t) => `[data-testid="${t}"]`).join(",");

/** A rule of ours that wins from any of the page's own, `!important` ones too: the second name is on no page, but counts. */
export const rule = (selector: string, css: string, pseudo = ""): string => `:is(${selector},#no#no#no#no#no)${pseudo}{${css.replace(/;|$/g, "!important$&")}}`;
/** Nothing is on its way from one look to another. */
export const STILL = ["", "::before", "::after"].map((pseudo) => rule("*", "transition:none", pseudo)).join("");
/** Only these parts, on a plain colour. */
export const only = (selector: string, colour: string): string =>
  rule("html,body", `background:${colour}`) + ["::before", "::after"].map((pseudo) => rule("html,body", "visibility:hidden", pseudo)).join("") +
  rule(`body *:not(${selector}):not(${selector} *)`, "visibility:hidden");

/** Run `read` with extra style on the page, then take it off again. */
async function dressed<T>(page: Page, css: string, read: () => Promise<T>): Promise<T> {
  const tag = await page.addStyleTag({ content: STILL + css });
  try {
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    return await read();
  } finally {
    await tag.evaluate((el) => (el as Element).remove());
  }
}

const picture = async (page: Page): Promise<string> => (await page.screenshot()).toString("base64");

/** The part alone on a plain colour. `all`: with whatever moves about on it. */
function alone(page: Page, tag: string, colour: string, shown = true, bare = false, all = false): Promise<string> {
  const p = part(tag);
  const others = ON_THE_BOARD.filter((t) => t !== tag).map(part).join(",");
  return dressed(
    page,
    only(p, colour) + rule(p, shown ? "visibility:visible" : "visibility:visible;opacity:0") +
      (all ? "" : rule(`:is(${MOVES}),:is(${MOVES}) *`, "visibility:hidden")) +
      (bare ? rule(`${p} :is(${others}),${p} :is(${others}) *`, "visibility:hidden") : ""),
    () => picture(page),
  );
}

interface Pictures { bare: string; bare2: string; alone: string; alone2: string; without: string; page: string; hidden: string; page2: string }

/** Everything read from the pictures, on a blank page of its own (`desk`), so the game's page is left alone. */
function read(desk: Page, pictures: Pictures): Promise<Omit<Look, "cut" | "window" | "picture" | "box"> | null> {
  return desk.evaluate(async (pics: Pictures) => {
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

      // It is photographed on two plain colours, because a part may have nearly the colour of one: a pink bar has no
      // edge on pink. No colour is close to both.
      const green = new Uint8ClampedArray([0, 255, 0]);
      const painted = (i: number) => apart(A.d, i, none.d, i) > 16 || apart(A2.d, i, green, 0) > 16;
      /** The same on both: the part itself, with nothing of the plain colour coming through. */
      const solidAt = (i: number) => apart(A.d, i, A2.d, i) <= 4;

      // Where anything of it is drawn at all, its shadow too.
      let x0 = w, y0 = h, x1 = -1, y1 = -1;
      const inRow = new Int32Array(h), inColumn = new Int32Array(w);
      for (let y = 0; y < h; y += 1) {
        for (let x = 0; x < w; x += 1) {
          if (painted(4 * (y * w + x))) {
            if (x < x0) x0 = x;
            if (x > x1) x1 = x;
            if (y < y0) y0 = y;
            if (y > y1) y1 = y;
            inRow[y] += 1;
            inColumn[x] += 1;
          }
        }
      }
      if (x1 < 0) return null;
      // The rows and columns that run through the part itself, where most of its paint is: a word on it, or a
      // thing that sticks out, adds little paint and none of these.
      const through = (count: Int32Array) => {
        const painted = [...count.keys()].filter((i) => count[i] > 0).sort((a, b) => count[b] - count[a]);
        const half = painted.reduce((sum, i) => sum + count[i], 0) / 2;
        let sum = 0;
        const typical = count[painted.find((i) => (sum += count[i]) >= half)!];
        const all = painted.filter((i) => count[i] >= 0.5 * typical).sort((a, b) => a - b);
        return all.slice(Math.floor(all.length * 0.2), Math.max(1, Math.ceil(all.length * 0.8)));
      };
      const rows = through(inRow);
      let columns = through(inColumn);

      // Straight edges: places where the colour jumps along most of a line. Read across the
      // middle six tenths of them, so round corners and a shadow's ends don't blur them. Outside the
      // window counts as the plain colour, so a board against the very edge has an edge there.
      const JUMP = 24;
      function edges(vertical: boolean): number[] {
        const long = vertical ? w : h;
        const lines = vertical ? rows : columns;
        const at = (along: number, across: number) => 4 * (vertical ? across * w + along : along * w + across);
        const out: number[] = [];
        for (let p = 0; p <= long; p += 1) {
          let jumps = 0;
          for (const q of lines) {
            const i = at(Math.min(p, long - 1), q);
            // At the window's own edge only solid paint counts: a shadow that gets there isn't an edge.
            const step = p === 0 || p === long
              ? (solidAt(i) ? 255 : 0)
              : Math.max(apart(A.d, i, A.d, at(p - 1, q)), apart(A2.d, i, A2.d, at(p - 1, q)));
            if (step > JUMP) jumps += 1;
          }
          if (jumps >= 0.6 * lines.length) out.push(p);
        }
        return out;
      }

      // Its sides first, then its top and bottom read only between them: beside a thin part most columns are its
      // shadow. A direction with no straight edge falls back on how far its paint reaches, that direction alone.
      const ex = edges(true);
      const between = ex.length > 1 ? columns.filter((c) => c >= ex[0] && c < ex[ex.length - 1]) : [];
      if (between.length) columns = between;
      const ey = edges(false);
      const drawn = {
        x: ex.length > 1 ? ex[0] : x0, w: ex.length > 1 ? ex[ex.length - 1] - ex[0] : x1 - x0 + 1,
        y: ey.length > 1 ? ey[0] : y0, h: ey.length > 1 ? ey[ey.length - 1] - ey[0] : y1 - y0 + 1,
      };

      // A frame is as thick on every side, or nearly. A tray's edge or a bar's isn't.
      const outlines = [drawn];
      const right = drawn.x + drawn.w, bottom = drawn.y + drawn.h, reach = 0.12 * drawn.w;
      for (const l of ex) {
        const thick = l - drawn.x;
        if (thick < 2 || thick > reach) continue;
        const near = (list: number[], want: number) =>
          list.find((v) => Math.abs(v - want) <= Math.max(3, 0.3 * thick));
        const sides = [near(ex, right - thick), near(ey, drawn.y + thick), near(ey, bottom - thick)];
        // One side may be hidden: an off tray in the frame's own wood runs into it.
        if (sides.filter((v) => v === undefined).length > 1) continue;
        const [r, t, b] = [sides[0] ?? right - thick, sides[1] ?? drawn.y + thick, sides[2] ?? bottom - thick];
        outlines.push({ x: l, y: t, w: r - l, h: b - t });
      }

      // Its colours, read inside the innermost frame line and a little in from it, where no edge is blended.
      const B = await load(pics.bare), B2 = await load(pics.bare2);
      // The innermost line that still holds most of it: two lines close together on a bar are a seam, not its frame.
      const inner = [...outlines].reverse().find((o) => o.w * o.h >= 0.4 * drawn.w * drawn.h) ?? drawn;
      const named = (tally: Map<number, number>, of: number) => [...tally].sort((a, b) => b[1] - a[1]).slice(0, 40)
        .map(([c, n]) => ({ hex: `#${c.toString(16).padStart(6, "0").toUpperCase()}`, share: n / Math.max(1, of) }));
      // Between the outer line and the innermost one is the frame.
      const wood = new Map<number, number>();
      let planks = 0;
      if (inner !== drawn && inner.x - drawn.x >= 3) {
        for (let y = Math.max(0, Math.ceil(drawn.y + 1)); y < Math.min(h, bottom - 1); y += 1) for (let x = Math.max(0, Math.ceil(drawn.x + 1)); x < Math.min(w, right - 1); x += 1) {
          if (x >= inner.x - 1 && x <= inner.x + inner.w && y >= inner.y - 1 && y <= inner.y + inner.h) continue;
          const i = 4 * (y * w + x);
          if (apart(B.d, i, none.d, i) <= 2 || apart(B.d, i, B2.d, i) > 4) continue;
          planks += 1;
          const c = (B.d[i] << 16) | (B.d[i + 1] << 8) | B.d[i + 2];
          wood.set(c, (wood.get(c) ?? 0) + 1);
        }
      }
      const frame = planks ? named(wood, planks) : null;
      // Each side's real thickness: the run of solid frame-coloured pixels in from the outer line, read along a
      // middle line (the bare picture has the bar and tray hidden, so the scan sees only frame then board).
      const frameSides = (() => {
        if (frame === null) return null;
        const woodColour = [...wood].sort((a, b) => b[1] - a[1])[0]?.[0];
        if (woodColour === undefined) return null;
        const ref = [(woodColour >> 16) & 255, (woodColour >> 8) & 255, woodColour & 255];
        // The same plank test the frame tally uses, plus a match to the frame's colour: the bare board behind the frame is solid too.
        const plank = (i: number) => apart(B.d, i, none.d, i) > 2 && apart(B.d, i, B2.d, i) <= 4;
        const same = (i: number) => Math.max(Math.abs(B.d[i] - ref[0]), Math.abs(B.d[i + 1] - ref[1]), Math.abs(B.d[i + 2] - ref[2])) <= 45;
        // The outer line is the last solid edge, so a translucent anti-aliasing halo can sit on it: skip leading
        // halo pixels (painted, yet showing the plain background through) before counting the solid frame run.
        const halo = (i: number) => apart(B.d, i, none.d, i) > 2 && apart(B.d, i, B2.d, i) > 4;
        const run = (x: number, y: number, dx: number, dy: number): number => {
          let n = 0, leading = true;
          for (let px = x, py = y; px >= 0 && py >= 0 && px < w && py < h; px += dx, py += dy) {
            const i = 4 * (py * w + px);
            if (leading && halo(i)) continue;
            leading = false;
            if (!plank(i) || !same(i)) break;
            n += 1;
          }
          return n;
        };
        const midX = Math.floor(drawn.x + drawn.w / 2), midY = Math.floor(drawn.y + drawn.h / 2);
        return {
          left: run(drawn.x, midY, 1, 0),
          right: run(right - 1, midY, -1, 0),
          top: run(midX, drawn.y, 0, 1),
          bottom: run(midX, bottom - 1, 0, -1),
        };
      })();
      const tally = new Map<number, number>();
      let paint = 0, glass = 0;
      const inset = Math.min(3, 0.1 * inner.w);
      for (let y = Math.max(0, Math.ceil(inner.y + inset)); y < Math.min(h, inner.y + inner.h - inset); y += 1) {
        for (let x = Math.max(0, Math.ceil(inner.x + inset)); x < Math.min(w, inner.x + inner.w - inset); x += 1) {
          const i = 4 * (y * w + x);
          if (apart(B.d, i, none.d, i) <= 2) continue;
          paint += 1;
          // What comes through is the plain colour it was photographed on, which is nobody's: no colour to tell.
          if (apart(B.d, i, B2.d, i) > 4) { glass += 1; continue; }
          const c = (B.d[i] << 16) | (B.d[i + 1] << 8) | B.d[i + 2];
          tally.set(c, (tally.get(c) ?? 0) + 1);
        }
      }
      const colours = named(tally, paint);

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
              if (solidAt(i)) {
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
      return { drawn, outlines, colours, frame, frameSides, through: glass / Math.max(1, paint), seen, covered: solid ? over / solid : 0 } as const;
    }, pictures) as Promise<Omit<Look, "cut" | "window" | "picture" | "box"> | null>;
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

/** Look at a part of a page that has come to rest (`rest`). Null: nothing of it is drawn. */
export async function look(page: Page, desk: Page, tag: string): Promise<Look | null> {
  const p = part(tag);
  const loose = ON_THE_BOARD.filter((t) => t !== tag).map((t) => `${part(t)}:not(${p} *)`).join(",");
  const still = rule(`${loose},:is(${MOVES}),:is(${MOVES}) *`, "visibility:hidden");
  const pictures: Pictures = {
    alone: await alone(page, tag, "#ff00ff"),
    alone2: await alone(page, tag, "#00ff00"),
    without: await alone(page, tag, "#ff00ff", false),
    bare: await alone(page, tag, "#ff00ff", true, true),
    bare2: await alone(page, tag, "#00ff00", true, true),
    page: await dressed(page, still, () => picture(page)),
    hidden: await dressed(page, still + rule(p, "opacity:0"), () => picture(page)),
    page2: await dressed(page, still, () => picture(page)),
  };
  const found = await read(desk, pictures);
  if (!found) return null;
  const size = page.viewportSize()!;
  const b = (await page.locator(p).first().boundingBox())!;
  return { ...found, box: { x: b.x, y: b.y, w: b.width, h: b.height }, cut: await cutSides(page, tag, found.drawn), window: { w: size.width, h: size.height }, picture: pictures.alone };
}

/** The share of two pictures, or of one part of them, that looks different, 0..1. */
export function differs(desk: Page, a: string, b: string, where?: Rect): Promise<number> {
  return desk.evaluate(async ([one, two, r]) => {
    const load = async (src: string) => {
      const img = new Image();
      img.src = `data:image/png;base64,${src}`;
      await img.decode();
      const c = document.createElement("canvas");
      c.width = img.width;
      c.height = img.height;
      const g = c.getContext("2d", { willReadFrequently: true })!;
      g.drawImage(img, 0, 0);
      return r ? g.getImageData(r.x, r.y, r.w, r.h).data : g.getImageData(0, 0, c.width, c.height).data;
    };
    const [p, q] = [await load(one), await load(two)];
    if (p.length !== q.length) return 1;
    let n = 0;
    for (let i = 0; i < p.length; i += 4) {
      if (Math.max(Math.abs(p[i] - q[i]), Math.abs(p[i + 1] - q[i + 1]), Math.abs(p[i + 2] - q[i + 2])) > 16) n += 1;
    }
    return n / (p.length / 4);
  }, [a, b, where] as const);
}

/**
 * Wait until the board holds still, as a player does before judging it, and give its picture then.
 * A page draws some of its parts late, so a freshly opened one gets three seconds however still it looks: a look
 * taken before the bar arrived once told a perfect page that something lay over its board. Anything that ends by
 * itself is let finish; what never ends (a button that glows) isn't in this picture. Null: it never held still.
 */
export async function rest(page: Page, desk: Page, fresh: boolean): Promise<string | null> {
  const start = Date.now(), least = fresh ? 3_000 : 500;
  let last: string | null = null;
  while (Date.now() - start < 12_000) {
    await page.evaluate(() => Promise.race([
      Promise.allSettled(document.getAnimations()
        .filter((a) => a.effect?.getComputedTiming().endTime !== Infinity && a.playState === "running")
        .map((a) => a.finished)),
      new Promise((r) => setTimeout(r, 3_000)),
    ]).then(() => undefined));
    const now = await alone(page, "board", "#ff00ff", true, false, true);
    if (last && Date.now() - start >= least && (now === last || (await differs(desk, now, last)) < 0.002)) return now;
    last = now;
    await page.waitForTimeout(350);
  }
  return null;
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

/** The colours along the window's own edge, the board aside: the page itself, and the panel where it reaches that far. */
export async function pageColours(page: Page, desk: Page, board: Rect | null): Promise<{ hex: string; share: number }[]> {
  return desk.evaluate(async ([src, b]) => {
    const img = new Image();
    img.src = `data:image/png;base64,${src}`;
    await img.decode();
    const c = document.createElement("canvas");
    c.width = img.width;
    c.height = img.height;
    const g = c.getContext("2d", { willReadFrequently: true })!;
    g.drawImage(img, 0, 0);
    const { data } = g.getImageData(0, 0, c.width, c.height), tally = new Map<number, number>();
    let all = 0;
    for (let y = 0; y < c.height; y += 1) for (let x = 0; x < c.width; x += 1) {
      if (x >= 2 && y >= 2 && x < c.width - 2 && y < c.height - 2) continue;
      if (b && x > b.x - 2 && x < b.x + b.w + 2 && y > b.y - 2 && y < b.y + b.h + 2) continue;
      const i = 4 * (y * c.width + x), k = (data[i] << 16) | (data[i + 1] << 8) | data[i + 2];
      tally.set(k, (tally.get(k) ?? 0) + 1);
      all += 1;
    }
    return [...tally].sort((p, q) => q[1] - p[1]).slice(0, 12).map(([k, n]) => ({ hex: `#${k.toString(16).padStart(6, "0").toUpperCase()}`, share: n / Math.max(1, all) }));
  }, [await picture(page), board] as const);
}
