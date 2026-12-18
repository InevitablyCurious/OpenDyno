// The checkers (each.ts tells them apart).

import type { Page } from "@playwright/test";

import { lookAtEach, type Each } from "./each.ts";

export interface CheckerSeen extends Each {
  color: string;
  /** Its data-loc: a point's number, "bar" or "off". */
  loc: string;
}

export async function lookAtCheckers(page: Page, desk: Page): Promise<CheckerSeen[]> {
  const all = await lookAtEach(page, desk, "checker", ["checkerCount", "hint", "die", "dice", "cube"], false);
  return all.map((c) => ({ ...c, color: c.says.color ?? "", loc: c.says.loc ?? "" }));
}
