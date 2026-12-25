// ONE CHECK, TWO FAULTS: BOTH ARE TOLD (lib/frontend.mjs frontendFailureMessages).
//
// A check may raise one finding and go on to another (expect.soft). The report keeps the second only when
// its own message says it was meant: an aspect, or the harness's marker for a step that failed. Run
// 1798223686's F99 named neither for its second, and "Undo was lit" was lost beside "Roll and Double weren't there".
import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { frontendFailureMessages } from "../lib/frontend.mjs";

const FRONTEND = path.resolve(import.meta.dirname, "../frontend");
const spec = (...messages: string[]) => ({ tests: [{ results: [{ status: "failed", errors: messages.map((message) => ({ message })) }] }] });

describe("a check's second finding", () => {
  it("is kept when it names an aspect or a failed step", () => {
    const first = "Error: [aspect: gone] Roll wasn't there";
    for (const second of ["Error: [aspect: lit] Undo was lit", "Error: ROLL DEAD: Roll was pressed and nothing came", "Error: CLICK MISSED: something lay over it"]) {
      expect(frontendFailureMessages(spec(first, second))).toEqual([first, second]);
    }
  });
  it("is dropped when it is only the runner's own noise", () => {
    const first = "Error: [aspect: noend] End Turn was not there";
    expect(frontendFailureMessages(spec(first, "Error: page.waitForResponse: Test ended.\n\n  12 | expect(x, \"[aspect: noend] y\")"))).toEqual([first]);
  });
  it("always names one: no assertion after the first soft finding goes without an aspect", () => {
    const nameless: string[] = [];
    let soft = 0;
    for (const file of fs.readdirSync(FRONTEND).filter((f) => f.endsWith(".spec.ts"))) {
      const source = fs.readFileSync(path.join(FRONTEND, file), "utf-8");
      for (const test of source.matchAll(/\ntest\("\[([A-Z0-9]+)\][\s\S]*?\n\}\);\n/g)) {
        const at = test[0].indexOf("expect.soft(");
        if (at < 0) continue;
        soft++;
        // The first finding is always kept, so it may go without one.
        for (const one of test[0].slice(test[0].indexOf(";\n", at) + 2).matchAll(/\bexpect(?:\.soft|\.poll)?\([\s\S]*?;\n/g)) {
          // The grader's own steps are told to nobody, and the last line of F33 can't fail after its soft one.
          if (!/\[aspect: |\[setup\]|four moves consumed the double/.test(one[0])) nameless.push(`${file} ${test[1]}: ${one[0].slice(0, 120)}`);
        }
      }
    }
    expect(soft).toBeGreaterThanOrEqual(4);
    expect(nameless).toEqual([]);
  });
});
