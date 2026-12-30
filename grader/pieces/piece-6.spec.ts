// Piece 6: the game info.
// What each check is for, and where its lines lie: checks.json. How it is looked at: controls.ts and games.ts.

import type { ControlSeen } from "./controls.ts";
import { NUMBERS, timedOut, type GameSeen } from "./games.ts";
import { fail, unmeasured, type Rect } from "./look.ts";
import { right } from "./layout.ts";
import { EXACT_PX, RANGE_PX, FRAME_PX, LIMITS } from "./limits.ts";
import { nothing, sameColour, seen } from "./rules.ts";
import { CHANGED, INFO, note, onEachScreen, size, test, type Shot, type Sight } from "./sight.ts";

/** What a player calls each part. */
const CALLED: Record<string, string> = {
  pipWhite: "my pip count", pipBlack: "the computer's pip count", scoreWhite: "my score", scoreBlack: "the computer's score",
  cube: "the doubling cube", turnIndicator: "whose turn it is", message: "the game's messages",
};
/** Each one's own line. Written out in full, so the tests that read this file find them. */
const ASPECT: Record<string, string> = {
  pipWhite: "[aspect: pipwhite]", pipBlack: "[aspect: pipblack]", scoreWhite: "[aspect: score]", scoreBlack: "[aspect: score]",
  cube: "[aspect: cube]", turnIndicator: "[aspect: turn]",
};
type Named = ControlSeen & { name: string };
const parts = (shot: Shot): Named[] => INFO.flatMap((name) => (shot.controls?.[name] ? [{ ...shot.controls[name], name }] : []));
const placedMessage = (shot: Shot): Named[] => (shot.controls?.message?.drawn ? [{ ...shot.controls.message, name: "message" }] : []);
const into = (a: Rect, b: Rect): number => Math.min(right(a) - b.x, right(b) - a.x, a.y + a.h - b.y, b.y + b.h - a.y);
const hidden = (c: ControlSeen): boolean => !c.drawn || c.drawn.w < 3 || c.drawn.h < 3;

test("[P601] REQ-SHOWS — the pip counts, the score, the cube and whose turn it is show", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    for (const name of INFO) {
      const c = shot.controls?.[name];
      if (!c) fail(`${ASPECT[name]} [needs: P102] no element is tagged "${name}"`);
      if (hidden(c)) fail(`${ASPECT[name]} at ${at} ${nothing(name)}`);
      if (c.covered > Number(LIMITS["P601.covered"].n)) fail(`${ASPECT[name]} at ${at} something else lies over ${CALLED[name]}`);
    }
  });
});

test("[P602] REQ-PLACE — the game info is inside the window, off the board and on its right", ({ sight }) => {
  onEachScreen(sight, (shot, at) => {
    // The message too, where it shows: it may be empty at the start of a game.
    const board = seen(shot, "board"), W = "[needs: P102 P103 P104 P601]", all = [...parts(shot), ...placedMessage(shot)];
    const [w, h] = at.split("×").map(Number);
    const past = all.find((c) => c.box.x < -1 || c.box.y < -1 || right(c.box) > w + 1 || c.box.y + c.box.h > h + 1);
    if (past) fail(`[aspect: cutoff] ${W} [seen: part of ${CALLED[past.name]} is past it] at ${at} ${CALLED[past.name]} reaches past the window`);
    const on = board && all.find((c) => into(c.box, board.drawn) > Number(LIMITS["P602.onboard"].n));
    if (on) fail(`[aspect: onboard] ${W} [seen: ${CALLED[on.name]} is on it] at ${at} ${CALLED[on.name]} lies on the board`);
    // The score may stand over the board, as on a scoreboard.
    const off = board && all.find((c) => !c.name.startsWith("score") && c.box.x < right(board.drawn) - 2);
    if (off) fail(`[aspect: side] ${W} [seen: ${CALLED[off.name]}] at ${at} ${CALLED[off.name]} isn't on the board's right`);
  });
});

/** Judge what the page says of each game we set up. */
function onEachGame(sight: Sight, judge: (game: GameSeen) => void): void {
  if (sight.still) fail("[needs: P112] the board never held still, so no game was looked at");
  const games = sight.games.slice(0, NUMBERS);
  if (!games.length) fail("[needs: P611] no game was looked at");
  for (const game of games) {
    if (game.doubt) fail("[needs: P611] " + game.doubt);
    judge(game);
  }
}
const numbers = (text: string): number[] => (text.match(/\d+/g) ?? []).map(Number);
const reads = (g: GameSeen, name: string): string => (g.says[name] ? `reads "${g.says[name].slice(0, 60)}"` : "is empty");

test("[P603] REQ-PIPS — the pip counts on screen are the API's", ({ sight }) => {
  onEachGame(sight, (g) => {
    for (const [name, want] of [["pipWhite", g.api.pip.white], ["pipBlack", g.api.pip.black]] as const) {
      const is = numbers(g.says[name] ?? ""), whose = name === "pipWhite" ? "mine" : "the computer's";
      if (!is.length) fail(`[aspect: format] [needs: P102 P601] [seen: ${whose} ${reads(g, name)}] the part tagged "${name}" ${reads(g, name)}`);
      if (!is.includes(want)) fail(`[aspect: sync] [needs: P102 P601] [seen: ${whose} ${reads(g, name)} where the game counts ${want}] the part tagged "${name}" ${reads(g, name)} and the API says ${want}`);
    }
  });
});

test("[P604] REQ-SCORE — the score on screen is the API's", ({ sight }) => {
  onEachGame(sight, (g) => {
    for (const [name, want] of [["scoreWhite", g.api.score.white], ["scoreBlack", g.api.score.black]] as const) {
      if (!numbers(g.says[name] ?? "").includes(want)) fail(`[aspect: score] [needs: P102 P601] the part tagged "${name}" ${reads(g, name)} and the API says ${want}`);
    }
  });
});

test("[P605] REQ-CUBE — the cube's value on screen is the API's", ({ sight }) => {
  onEachGame(sight, (g) => {
    if (!numbers(g.says.cubeVal ?? "").includes(g.api.cube.value)) fail(`[aspect: value] [needs: P102 P601] the part tagged "cubeVal" ${reads(g, "cubeVal")} and the API says ${g.api.cube.value}`);
  });
});

/** What a part has to read in each game of ours; signs and capitals aside. */
function readsIn(sight: Sight, name: string, aspect: string, want: (g: GameSeen) => [string, string]): void {
  const plain = (s: string) => ` ${s.toLowerCase().replace(/[\u2019']/g, "").replace(/[^a-z]+/g, " ").trim()} `;
  onEachGame(sight, (g) => {
    const [words, when] = want(g);
    if (!plain(g.says[name] ?? "").includes(plain(words))) fail(`${aspect} [needs: P102 P601] the part tagged "${name}" ${reads(g, name)} ${when}`);
  });
}

test("[P606] REQ-OWNER — who owns the cube shows", ({ sight }) => {
  readsIn(sight, "cubeOwner", "[aspect: owner]", ({ api }) =>
    api.cube.owner === "white" ? ["Yours", "when white owns the cube"] : api.cube.owner === "black" ? ["Computer's", "when black owns the cube"] : ["Center", "when nobody owns the cube"]);
});

test("[P607] REQ-TURN — whose turn it is shows", ({ sight }) => {
  readsIn(sight, "turnIndicator", "[aspect: turn]", ({ api }) => (api.turn === "white" ? ["Your turn", "on white's turn"] : ["Computer's turn", "on black's turn"]));
});

test("[P608] REQ-MESSAGE — the game's message shows", ({ sight }) => {
  onEachGame(sight, (g) => {
    const plain = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
    if (g.api.message && !plain(g.says.message ?? "").includes(plain(g.api.message)))
      fail(`[aspect: message] [needs: P102] the part tagged "message" ${reads(g, "message")} and the API's message is "${g.api.message}"`);
  });
});

test("[P609] REQ-WINDOW — the game info stays as the window changes", ({ sight }) => {
  if (sight.still) fail("[needs: P112] the board never held still");
  const W = "[needs: P102 P601 P602]";
  for (const now of CHANGED) {
    const at = `with the window at ${size(now)}`, shot = sight.changed[size(now)];
    for (const c of parts(shot)) {
      const inside = c.box.x >= -1 && c.box.y >= -1 && right(c.box) <= now.width + 1 && c.box.y + c.box.h <= now.height + 1;
      if (c.somewhere && !inside) fail(`[aspect: cutoff] ${W} [seen: part of ${CALLED[c.name]} is past it] ${at} ${CALLED[c.name]} reaches past the window`);
      if (!c.somewhere || (inside && (hidden(c) || c.covered > Number(LIMITS["P609.covered"].n)))) fail(`[aspect: gone] ${W} [seen: ${CALLED[c.name]} is gone] ${at} ${CALLED[c.name]} doesn't show`);
    }
  }
});

test("[P610] REQ-TEXT — the panel's text is the spec's colour", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const off = parts(shot).find((c) => ["pipWhite", "pipBlack", "turnIndicator"].includes(c.name) && c.words && !sameColour(c.ink, "#E8EEF5"));
    if (off) fail(`[aspect: text] [needs: P102 P601] ${CALLED[off.name]} is written in ${off.ink}`);
  });
});

/** Whose a number is, and what it counts, in the words a page may use for them. */
const WHOSE = { White: /\b(you|your|yours|me|my|mine|white|player|human)\b/i, Black: /\b(computer|comp|ai|a\.i|black|opponent|cpu|bot|its|their)\b/i };
const WHAT = { score: /\b(scores?|points?|won|wins?)\b/i, pip: /\bpips?\b/i };
/** The cube, by any of its names. */
const CUBE = /\b(cube|doubling|doubler|stakes?)\b/i;

test("[P612] REQ-NAMES — each score and pip count has its name beside it", ({ sight }) => {
  onEachScreen(sight, (shot) => {
    const { cube, ...counts } = shot.names ?? {};
    const value = shot.controls?.cube;
    const W = "[needs: P102 P601 P602]";
    // A name that is there and too far off is told as that, with how far: never as missing.
    // Past 200 px it is no name of this number's any more, but a word somewhere on the page.
    const farCube = cube?.away.find((t) => t.px <= 200 && CUBE.test(t.words));
    const unnamed = !cube || !value || CUBE.test(cube.words) ? null : farCube
      ? `[aspect: cubefar] ${W} [seen: "${farCube.words.slice(0, 30)}" stands ${farCube.px} px from it] the cube's name stands ${farCube.px} px from the cube`
      : `[aspect: cubename] ${W} [seen: there's ${value.words ? `"${value.words.slice(0, 30)}"` : "a number"} on the right] nothing within reach of the cube says it is the cube: ${cube.words ? `"${cube.words.slice(0, 40)}"` : "no words at all"}`;
    const far: string[] = [];
    const missing = Object.entries(counts).flatMap(([name, { words, away }]) => {
      const kind = name.startsWith("pip") ? "pip" : "score", side = name.endsWith("White") ? "White" : "Black";
      const named = (all: string) => WHAT[kind].test(all) && WHOSE[side].test(all);
      if (named(words)) return [];
      const off = away.find((t) => t.px <= 200 && named(t.words));
      if (off) { far.push(`the name of ${CALLED[name]} stands ${off.px} px from it`); return []; }
      const what = WHAT[kind].test(words), whose = WHOSE[side].test(words);
      return [{ called: CALLED[name], fault: !words ? "none" : what ? "whose" : whose ? "what" : "both" }];
    });
    const distant = far.length ? `[aspect: namesfar] ${W} [seen: ${far.join(", ")}] ${far.join(", ")}` : null;
    const list = (all: string[]) => (all.length < 2 ? all.join("") : `${all.slice(0, -1).join(", ")} and ${all[all.length - 1]}`);
    if (!missing.length) {
      if (unnamed && distant) note(unnamed);
      if (distant || unnamed) return fail((distant ?? unnamed)!);
      // Every number has its name: which side of it each stands on, by the words that say whose it is.
      // Names under two numbers and over the next two read as the names of their neighbours (12-25).
      const stands = Object.entries(shot.names ?? {}).flatMap(([name, { parts: near }]) => {
        const says = name === "cube" ? CUBE : WHOSE[name.endsWith("White") ? "White" : "Black"];
        const at = near.find((p) => says.test(p.words))?.side;
        return at ? [{ called: name === "cube" ? "the cube" : CALLED[name]!, at }] : [];
      });
      const sides = [...new Set(stands.map((s) => s.at))];
      if (!sides.length || (sides.length === 1 && ["above", "left"].includes(sides[0]!))) return;
      const OF = { above: "above", below: "under", left: "to the left of", right: "to the right of" };
      const stand = sides.map((at) => {
        const all = stands.filter((s) => s.at === at).map((s) => s.called);
        return all.length > 1 ? `the names of ${list(all)} stand ${OF[at]} them` : `the name of ${all[0]} stands ${OF[at]} it`;
      }).join(", and ");
      return fail(`[aspect: side] ${W} [seen: ${stand}] ${stand}`);
    }
    for (const also of [unnamed, distant]) if (also) note(also);
    const SAYS: Record<string, [string, string]> = {
      none: ["has no name", "have no names"], whose: ["says what it is, not whose", "say what they are, not whose"],
      what: ["says whose it is, not what", "say whose they are, not what"], both: ["has words beside it that don't say what or whose it is", "have words beside them that don't say what or whose they are"],
    };
    const said = Object.keys(SAYS).flatMap((fault) => {
      const all = missing.filter((m) => m.fault === fault).map((m) => m.called);
      return all.length ? [`${list(all)} ${SAYS[fault][all.length > 1 ? 1 : 0]}`] : [];
    }).join("; ");
    fail(`[aspect: names] ${W} [seen: ${said}] ${said}`);
  });
});

test("[P611] REQ-SETUP — the server takes a game we set up and says how the game starts", ({ sight }) => {
  if (!sight.start) unmeasured("P611", "setup", "the server didn't say how the game starts");
  for (const game of sight.games) {
    // Out of time is this machine, never the server: the harness grades again and never tells it.
    if (game.doubt) unmeasured("P611", timedOut(game.doubt) ? "time" : "setup", game.doubt);
  }
});
