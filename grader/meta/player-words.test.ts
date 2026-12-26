// WHAT A PLAYER SEES, IN A PLAYER'S WORDS (frontend/player-words.ts).
//
// The words a told line says through `{seen|…}` come from these functions. Each
// case pins one fact a line must not get wrong:
//
//   - a share is the nearest common fraction, never a raw percentage;
//   - the reach of run 1796119467's attempt-4 board (tips 184 px down a 732 px
//     board, the same up) reads "a quarter" each way and "half" empty;
//   - a row with no readable tip, or crossed rims, says nothing (the line's own
//     fallback is told instead);
//   - a `]` inside the words cannot end the marker early.
import { describe, expect, it } from "vitest";

import { listInWords, movedByItselfInWords, quotedAround, reachInBoardWords, seenMarker, shareInWords, standsInWords, thrownInWords } from "../frontend/player-words.ts";

describe("shareInWords", () => {
  it("names the nearest common fraction", () => {
    expect(shareInWords(0.251)).toBe("a quarter");
    expect(shareInWords(0.19)).toBe("a fifth");
    expect(shareInWords(0.496)).toBe("half");
    expect(shareInWords(0.13)).toBe("an eighth");
    expect(shareInWords(0.74)).toBe("three-quarters");
  });
});

describe("reachInBoardWords", () => {
  it("says run 1796119467's attempt-4 board in whole-board words", () => {
    const words = reachInBoardWords(
      { rim: 34, tips: [218, 218, 219, 218] },
      { rim: 766, tips: [582, 581, 582] },
    );
    expect(words).toBe(
      "the ones along the top reach only about a quarter of the way down the board and the ones along the " +
        "bottom about a quarter of the way up, so about half of the board's height is empty across the middle",
    );
  });

  it("tells each row its own reach", () => {
    // Top tips a tenth of the way down, bottom a fifth of the way up.
    const words = reachInBoardWords({ rim: 0, tips: [100] }, { rim: 1000, tips: [800] });
    expect(words).toContain("about a tenth of the way down the board");
    expect(words).toContain("about a fifth of the way up");
    expect(words).toContain("about two-thirds of the board's height is empty");
  });

  it("says nothing when a row has no readable tip or the rims are crossed", () => {
    expect(reachInBoardWords({ rim: 0, tips: [] }, { rim: 700, tips: [600] })).toBeNull();
    expect(reachInBoardWords({ rim: 700, tips: [650] }, { rim: 0, tips: [50] })).toBeNull();
  });
});

describe("seenMarker and listInWords", () => {
  it("joins names the way a player lists them", () => {
    expect(listInWords(["the Roll button"])).toBe("the Roll button");
    expect(listInWords(["A", "B"])).toBe("A and B");
    expect(listInWords(["A", "B", "C"])).toBe("A, B and C");
  });

  it("keeps the marker whole", () => {
    expect(seenMarker("the [left] half")).toBe("[seen: the [left) half]");
  });
});

describe("movedByItselfInWords", () => {
  const game = (points: Record<number, number>, more: object = {}) => {
    const all = new Array(26).fill(0);
    for (const [p, n] of Object.entries(points)) all[Number(p)] = n;
    return { points: all, bar: { white: 0 }, off: { white: 0 }, legalMoves: [{ from: 17, to: 12 }, { from: 3, to: 25 }, { from: 0, to: 20 }], ...more };
  };
  it("names the listed move a click played", () => {
    expect(movedByItselfInWords(12, game({ 17: 1, 12: 5 }), game({ 12: 6 }))).toBe("I clicked my piece on 12, and a piece went from 17 to 12");
    expect(movedByItselfInWords(5, game({ 3: 1, 5: 2 }), game({ 5: 2 }, { off: { white: 1 } }))).toBe("I clicked my piece on 5, and a piece went from 3 to the off tray");
    expect(movedByItselfInWords(5, game({ 5: 2 }, { bar: { white: 1 } }), game({ 5: 2, 20: 1 }))).toBe("I clicked my piece on 5, and a piece went from the bar to 20");
  });
  it("says nothing when nothing moved, or when it was no move of the player's", () => {
    expect(movedByItselfInWords(12, game({ 17: 1, 12: 5 }), game({ 17: 1, 12: 5 }))).toBeNull();
    // The computer hit two of the player's pieces after the turn went on.
    expect(movedByItselfInWords(2, game({ 2: 1, 8: 1 }), game({}, { bar: { white: 2 } }))).toBeNull();
    // The computer hit the piece on 17: it left 17, and it is on the bar.
    expect(movedByItselfInWords(12, game({ 17: 1, 12: 5 }), game({ 12: 5 }, { bar: { white: 1 } }))).toBeNull();
  });
});

describe("standsInWords", () => {
  it("says whose go it is and what the game waits for", () => {
    expect(standsInWords({ turn: "white", phase: "roll" })).toBe("it was waiting for me to roll");
    expect(standsInWords({ turn: "white", phase: "move", dice: [6, 5], remainingDice: [5] })).toBe("it was my turn, with a 5 still to play");
    expect(standsInWords({ turn: "white", phase: "move", dice: [6, 5], remainingDice: [] })).toBe("my roll was played, and the turn never went over to the computer");
    // A roll with a number nobody can play is over: the turn is what never moved on.
    expect(standsInWords({ turn: "white", phase: "move", dice: [6, 5], remainingDice: [5], turnOver: true })).toBe("my roll was played, and the turn never went over to the computer");
    expect(standsInWords({ turn: "black", phase: "roll", dice: [2, 1] })).toBe("it was the computer's turn, and it hadn't rolled");
    expect(standsInWords({ turn: "black", phase: "move", dice: [], remainingDice: [] })).toBe("it was the computer's turn, and it hadn't rolled");
    expect(standsInWords({ turn: "black", phase: "move", dice: [4, 2], remainingDice: [4, 2] })).toBe("it was the computer's turn, with a 4 and a 2 still to play");
    expect(standsInWords({ turn: "black", phase: "move", dice: [4, 2], remainingDice: [] })).toBe("the computer's roll was played, and its turn never ended");
    expect(standsInWords({ turn: "black", phase: "doubleOffered", doubleOfferedBy: "black" })).toBe("the computer's double was still waiting for my answer");
    expect(standsInWords({ turn: "white", phase: "doubleOffered", doubleOfferedBy: "white" })).toBe("my double was still waiting for the computer's answer");
  });
});

describe("quotedAround", () => {
  it("quotes the sentence with the wrong words in it, and no other", () => {
    expect(quotedAround("AI offers a double. Its chance is 78%. Accept or decline?", /%/)).toBe('it said "Its chance is 78%"');
  });
  it("cuts a long one down around the wrong words", () => {
    const said = quotedAround(`${"a ".repeat(200)}78% ${"b ".repeat(200)}`, /%/);
    expect(said).toContain("78%");
    expect(said.length).toBeLessThan(160);
  });
});

describe("thrownInWords", () => {
  const stack = "TypeError: Assignment to constant variable.\n    at HTMLButtonElement.<anonymous> (http://127.0.0.1:5100/app.js:579:11)";
  it("names the error and the line of the page's own code it came from", () => {
    expect(thrownInWords({ name: "TypeError", message: "Assignment to constant variable.", stack })).toBe(
      "TypeError: Assignment to constant variable. (app.js, line 579)",
    );
  });
  it("gives the error alone when nothing says where", () => {
    expect(thrownInWords({ name: "Error", message: "bad [state]" })).toBe("Error: bad [state)");
  });
  it("leaves out a request the check's own reload cut off", () => {
    expect(thrownInWords({ name: "TypeError", message: "Failed to fetch", stack: "" })).toBeNull();
    expect(thrownInWords({ name: "AbortError", message: "The user aborted a request." })).toBeNull();
  });
});
