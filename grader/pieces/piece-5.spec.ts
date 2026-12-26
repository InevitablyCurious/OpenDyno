// Piece 5: the buttons and the difficulty box.
// What each check is for, and where its lines lie: checks.json. How they are looked at: controls.ts.

import type { ControlSeen } from "./controls.ts";
import { fail, type Rect } from "./look.ts";
import { right } from "./layout.ts";
import { EXACT_PX, RANGE_PX, FRAME_PX, LIMITS } from "./limits.ts";
import { nothing, sameColour, seen } from "./rules.ts";
import { BUTTONS, CHANGED, note, onEachScreen, size, test, type Shot } from "./sight.ts";

/** The buttons' names, as a player reads them, and the difficulty box beside them. */
const LABEL: Record<string, string> = { rollBtn: "Roll", doubleBtn: "Double", undoBtn: "Undo", endTurnBtn: "End Turn", newGameBtn: "New Game" };
const called = (name: string): string => (LABEL[name] ? `the ${LABEL[name]} button` : "the difficulty box");
/** Each one's own line. Written out in full, so the tests that read this file find them. */
const ASPECT: Record<string, string> = {
  rollBtn: "[aspect: roll]", doubleBtn: "[aspect: double]", undoBtn: "[aspect: undo]",
  endTurnBtn: "[aspect: endturn]", newGameBtn: "[aspect: newgame]", difficulty: "[aspect: difficulty]",
};

type Named = ControlSeen & { name: string };
/** The controls on the page. One whose name isn't there is P102's to tell. */
const controls = (shot: Shot): Named[] => BUTTONS.flatMap((name) => (shot.controls?.[name] ? [{ ...shot.controls[name], name }] : []));
const buttons = (shot: Shot): Named[] => controls(shot).filter((c) => LABEL[c.name]);
/** How far two boxes lie into each other, across and down. */
const into = (a: Rect, b: Rect): number => Math.min(right(a) - b.x, right(b) - a.x, a.y + a.h - b.y, b.y + b.h - a.y);
/** Nothing of it shows, or no more than a speck. */
const hidden = (c: ControlSeen): boolean => !c.drawn || c.drawn.w < 4 || c.drawn.h < 4;

test("[P501] REQ-SHOWS — every button and the difficulty box show", ({ sight }) => {
  // Every one that doesn't show is told in the same look: a page that hid Undo and End Turn
  // heard of Undo alone, and of End Turn a round later (run 1798213932).
  onEachScreen(sight, (shot, at) => {
    const wrong = BUTTONS.flatMap((name) => {
      const c = shot.controls?.[name];
      if (!c) return [`${ASPECT[name]} [needs: P102] no element is tagged "${name}"`];
      if (hidden(c)) return [`${ASPECT[name]} at ${at} ${nothing(name)}`];
      if (c.covered > Number(LIMITS["P501.covered"].n)) return [`${ASPECT[name]} at ${at} something else lies over ${called(name)}`];
      return [];
    });
    wrong.slice(0, -1).forEach((w) => note(w));
    if (wrong.length) fail(wrong[wrong.length - 1]);
  });
});

test("[P502] REQ-PLACE — the buttons are inside the window and off the board", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const board = seen(shot, "board"), W = "[needs: P102 P103 P501]";
    const all = controls(shot), win = { w: Number(at.split("×")[0]), h: Number(at.split("×")[1]) };
    const past = all.find((c) => c.box.x < -1 || c.box.y < -1 || right(c.box) > win.w + 1 || c.box.y + c.box.h > win.h + 1);
    if (past) fail(`[aspect: cutoff] ${W} [seen: part of ${called(past.name)} is past it] at ${at} ${called(past.name)} reaches past the window`);
    const on = board && all.find((c) => into(c.box, board.drawn) > Number(LIMITS["P502.onboard"].n));
    if (on) fail(`[aspect: onboard] ${W} [seen: ${called(on.name)} is on it] at ${at} ${called(on.name)} lies on the board`);
  });
});

test("[P503] REQ-RIGHT — the buttons are on the board's right", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const board = seen(shot, "board"), W = "[needs: P102 P103 P104 P501 P502]";
    const off = board && controls(shot).find((c) => c.box.x < right(board.drawn) - 2);
    if (!off) return;
    const where = off.box.y >= board.drawn.y + board.drawn.h - 2 ? "under" : off.box.y + off.box.h <= board.drawn.y + 2 ? "above" : "left of";
    fail(`[aspect: side] ${W} [seen: ${called(off.name)}] at ${at} ${called(off.name)} is ${where} the board`);
  });
});

test("[P504] REQ-LABEL — the buttons read their names", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const plain = (s: string) => s.toLowerCase().replace(/[^a-z]/g, "");
    const wrong = buttons(shot).filter((c) => !plain(c.words).includes(plain(LABEL[c.name])));
    if (!wrong.length) return;
    const say = wrong.map((c) => `${called(c.name)} ${c.words ? `reads "${c.words.slice(0, 30)}"` : "has nothing written on it"}`).join(", ");
    fail(`[aspect: names] [needs: P102 P501] [seen: ${say}] ${say}`);
  });
});

test("[P505] REQ-FIT — the words fit on the buttons", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const tight = buttons(shot).find((c) => c.out.x > 2 || c.out.y > 2);
    if (tight) fail(`[aspect: squished] [needs: P102 P501 P506] [seen: ${called(tight.name)}'s words don't fit] at ${at} the words on ${called(tight.name)} stick out ${Math.round(Math.max(tight.out.x, tight.out.y))} px past it`);
  });
});

test("[P506] REQ-BIG — each button is at least 60 by 24 px", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const [minW, minH] = LIMITS["P506.small"].n as [number, number];
    const small = buttons(shot).find((c) => c.box.w < minW - RANGE_PX || c.box.h < minH - RANGE_PX);
    if (small) fail(`[aspect: small] [needs: P102 P501] at ${at} ${called(small.name)} is ${Math.floor(small.box.w)}×${Math.floor(small.box.h)} px`);
  });
});

test("[P507] REQ-SAME — the five buttons are the same size", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const all = buttons(shot);
    for (const [word, of] of [["wide", (c: Named) => c.box.w], ["tall", (c: Named) => c.box.h]] as const) {
      const by = [...all].sort((a, b) => of(a) - of(b)), small = by[0], big = by[by.length - 1];
      if (big && of(big) - of(small) > Number(LIMITS["P507.size"].n))
        fail(`[aspect: size] [needs: P102 P501 P506] at ${at} ${called(big.name)} is ${Math.round(of(big))} px ${word} and ${called(small.name)} ${Math.round(of(small))} px`);
    }
  });
});

test("[P508] REQ-APART — no two buttons lie over each other", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    const all = controls(shot);
    for (const [i, a] of all.entries()) for (const b of all.slice(i + 1)) {
      if (into(a.box, b.box) > Number(LIMITS["P508.overlap"].n)) fail(`[aspect: overlap] [needs: P102 P501] [seen: ${called(a.name)} and ${called(b.name)}] at ${at} ${called(a.name)} and ${called(b.name)} lie over each other`);
    }
  });
});

test("[P509] REQ-COLOUR — the buttons are the spec's colours, and others when they can't be used", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const W = "[needs: P102 P501 P502 P508]", CAN = ["#4AA3FF", "#05233F"], CANNOT = ["#2C3E52", "#5F7286"];
    for (const c of buttons(shot)) {
      // At the start of a game nothing can be doubled or undone and there is no turn to end. The rest are as the page has them.
      const shut = c.name === "doubleBtn" || c.name === "undoBtn" || c.name === "endTurnBtn" ? " at the start of a game, when it can't be used" : c.usable ? "" : ", and can't be used";
      const [face, ink] = shut || sameColour(c.face.hex, CANNOT[0]) ? CANNOT : CAN;
      if (!sameColour(c.face.hex, face)) fail(`[aspect: colour] ${W} ${called(c.name)} is ${c.face.share >= 0.3 ? c.face.hex : "many colours"}${shut}`);
      if (!sameColour(c.ink, ink)) fail(`[aspect: colour] ${W} the words on ${called(c.name)} are ${c.ink}${shut}`);
    }
  });
});

test("[P510] REQ-WINDOW — the buttons stay as the window changes", ({ sight }) => {
  if (sight.still) fail("[needs: P112] the board never held still");
  const W = "[needs: P102 P501 P502 P505]";
  for (const now of CHANGED) {
    const at = `with the window at ${size(now)}`, shot = sight.changed[size(now)];
    for (const c of controls(shot)) {
      const inside = c.box.x >= -1 && c.box.y >= -1 && right(c.box) <= now.width + 1 && c.box.y + c.box.h <= now.height + 1;
      if (c.somewhere && !inside) fail(`[aspect: cutoff] ${W} [seen: part of ${called(c.name)} is past it] ${at} ${called(c.name)} reaches past the window`);
      if (!c.somewhere || (inside && (hidden(c) || c.covered > Number(LIMITS["P510.covered"].n)))) fail(`[aspect: gone] ${W} [seen: ${called(c.name)} is gone] ${at} ${called(c.name)} doesn't show`);
      if (LABEL[c.name] && (c.out.x > 2 || c.out.y > 2)) fail(`[aspect: squashed] ${W} [seen: ${called(c.name)}'s words don't fit] ${at} the words on ${called(c.name)} don't fit on it`);
    }
  }
});

test("[P511] REQ-PANEL — the panel is the spec's colour", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const most = shot.panel?.[0];
    if (most && !sameColour(most.hex, "#1B2735")) fail(`[aspect: panel] [needs: P102 P501 P502 P503] the panel behind the buttons is ${most.share >= 0.3 ? most.hex : "many colours"}`);
  });
});
