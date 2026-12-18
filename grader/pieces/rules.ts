// What the pieces' checks say in the same words.

import { fail, type Look } from "./look.ts";
import type { Shot, Sight } from "./sight.ts";

/** True whether the part is missing or its name is on something that draws nothing. */
export const nothing = (tag: string): string => `nothing on the page changed when the part tagged "${tag}" was hidden`;

/** The part, if any of it shows. */
export function seen(shot: Shot, tag: string): Look | null {
  const part = shot.parts[tag];
  return part && part.seen !== "none" ? part : null;
}

/** The same colour, to the two steps a browser may round by. */
export function sameColour(a: string, b: string): boolean {
  const rgb = (h: string) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  return rgb(a).every((v, i) => Math.abs(v - rgb(b)[i]) <= 2);
}

/**
 * What is wrong with a part's colour, or null. The spec gives each one exactly and flat, so nearly all of the part is
 * that colour (sameColour). A word on a part, or a seam, is let be.
 */
export function wrongColour(name: string, part: Pick<Look, "colours" | "through">, hex: string): string | null {
  if (part.through > 0.3) return `${name} is see-through`;
  const right = part.colours.filter((c) => sameColour(c.hex, hex)).reduce((sum, c) => sum + c.share, 0);
  if (right >= 0.85) return null;
  const most = part.colours[0];
  if (!most || sameColour(most.hex, hex)) return `only ${Math.round(right * 100)}% of ${name} is ${hex}`;
  return most.share >= 0.5 ? `${name} is ${most.hex}` : `${name} is many colours, ${most.hex} the most of them`;
}

/** Each name is on the page once: as its tag, and as its id too for the starter page's own parts (`ids`). */
export function namedOnce(sight: Sight, names: string[], ids: boolean): void {
  const named = (of: "tags" | "ids", wrong: (n: number) => boolean) =>
    names.filter((n) => wrong(sight.names[n][of])).map((n) => `"${n}"`).join(", ");
  const untagged = named("tags", (n) => n === 0), twice = named("tags", (n) => n > 1);
  if (untagged) fail(`[aspect: missing] tagged ${untagged}`);
  if (twice) fail(`[aspect: twice] tagged ${twice}`);
  if (!ids) return;
  const noId = named("ids", (n) => n === 0), idTwice = named("ids", (n) => n > 1);
  if (noId) fail(`[aspect: missing] with the id ${noId}`);
  if (idTwice) fail(`[aspect: twice] with the id ${idTwice}`);
}
