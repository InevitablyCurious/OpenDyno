// The 24 points of the board (each.ts tells them apart).

import type { Page } from "@playwright/test";

import { lookAtEach, type Each } from "./each.ts";

export interface PointSeen extends Each {
  /** Its data-point, as written on the page. */
  number: string;
}

export async function lookAtPoints(page: Page, desk: Page): Promise<PointSeen[]> {
  const all = await lookAtEach(page, desk, "point", ["checker", "checkerCount", "hint", "die", "dice", "cube"], true);
  return all.map((p) => ({ ...p, number: p.says.point ?? "" }));
}
