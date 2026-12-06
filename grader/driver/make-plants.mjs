#!/usr/bin/env node
/**
 * make-plants.mjs — build the nine planted-fault copies of the golden app.
 *
 * Each plant is a full copy of `task/backgammon/golden/` under `dev/runs/` with
 * exactly ONE deliberate fault, so a gameplay driver can be proven to fail on:
 *
 *   plant-click-noop       a click that does nothing — hint / destination-column /
 *                          off-tray clicks are inert; source selection still works.
 *   plant-dead-hints       hint clicks alone are inert; destination-column and
 *                          off-tray clicks still play the move.
 *   plant-dead-dest        destination-column and off-tray clicks alone are inert;
 *                          hint clicks still play the move.
 *   plant-no-testids       no dynamic `data-testid` attributes — checkers, points,
 *                          hints (and the rest) render without test ids; the
 *                          static board id in index.html is left alone.
 *   plant-screen-mismatch  one extra white checker drawn on point 13 that the
 *                          server state does not contain.
 *   plant-no-finish        the win is never declared — bearing all 15 off never
 *                          ends the game.
 *   plant-no-hints         no hint is ever drawn on pick-up; the destination
 *                          point column and the off tray still play the move.
 *   plant-stale-hint       a hint left over from an earlier move stays on the
 *                          board (hints are never cleared by doMove), sits on the
 *                          destination column's centre and replays its old move
 *                          when the next source click lands on it.
 *   plant-wrong-dest       the hint plays the chosen move, but the destination
 *                          column (triangle AND rectangle) plays a different
 *                          legal move — hint right, triangle/rect wrong.
 *
 * Idempotent: each target directory is removed and re-copied on every run.
 * Writes only under `dev/runs/`. Zero dependencies, Node ESM.
 *
 * Usage: node grader/driver/make-plants.mjs
 */
import {
  cpSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, "..", "..");
const GOLDEN = path.join(REPO, "task", "backgammon", "golden");
const RUNS = path.join(REPO, "dev", "runs");

/** Every regular file below `dir`, as sorted paths relative to `dir`. */
function walk(dir, base = dir, out = []) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full, base, out);
    else if (entry.isFile()) out.push(path.relative(base, full));
  }
  return out.sort();
}

/**
 * Apply one exact-once textual patch to `file`. The needle must occur exactly
 * once: a drifted golden makes this throw instead of silently planting nothing
 * (or planting twice). A function replacer keeps `$` sequences in the
 * replacement literal.
 */
function patchFile(file, find, replace) {
  const before = readFileSync(file, "utf8");
  const count = before.split(find).length - 1;
  if (count !== 1) {
    throw new Error(
      `plant patch drifted: ${path.relative(REPO, file)} contains ${count} ` +
        `occurrence(s) of the needle, expected exactly 1:\n---\n${find}\n---`,
    );
  }
  writeFileSync(file, before.replace(find, () => replace));
}

/** Enforce the "full copy with exactly ONE edit" contract for one plant. */
function assertOnlyTheseEdits(dest, allowedRel) {
  const goldenFiles = walk(GOLDEN);
  const plantFiles = walk(dest);
  if (goldenFiles.length !== plantFiles.length ||
      goldenFiles.some((f, i) => f !== plantFiles[i])) {
    throw new Error(
      `${path.basename(dest)}: file set differs from the golden copy ` +
        `(golden ${goldenFiles.length} files, plant ${plantFiles.length})`,
    );
  }
  for (const rel of goldenFiles) {
    if (allowedRel.includes(rel)) continue;
    const g = readFileSync(path.join(GOLDEN, rel));
    const p = readFileSync(path.join(dest, rel));
    if (!g.equals(p)) {
      throw new Error(`${path.basename(dest)}: unexpected edit in ${rel}`);
    }
  }
  for (const rel of allowedRel) {
    if (!plantFiles.includes(rel)) {
      throw new Error(`${path.basename(dest)}: edited file missing: ${rel}`);
    }
  }
}

/**
 * Rebuild one plant: rm -rf the target, copy the whole golden, apply the
 * patches, then prove no other file moved.
 */
function buildPlant(name, patches) {
  const dest = path.join(RUNS, name);
  rmSync(dest, { recursive: true, force: true });
  cpSync(GOLDEN, dest, { recursive: true });
  for (const { file, find, replace } of patches) {
    patchFile(path.join(dest, file), find, replace);
  }
  assertOnlyTheseEdits(dest, [...new Set(patches.map((p) => p.file))]);
  return dest;
}

// ---------------------------------------------------------------------------
// 1. plant-click-noop — a click that does nothing.
//    The three move handlers bound in selectSource()'s hint loop become no-ops.
//    Source selection (checker / column pick-up) is untouched, so checkers still
//    light up and hints still draw — clicking them just never plays a move.
// ---------------------------------------------------------------------------
const clickNoop = [
  {
    file: "public/app.js",
    find: "    h.onclick = () => doMove(from, to, dice[0]);",
    replace: "    h.onclick = () => {}; // PLANT: hint clicks are inert",
  },
  {
    file: "public/app.js",
    find: "    if (to !== OFF) pointDivs[to].onclick = () => doMove(from, to, dice[0]);",
    replace: "    if (to !== OFF) pointDivs[to].onclick = () => {}; // PLANT: destination clicks are inert",
  },
  {
    file: "public/app.js",
    find: "    else if (trayDiv) trayDiv.onclick = () => doMove(from, OFF, dice[0]);",
    replace: "    else if (trayDiv) trayDiv.onclick = () => {}; // PLANT: off-tray clicks are inert",
  },
];

// ---------------------------------------------------------------------------
// 2. plant-dead-hints — the hint clicks alone do nothing.
//    Only `h.onclick` is neutered. The destination-column and off-tray handlers
//    (bound in the same selectSource() loop) still issue the move, so a driver
//    that plays through the column / tray keeps working.
// ---------------------------------------------------------------------------
const deadHints = [
  {
    file: "public/app.js",
    find: "    h.onclick = () => doMove(from, to, dice[0]);",
    replace: "    h.onclick = () => {}; // PLANT: hint clicks are inert",
  },
];

// ---------------------------------------------------------------------------
// 3. plant-dead-dest — the destination-column and off-tray clicks alone do nothing.
//    Only the two whole-target handlers are neutered; the hint handler still
//    issues the move, so a driver that plays by clicking the hint keeps working.
// ---------------------------------------------------------------------------
const deadDest = [
  {
    file: "public/app.js",
    find: "    if (to !== OFF) pointDivs[to].onclick = () => doMove(from, to, dice[0]);",
    replace: "    if (to !== OFF) pointDivs[to].onclick = () => {}; // PLANT: destination clicks are inert",
  },
  {
    file: "public/app.js",
    find: "    else if (trayDiv) trayDiv.onclick = () => doMove(from, OFF, dice[0]);",
    replace: "    else if (trayDiv) trayDiv.onclick = () => {}; // PLANT: off-tray clicks are inert",
  },
];

// ---------------------------------------------------------------------------
// 4. plant-no-testids — no dynamic `data-testid` attributes at all.
//    Every `dataset.testid` assignment in public/app.js is removed (the parked
//    checker's `delete el.dataset.testid` is removed with them). Checkers keep
//    `data-color` / `data-loc`, points keep `data-point`, so the board still
//    renders — only the test ids are gone. The static `data-testid="board"` in
//    public/index.html is untouched so the page still opens.
// ---------------------------------------------------------------------------
const noTestids = [
  {
    file: "public/app.js",
    find: '    d.dataset.testid = "point";',
    replace: "    // PLANT: no test id on points — they keep data-point.",
  },
  {
    file: "public/app.js",
    find: '  barDiv.dataset.testid = "bar";',
    replace: "  // PLANT: no test id on the bar.",
  },
  {
    file: "public/app.js",
    find: '  trayDiv.dataset.testid = "off-tray";',
    replace: "  // PLANT: no test id on the off tray.",
  },
  {
    file: "public/app.js",
    find: '      c.dataset.testid = "checker";',
    replace: "      // PLANT: no test id on checkers — they keep data-color/data-loc.",
  },
  {
    file: "public/app.js",
    find: "          delete el.dataset.testid;",
    replace: "          // PLANT: nothing to delete — a parked checker keeps data-loc only.",
  },
  {
    file: "public/app.js",
    find: '        el.dataset.testid = "checker";',
    replace: "        // PLANT: no test id on a re-tagged checker.",
  },
  {
    file: "public/app.js",
    find: '          badge.dataset.testid = "checkerCount";',
    replace: "          // PLANT: no test id on the count badge.",
  },
  {
    file: "public/app.js",
    find: '    h.dataset.testid = "hint";',
    replace: "    // PLANT: no test id on hints.",
  },
  {
    file: "public/app.js",
    find: '  d.dataset.testid = "die";',
    replace: "  // PLANT: no test id on dice.",
  },
];

// ---------------------------------------------------------------------------
// 5. plant-screen-mismatch — one checker drawn where the state has none.
//    A singleton white checker on point 13 is appended to the checker layer and
//    positioned like a sixth piece in that stack. It is not in the model, not in
//    checkerEls and not selectable, so no render can move or remove it — the
//    DOM always draws one more white checker than the server state holds.
// ---------------------------------------------------------------------------
const screenMismatch = [
  {
    file: "public/app.js",
    find: "let endTimer = null;\nlet csize = 30;",
    replace:
      "let endTimer = null;\nlet csize = 30;\n" +
      "let spurious13 = null; // PLANT: the checker this build draws that the state does not have",
  },
  {
    file: "public/app.js",
    find: "      });\n    }\n  }\n  applySelectable();\n}",
    replace:
      "      });\n" +
      "    }\n" +
      "  }\n" +
      "  // PLANT: one extra white checker on point 13 — the screen disagrees with the state.\n" +
      '  if (!spurious13 || !spurious13.isConnected) {\n' +
      '    spurious13 = document.createElement("div");\n' +
      '    spurious13.className = "checker white";\n' +
      '    spurious13.dataset.testid = "checker";\n' +
      '    spurious13.dataset.color = "white";\n' +
      '    spurious13.dataset.loc = "13";\n' +
      '    $("checkerLayer").appendChild(spurious13);\n' +
      "  }\n" +
      "  {\n" +
      '    const sp = xyFor("white", 13, 5, 6);\n' +
      '    spurious13.style.width = csize + "px";\n' +
      '    spurious13.style.height = csize + "px";\n' +
      '    spurious13.style.transform = "translate(" + sp.x + "px, " + sp.y + "px)";\n' +
      '    spurious13.style.zIndex = "99";\n' +
      "  }\n" +
      "  applySelectable();\n" +
      "}",
  },
];

// ---------------------------------------------------------------------------
// 6. plant-no-finish — the final bear-off never wins.
//    checkWin() always reports no win. applyMove() still increments `off`, so a
//    player can bear every checker off and the game stays in "move"/"roll"
//    forever — a game that cannot finish.
// ---------------------------------------------------------------------------
const originalCheckWin = `export function checkWin(b: Board, player: Player): { won: boolean; type: "single" | "gammon" | "backgammon" | null } {
  const off = player === "white" ? b.off.white : b.off.black;
  if (off < 15) return { won: false, type: null };
  const loser = opponent(player);
  const loserOff = loser === "white" ? b.off.white : b.off.black;
  if (loserOff > 0) return { won: true, type: "single" };
  // gammon (loser borne off none). backgammon if loser has checker on bar or in winner's home.
  const loserBar = loser === "white" ? b.bar.white : b.bar.black;
  let inWinnerHome = false;
  if (player === "white") {
    // winner home 1..6 -> loser (black) checkers there
    for (let p = 1; p <= 6; p++) if (b.points[p] < 0) inWinnerHome = true;
  } else {
    for (let p = 19; p <= 24; p++) if (b.points[p] > 0) inWinnerHome = true;
  }
  if (loserBar > 0 || inWinnerHome) return { won: true, type: "backgammon" };
  return { won: true, type: "gammon" };
}`;

const noFinish = [
  {
    file: "src/game.ts",
    find: originalCheckWin,
    replace: `export function checkWin(b: Board, player: Player): { won: boolean; type: "single" | "gammon" | "backgammon" | null } {
  // PLANT: the win is never declared. applyMove() still moves checkers into
  // \`off\`, so a game can bear every checker off and still never finish.
  void b;
  void player;
  return { won: false, type: null };
}`,
  },
];

// ---------------------------------------------------------------------------
// 7. plant-no-hints — no hint is ever drawn on pick-up.
//    selectSource() creates each hint element but never appends it to the hint
//    layer, so a picked-up piece shows zero hints. The destination point-column
//    and off-tray handlers (bound in the same loop, after the append) still
//    play the move, so the build is playable only by clicking the column/tray.
// ---------------------------------------------------------------------------
const noHints = [
  {
    file: "public/app.js",
    find: "    hintLayer.appendChild(h);",
    replace: "    // PLANT: no hint is ever drawn — the destination column still plays the move.",
  },
];

// ---------------------------------------------------------------------------
// 8. plant-stale-hint — a hint from an earlier move stays on the board and takes
//    the next source click. Three coordinated edits, ONE fault:
//      a. doMove no longer clears the hints it played through (they stay drawn);
//      b. every hint is centred on its destination column (not stacked on the
//         checkers), so a stale one covers the point the driver clicks;
//      c. each hint carries `data-move`, so the driver can name the move it
//         replayed instead of guessing.
// ---------------------------------------------------------------------------
const staleHint = [
  {
    file: "public/app.js",
    find:
      "  selected = null;\n" +
      "  clearHints();\n" +
      "  render();\n" +
      '  const s = await api("/api/move", { from, to, die });',
    replace:
      "  selected = null;\n" +
      "  // PLANT: the move's hints stay on the board (stale) and take the next click.\n" +
      "  render();\n" +
      '  const s = await api("/api/move", { from, to, die });',
  },
  {
    file: "public/app.js",
    find: '    const { x, y } = xyFor("white", loc === "off" ? "off" : to, cnt, cnt + 1);',
    replace:
      '    const _hxy = xyFor("white", loc === "off" ? "off" : to, cnt, cnt + 1);\n' +
      '    const _hd = loc === "off" ? trayDiv : pointDivs[to];\n' +
      '    const x = loc === "off" ? _hxy.x : _hd.offsetLeft + _hd.offsetWidth / 2 - csize / 2;\n' +
      '    const y = loc === "off" ? _hxy.y : _hd.offsetTop + _hd.offsetHeight / 2 - csize / 2;',
  },
  {
    file: "public/app.js",
    find: '    h.dataset.testid = "hint";',
    replace:
      '    h.dataset.testid = "hint";\n' +
      "    h.dataset.move = JSON.stringify({ from, to, die: dice[0] });",
  },
];

// ---------------------------------------------------------------------------
// 9. plant-wrong-dest — the hint plays the chosen move; the destination column
//    (which both the triangle and the rectangle affordances click) plays a
//    DIFFERENT legal move: the first legal move from another source, falling
//    back to the first legal move. The hint handler is untouched.
// ---------------------------------------------------------------------------
const wrongDest = [
  {
    file: "public/app.js",
    find: '    if (to !== OFF) pointDivs[to].onclick = () => doMove(from, to, dice[0]);',
    replace:
      "    if (to !== OFF) pointDivs[to].onclick = () => { " +
      "const w = state.legalMoves.find((mm) => mm.from !== from) || state.legalMoves[0]; " +
      "doMove(w ? w.from : from, w ? w.to : to, w ? w.die : dice[0]); };",
  },
];

// ---------------------------------------------------------------------------
const PLANTS = [
  ["plant-click-noop", clickNoop],
  ["plant-dead-hints", deadHints],
  ["plant-dead-dest", deadDest],
  ["plant-no-testids", noTestids],
  ["plant-screen-mismatch", screenMismatch],
  ["plant-no-finish", noFinish],
  ["plant-no-hints", noHints],
  ["plant-stale-hint", staleHint],
  ["plant-wrong-dest", wrongDest],
];

mkdirSync(RUNS, { recursive: true });
for (const [name, patches] of PLANTS) {
  const dest = buildPlant(name, patches);
  const files = [...new Set(patches.map((p) => p.file))].join(", ");
  console.log(`built ${path.relative(REPO, dest)} — 1 fault in ${files}`);
}
console.log("all nine plants ready under dev/runs/");
