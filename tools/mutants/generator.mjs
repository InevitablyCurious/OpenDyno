#!/usr/bin/env node
// tools/mutants/generator.mjs — TypeScript-AST mutation generator for the golden backgammon sources.
// Part 1 (measure only): parses golden/src/{game,ai,server}.ts with the TypeScript compiler API
// and emits single-replacement mutants. Every emitted `old` occurs EXACTLY ONCE in its golden file
// (verified), `old !== new`, and the mutated file parses cleanly.
// No npm dependency is added: typescript is loaded from grader/node_modules.

import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const ts = require("../../grader/node_modules/typescript");

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");
const GOLDEN_ROOT = path.join(REPO_ROOT, "task/backgammon/golden");
const OUT_PATH = path.join(REPO_ROOT, "dev/reports/evidence-mutants/mutants.json");
const FILE_RELS = ["src/game.ts", "src/ai.ts", "src/server.ts"];

const FILES = FILE_RELS.map((rel) => {
  const abs = path.join(GOLDEN_ROOT, rel);
  const text = fs.readFileSync(abs, "utf8");
  const sf = ts.createSourceFile(rel, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
  return { rel, abs, text, sf };
});

let rawSeq = 0;

// ---- small text helpers ----------------------------------------------------

function countOccurrences(text, sub) {
  if (!sub) return 0;
  return text.split(sub).length - 1;
}

function startOfLine(text, pos) {
  return text.lastIndexOf("\n", pos - 1) + 1;
}

function endOfLine(text, pos) {
  const i = text.indexOf("\n", pos);
  return i === -1 ? text.length : i;
}

function lineOf(text, pos) {
  let line = 1;
  const limit = Math.min(pos, text.length);
  for (let i = 0; i < limit; i++) {
    if (text.charCodeAt(i) === 10) line++;
  }
  return line;
}

function snippet(str, max = 80) {
  const one = String(str).replace(/\s+/g, " ").trim();
  return one.length > max ? one.slice(0, max - 1) + "…" : one;
}

// Remove a property from an object literal: include the trailing comma when present.
function propertyRemovalSpan(propNode, sf, text) {
  const ms = propNode.getStart(sf);
  let me = propNode.end;
  let j = me;
  while (j < text.length && /\s/.test(text[j])) j++;
  if (text[j] === ",") me = j + 1;
  return { ms, me };
}

// ---- raw mutation + uniquify + validation ----------------------------------

function pushRaw(raws, f, { ms, me, replacement, category, kind, fn, change }) {
  raws.push({ fileObj: f, category, kind, fn, change, ms, me, replacement, seq: rawSeq++ });
}

function pushNode(raws, f, node, replacement, meta) {
  pushRaw(raws, f, { ...meta, ms: node.getStart(f.sf), me: node.end, replacement });
}

// Expand [ms,me) to whole lines until old occurs exactly once in the file.
// Returns { old, new, s, e } or null when it cannot be made unique / is a no-op.
function uniquify(text, ms, me, replacement) {
  const rawOld = text.slice(ms, me);
  if (!rawOld) return null;
  if (rawOld === replacement) return null;
  let s = ms;
  let e = me;
  let old = rawOld;
  if (countOccurrences(text, old) !== 1) {
    s = startOfLine(text, ms);
    e = endOfLine(text, me);
    old = text.slice(s, e);
    let guard = 0;
    while (countOccurrences(text, old) !== 1) {
      if (s === 0 && e >= text.length) return null;
      const ns = s > 0 ? startOfLine(text, s - 1) : 0;
      const ne = e < text.length ? endOfLine(text, e + 1) : text.length;
      if (ns === s && ne === e) return null;
      s = ns;
      e = ne;
      old = text.slice(s, e);
      if (++guard > text.length) return null;
    }
  }
  const nw = text.slice(s, ms) + replacement + text.slice(me, e);
  if (old === nw) return null;
  if (countOccurrences(text, old) !== 1) return null;
  return { old, new: nw, s, e };
}

function validateMutation(text, old, nw) {
  // old is unique in text, so this replaces the intended single occurrence.
  const mutatedText = text.replace(old, () => nw);
  const sf = ts.createSourceFile("mutant.ts", mutatedText, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
  const diags = sf.parseDiagnostics || [];
  if (diags.length === 0) return { ok: true };
  const first = diags[0];
  return { ok: false, error: ts.flattenDiagnosticMessageText(first.messageText, "\n") };
}

// ---- arithmetic literal helpers --------------------------------------------

function numericValue(raw) {
  const clean = raw.replace(/_/g, "");
  if (/^0[xX]/.test(clean)) return parseInt(clean.slice(2), 16);
  if (/^0[bB]/.test(clean)) return parseInt(clean.slice(2), 2);
  if (/^0[oO]/.test(clean)) return parseInt(clean.slice(2), 8);
  return Number(clean);
}

function formatNumericLike(raw, value) {
  const clean = raw.replace(/_/g, "");
  if (/^0[xX]/.test(clean)) return "0x" + value.toString(16);
  if (/^0[bB]/.test(clean)) return "0b" + value.toString(2);
  if (/^0[oO]/.test(clean)) return "0o" + value.toString(8);
  return String(value);
}

function isNumericLiteralExpressionPosition(node) {
  if (isInsideTypeNode(node)) return false;
  const p = node.parent;
  if (!p) return true;
  if (
    (ts.isPropertyAssignment(p) ||
      ts.isPropertyDeclaration(p) ||
      ts.isPropertySignature(p) ||
      ts.isMethodDeclaration(p) ||
      ts.isMethodSignature(p) ||
      ts.isEnumMember(p) ||
      ts.isBindingElement(p)) &&
    p.name === node
  ) {
    return false;
  }
  return true;
}

// Replacement for deleting a statement: "" normally, ";" when it is the direct
// unbraced body of a control statement (so the syntax stays valid).
function statementDeleteReplacement(node) {
  const p = node.parent;
  if (!p) return "";
  let unbracedBody = false;
  if (ts.isIfStatement(p) && (p.thenStatement === node || p.elseStatement === node)) {
    unbracedBody = true;
  } else if (
    (ts.isForStatement(p) ||
      ts.isForInStatement(p) ||
      ts.isForOfStatement(p) ||
      ts.isWhileStatement(p) ||
      ts.isDoStatement(p) ||
      ts.isLabeledStatement(p)) &&
    p.statement === node
  ) {
    unbracedBody = true;
  }
  if (unbracedBody && !ts.isBlock(node)) return ";";
  return "";
}

// ---- operator swap tables --------------------------------------------------

const COMPARISON_SWAP = new Map([
  [ts.SyntaxKind.LessThanToken, { kind: "lt-le", from: "<", to: "<=" }],
  [ts.SyntaxKind.LessThanEqualsToken, { kind: "le-lt", from: "<=", to: "<" }],
  [ts.SyntaxKind.GreaterThanToken, { kind: "gt-ge", from: ">", to: ">=" }],
  [ts.SyntaxKind.GreaterThanEqualsToken, { kind: "ge-gt", from: ">=", to: ">" }],
  [ts.SyntaxKind.EqualsEqualsEqualsToken, { kind: "eq-neq", from: "===", to: "!==" }],
  [ts.SyntaxKind.ExclamationEqualsEqualsToken, { kind: "neq-eq", from: "!==", to: "===" }],
]);

const ARITH_SWAP = new Map([
  [ts.SyntaxKind.PlusToken, { kind: "plus-minus", from: "+", to: "-" }],
  [ts.SyntaxKind.MinusToken, { kind: "minus-plus", from: "-", to: "+" }],
  [ts.SyntaxKind.AsteriskToken, { kind: "mul-div", from: "*", to: "/" }],
  [ts.SyntaxKind.SlashToken, { kind: "div-mul", from: "/", to: "*" }],
]);

const LOGIC_SWAP = new Map([
  [ts.SyntaxKind.AmpersandAmpersandToken, { kind: "and-or", from: "&&", to: "||" }],
  [ts.SyntaxKind.BarBarToken, { kind: "or-and", from: "||", to: "&&" }],
]);

function isInsideTypeNode(node) {
  let cur = node;
  while (cur) {
    if (ts.isTypeNode(cur)) return true;
    cur = cur.parent;
  }
  return false;
}

function isFunctionLikeNode(n) {
  return (
    ts.isFunctionDeclaration(n) ||
    ts.isMethodDeclaration(n) ||
    ts.isFunctionExpression(n) ||
    ts.isArrowFunction(n) ||
    ts.isGetAccessor(n) ||
    ts.isSetAccessor(n) ||
    ts.isConstructorDeclaration(n)
  );
}

function nearestFunctionName(node, sf) {
  let cur = node;
  while (cur) {
    if (isFunctionLikeNode(cur)) {
      if (ts.isConstructorDeclaration(cur)) return "constructor";
      if (cur.name && cur.name.getText(sf).trim()) return cur.name.getText(sf);
      const direct = cur.parent;
      if (
        direct &&
        (ts.isVariableDeclaration(direct) || ts.isPropertyAssignment(direct) || ts.isPropertyDeclaration(direct)) &&
        direct.name
      ) {
        return direct.name.getText(sf);
      }
      cur = direct;
      continue;
    }
    cur = cur.parent;
  }
  return "top-level";
}

function findTopLevelFunction(sf, name) {
  for (const stmt of sf.statements) {
    if (ts.isFunctionDeclaration(stmt) && stmt.name && stmt.name.text === name) return stmt;
  }
  return null;
}

// Walk a function's own body, never descending into nested functions/classes.
function ownWalk(fnNode, cb) {
  function walk(n) {
    if (isFunctionLikeNode(n) || ts.isClassLike(n)) return;
    cb(n);
    ts.forEachChild(n, walk);
  }
  if (fnNode.body) walk(fnNode.body);
}

function ownReturns(fnNode) {
  const out = [];
  ownWalk(fnNode, (n) => {
    if (ts.isReturnStatement(n)) out.push(n);
  });
  return out;
}

function propertyKeyName(prop, sf) {
  if (prop.name) {
    if (ts.isIdentifier(prop.name) || ts.isStringLiteral(prop.name) || ts.isNumericLiteral(prop.name)) {
      return prop.name.text;
    }
    return prop.name.getText(sf);
  }
  return "";
}

// ---- generic categories: comparison, arithmetic, logic, condition, statement ----

function collectGeneric(f, raws) {
  const { sf } = f;

  function visit(node) {
    if (!isInsideTypeNode(node)) {
      if (ts.isBinaryExpression(node)) {
        const opKind = node.operatorToken.kind;
        const fn = nearestFunctionName(node, sf);
        const comp = COMPARISON_SWAP.get(opKind);
        if (comp) {
          pushNode(raws, f, node.operatorToken, comp.to, {
            category: "comparison", kind: comp.kind, fn,
            change: `\`${comp.from}\` -> \`${comp.to}\``,
          });
        }
        const ar = ARITH_SWAP.get(opKind);
        if (ar) {
          pushNode(raws, f, node.operatorToken, ar.to, {
            category: "arithmetic", kind: ar.kind, fn,
            change: `\`${ar.from}\` -> \`${ar.to}\``,
          });
        }
        const lg = LOGIC_SWAP.get(opKind);
        if (lg) {
          pushNode(raws, f, node.operatorToken, lg.to, {
            category: "logic", kind: lg.kind, fn,
            change: `\`${lg.from}\` -> \`${lg.to}\``,
          });
        }
      }

      if (ts.isNumericLiteral(node) && isNumericLiteralExpressionPosition(node)) {
        const rawText = node.getText(sf);
        const value = numericValue(rawText);
        const fn = nearestFunctionName(node, sf);
        const plus = formatNumericLike(rawText, value + 1);
        const minus = value === 0 ? "(-1)" : formatNumericLike(rawText, value - 1);
        pushNode(raws, f, node, plus, {
          category: "arithmetic", kind: "numeric-plus", fn,
          change: `\`${rawText}\` -> \`${plus}\``,
        });
        pushNode(raws, f, node, minus, {
          category: "arithmetic", kind: "numeric-minus", fn,
          change: `\`${rawText}\` -> \`${minus}\``,
        });
      }

      if (ts.isPrefixUnaryExpression(node) && node.operator === ts.SyntaxKind.ExclamationToken) {
        const operandText = node.operand.getText(sf);
        const replacement = "(" + operandText + ")";
        pushNode(raws, f, node, replacement, {
          category: "logic", kind: "not-unwrap", fn: nearestFunctionName(node, sf),
          change: `\`!${snippet(operandText)}\` -> \`(${snippet(operandText)})\``,
        });
      }

      if (node.kind === ts.SyntaxKind.TrueKeyword || node.kind === ts.SyntaxKind.FalseKeyword) {
        const isTrue = node.kind === ts.SyntaxKind.TrueKeyword;
        pushNode(raws, f, node, isTrue ? "false" : "true", {
          category: "logic", kind: isTrue ? "true-false" : "false-true",
          fn: nearestFunctionName(node, sf),
          change: isTrue ? "`true` -> `false`" : "`false` -> `true`",
        });
      }

      if (ts.isIfStatement(node)) {
        const cond = node.expression;
        const condText = cond.getText(sf);
        const fn = nearestFunctionName(node, sf);
        if (condText.trim() !== "true") {
          pushNode(raws, f, cond, "true", {
            category: "condition", kind: "if-true", fn,
            change: `\`if (${snippet(condText)})\` -> \`if (true)\``,
          });
        }
        if (condText.trim() !== "false") {
          pushNode(raws, f, cond, "false", {
            category: "condition", kind: "if-false", fn,
            change: `\`if (${snippet(condText)})\` -> \`if (false)\``,
          });
        }
      }

      if (ts.isConditionalExpression(node)) {
        const whole = node.getText(sf);
        const cons = node.whenTrue.getText(sf);
        const alt = node.whenFalse.getText(sf);
        const fn = nearestFunctionName(node, sf);
        if (cons !== whole) {
          pushNode(raws, f, node, cons, {
            category: "condition", kind: "ternary-consequent", fn,
            change: `\`${snippet(whole)}\` -> \`${snippet(cons)}\``,
          });
        }
        if (alt !== whole) {
          pushNode(raws, f, node, alt, {
            category: "condition", kind: "ternary-alternate", fn,
            change: `\`${snippet(whole)}\` -> \`${snippet(alt)}\``,
          });
        }
      }

      if (ts.isExpressionStatement(node)) {
        const stmtText = node.getText(sf);
        pushNode(raws, f, node, statementDeleteReplacement(node), {
          category: "statement", kind: "delete-statement",
          fn: nearestFunctionName(node, sf),
          change: `delete statement \`${snippet(stmtText)}\``,
        });
      }

      if (ts.isContinueStatement(node)) {
        const raw = node.getText(sf);
        pushNode(raws, f, node, ";", {
          category: "statement", kind: "delete-continue",
          fn: nearestFunctionName(node, sf),
          change: `\`${snippet(raw)}\` -> \`;\``,
        });
      }

      if (ts.isBreakStatement(node)) {
        const raw = node.getText(sf);
        pushNode(raws, f, node, ";", {
          category: "statement", kind: "delete-break",
          fn: nearestFunctionName(node, sf),
          change: `\`${snippet(raw)}\` -> \`;\``,
        });
      }

      if (ts.isReturnStatement(node) && node.expression) {
        const raw = node.getText(sf);
        const hasSemi = raw.trimEnd().endsWith(";");
        const replacement = "return" + (hasSemi ? ";" : "");
        pushNode(raws, f, node, replacement, {
          category: "statement", kind: "return-bare",
          fn: nearestFunctionName(node, sf),
          change: `\`${snippet(raw)}\` -> \`${replacement}\``,
        });
      }
    }

    ts.forEachChild(node, visit);
  }

  visit(sf);
  collectAnswerShape(f, raws);
}

// ---- answer-shape category (17 spec functions; isRace intentionally excluded) ----

const SPEC_FUNCTIONS = {
  "src/game.ts": [
    { name: "applyMove", shape: "bool" },
    { name: "allInHome", shape: "bool" },
    { name: "maxPlies", shape: "number" },
    { name: "pipCount", shape: "number" },
    { name: "startingPoints", shape: "array" },
    { name: "singleMoves", shape: "array" },
    { name: "legalMovesNow", shape: "array" },
    { name: "allSequences", shape: "array" },
    { name: "createGame", shape: "object" },
    { name: "cloneBoard", shape: "object" },
    {
      name: "checkWin",
      shape: "object",
      namedWords: { prop: "type", words: ["single", "gammon", "backgammon"] },
    },
    { name: "opponent", shape: "namedword", ternaryWords: ["white", "black"] },
  ],
  "src/ai.ts": [
    { name: "evaluate", shape: "number" },
    { name: "winProbability", shape: "number" },
    { name: "chooseMoves", shape: "object" },
    {
      name: "shouldAiDouble",
      shape: "object",
      namedWords: { prop: "action", words: ["double", "no-double"] },
    },
    {
      name: "shouldAiAccept",
      shape: "object",
      namedWords: { prop: "action", words: ["double", "no-double"] },
    },
  ],
  "src/server.ts": [],
};

function collectAnswerShape(f, raws) {
  const specs = SPEC_FUNCTIONS[f.rel] || [];
  if (specs.length === 0) return;
  const { sf, text } = f;

  for (const spec of specs) {
    const fnNode = findTopLevelFunction(sf, spec.name);
    if (!fnNode) continue;
    const returns = ownReturns(fnNode);

    if (spec.shape === "bool" || spec.shape === "number" || spec.shape === "array") {
      for (const ret of returns) {
        if (!ret.expression) continue;
        const exprText = ret.expression.getText(sf);
        const rawRet = ret.getText(sf);
        const hasSemi = rawRet.trimEnd().endsWith(";");
        const semi = hasSemi ? ";" : "";

        if (spec.shape === "bool") {
          const repl = `return { value: ${exprText} }${semi}`;
          pushNode(raws, f, ret, repl, {
            category: "answer-shape", kind: "bool-to-object", fn: spec.name,
            change: `\`${snippet(rawRet)}\` -> \`${snippet(repl)}\``,
          });
        } else if (spec.shape === "number") {
          const repl = `return String(${exprText})${semi}`;
          pushNode(raws, f, ret, repl, {
            category: "answer-shape", kind: "number-to-string", fn: spec.name,
            change: `\`${snippet(rawRet)}\` -> \`${snippet(repl)}\``,
          });
        } else {
          const firstRepl = `return (${exprText})[0]${semi}`;
          pushNode(raws, f, ret, firstRepl, {
            category: "answer-shape", kind: "array-first", fn: spec.name,
            change: `\`${snippet(rawRet)}\` -> \`${snippet(firstRepl)}\``,
          });
          if (exprText.trim() !== "[]") {
            const emptyRepl = `return []${semi}`;
            pushNode(raws, f, ret, emptyRepl, {
              category: "answer-shape", kind: "array-empty", fn: spec.name,
              change: `\`${snippet(rawRet)}\` -> \`${snippet(emptyRepl)}\``,
            });
          }
        }
      }
    }

    if (spec.shape === "object") {
      for (const ret of returns) {
        if (!ret.expression || !ts.isObjectLiteralExpression(ret.expression)) continue;
        for (const prop of ret.expression.properties) {
          if (!ts.isPropertyAssignment(prop) && !ts.isShorthandPropertyAssignment(prop)) continue;
          const key = propertyKeyName(prop, sf);
          const { ms, me } = propertyRemovalSpan(prop, sf, text);
          pushRaw(raws, f, {
            ms, me, replacement: "", category: "answer-shape", kind: "object-drop-field",
            fn: spec.name, change: `drop field \`${key}\``,
          });
        }
      }
    }

    if (spec.namedWords) {
      const { prop, words } = spec.namedWords;
      ownWalk(fnNode, (n) => {
        if (!ts.isPropertyAssignment(n)) return;
        if (propertyKeyName(n, sf) !== prop) return;
        if (!ts.isStringLiteral(n.initializer)) return;
        const literal = n.initializer;
        const word = literal.text;
        if (!words.includes(word)) return;
        for (const other of words) {
          if (other === word) continue;
          pushNode(raws, f, literal, `"${other}"`, {
            category: "answer-shape", kind: "word-swap", fn: spec.name,
            change: `\`"${word}"\` -> \`"${other}"\``,
          });
        }
      });
    }

    if (spec.shape === "namedword") {
      const words = spec.ternaryWords;
      for (const ret of returns) {
        if (!ret.expression || !ts.isConditionalExpression(ret.expression)) continue;
        for (const branch of [ret.expression.whenTrue, ret.expression.whenFalse]) {
          if (!ts.isStringLiteral(branch)) continue;
          const word = branch.text;
          if (!words.includes(word)) continue;
          for (const other of words) {
            if (other === word) continue;
            pushNode(raws, f, branch, `"${other}"`, {
              category: "answer-shape", kind: "word-swap", fn: spec.name,
              change: `\`"${word}"\` -> \`"${other}"\``,
            });
          }
        }
      }
    }
  }
}

// ---- server category (src/server.ts only) ----------------------------------

const SERVER_STATUS_MAP = new Map([
  [200, 500],
  [403, 200],
  [404, 200],
  [500, 200],
]);

function collectServer(f, raws) {
  if (f.rel !== "src/server.ts") return;
  const { sf, text } = f;

  // 1) status changes on res.writeHead(<literal>)
  function routeContext(callNode) {
    const ancestors = [];
    let cur = callNode;
    while (cur) {
      ancestors.push(cur);
      if (ts.isFunctionDeclaration(cur) && cur.name && cur.name.text === "serveStatic") return "serveStatic";
      cur = cur.parent;
    }
    for (const a of ancestors) {
      if (ts.isIfStatement(a) && /["']\/health["']/.test(a.expression.getText(sf))) return "/health";
      if (ts.isCatchClause(a)) return "request-error";
      if (ts.isDefaultClause(a)) return "unknown-endpoint";
    }
    return "/api/*";
  }

  function walkStatus(node) {
    if (ts.isCallExpression(node)) {
      const callee = node.expression;
      if (ts.isPropertyAccessExpression(callee) && callee.name.text === "writeHead") {
        const arg = node.arguments[0];
        if (arg && ts.isNumericLiteral(arg)) {
          const status = Number(arg.getText(sf));
          if (SERVER_STATUS_MAP.has(status)) {
            const mapped = SERVER_STATUS_MAP.get(status);
            pushNode(raws, f, arg, String(mapped), {
              category: "server", kind: "status-change", fn: routeContext(node),
              change: `\`${status}\` -> \`${mapped}\``,
            });
          }
        }
      }
    }
    ts.forEachChild(node, walkStatus);
  }
  walkStatus(sf);

  function dropProp(prop, fn, label) {
    const key = label || propertyKeyName(prop, sf);
    const { ms, me } = propertyRemovalSpan(prop, sf, text);
    pushRaw(raws, f, {
      ms, me, replacement: "", category: "server", kind: "body-drop-field", fn,
      change: `drop field \`${key}\``,
    });
  }

  // 2) body drop: serialize() return object + nested pip.white / pip.black
  const serialize = findTopLevelFunction(sf, "serialize");
  if (serialize) {
    for (const ret of ownReturns(serialize)) {
      if (!ret.expression || !ts.isObjectLiteralExpression(ret.expression)) continue;
      for (const prop of ret.expression.properties) {
        if (!ts.isPropertyAssignment(prop) && !ts.isShorthandPropertyAssignment(prop)) continue;
        dropProp(prop, "serialize");
        const key = propertyKeyName(prop, sf);
        if (ts.isPropertyAssignment(prop) && key === "pip" && ts.isObjectLiteralExpression(prop.initializer)) {
          for (const inner of prop.initializer.properties) {
            if (!ts.isPropertyAssignment(inner)) continue;
            dropProp(inner, "serialize", `pip.${propertyKeyName(inner, sf)}`);
          }
        }
      }
    }
  }

  // 2b) extra bodies of actionDouble / actionAi / aiPlayDice
  for (const fnName of ["actionDouble", "actionAi", "aiPlayDice"]) {
    const fnNode = findTopLevelFunction(sf, fnName);
    if (!fnNode) continue;
    for (const ret of ownReturns(fnNode)) {
      if (!ret.expression || !ts.isObjectLiteralExpression(ret.expression)) continue;
      for (const prop of ret.expression.properties) {
        if (!ts.isPropertyAssignment(prop) && !ts.isShorthandPropertyAssignment(prop)) continue;
        dropProp(prop, fnName);
      }
    }
  }

  // 2c) /health body { status, port } — only the JSON.stringify(...) body object
  let healthIf = null;
  (function findHealth(n) {
    if (healthIf) return;
    if (ts.isIfStatement(n) && /["']\/health["']/.test(n.expression.getText(sf))) {
      healthIf = n;
      return;
    }
    ts.forEachChild(n, findHealth);
  })(sf);
  if (healthIf) {
    (function dropHealth(n) {
      if (isFunctionLikeNode(n) || ts.isClassLike(n)) return;
      if (
        ts.isObjectLiteralExpression(n) &&
        ts.isCallExpression(n.parent) &&
        n.parent.expression.getText(sf) === "JSON.stringify"
      ) {
        for (const prop of n.properties) {
          if (ts.isPropertyAssignment(prop) || ts.isShorthandPropertyAssignment(prop)) {
            dropProp(prop, "/health");
          }
        }
      }
      ts.forEachChild(n, dropHealth);
    })(healthIf.thenStatement);
  }

  // 2d) 404 JSON-string bodies and the 500 error body
  (function findBodies(n) {
    if (ts.isStringLiteral(n) && n.text === '{"error":"unknown endpoint"}') {
      pushNode(raws, f, n, "'{}'", {
        category: "server", kind: "body-drop-field", fn: "404-body",
        change: "drop field `error`",
      });
    }
    if (ts.isPropertyAssignment(n) && propertyKeyName(n, sf) === "error" &&
        n.initializer.getText(sf) === "String(err)") {
      dropProp(n, "500-body");
    }
    ts.forEachChild(n, findBodies);
  })(sf);

  // 3) debug effect skip
  function debugSkip(node, fnName) {
    pushNode(raws, f, node, statementDeleteReplacement(node), {
      category: "server", kind: "debug-skip", fn: fnName,
      change: `delete debug effect \`${snippet(node.getText(sf))}\``,
    });
  }

  const dbgState = findTopLevelFunction(sf, "actionDebugState");
  if (dbgState) {
    ownWalk(dbgState, (n) => {
      if (!ts.isExpressionStatement(n)) return;
      const e = n.expression;
      if (!ts.isBinaryExpression(e) || e.operatorToken.kind !== ts.SyntaxKind.EqualsToken) return;
      const left = e.left.getText(sf);
      if (left === "(game as any)[key]" || left === "game.aiOpening" || left === "game.lastRoll") {
        debugSkip(n, "actionDebugState");
      }
    });
  }

  const dbgRoll = findTopLevelFunction(sf, "actionDebugRoll");
  if (dbgRoll) {
    ownWalk(dbgRoll, (n) => {
      if (!ts.isExpressionStatement(n)) return;
      const e = n.expression;
      if (
        ts.isCallExpression(e) &&
        ts.isPropertyAccessExpression(e.expression) &&
        e.expression.name.text === "push" &&
        e.expression.expression.getText(sf) === "forcedDiceQueue"
      ) {
        debugSkip(n, "actionDebugRoll");
      }
    });
  }

  for (const fnName of ["rollDice", "rollOpeningDice"]) {
    const fnNode = findTopLevelFunction(sf, fnName);
    if (!fnNode) continue;
    ownWalk(fnNode, (n) => {
      if (ts.isIfStatement(n) && n.expression.getText(sf).includes("forcedDiceQueue.length")) {
        debugSkip(n, fnName);
      }
    });
  }
}

// ---- pipeline --------------------------------------------------------------

function main() {
  const allRaw = [];
  for (const f of FILES) {
    // Specialized server pass first so debug-skip keeps its kind; identical
    // generic statement deletions fold into also_categories.
    if (f.rel === "src/server.ts") collectServer(f, allRaw);
    collectGeneric(f, allRaw);
  }

  allRaw.sort((a, b) => {
    const fa = FILE_RELS.indexOf(a.fileObj.rel);
    const fb = FILE_RELS.indexOf(b.fileObj.rel);
    if (fa !== fb) return fa - fb;
    if (a.ms !== b.ms) return a.ms - b.ms;
    return a.seq - b.seq;
  });

  const mutants = [];
  const parseFailures = [];
  const seen = new Map();
  const dropped = { noop: 0, uniquify: 0 };

  for (const raw of allRaw) {
    const f = raw.fileObj;
    const rawOld = f.text.slice(raw.ms, raw.me);
    if (!rawOld || rawOld === raw.replacement) {
      dropped.noop++;
      continue;
    }
    const uq = uniquify(f.text, raw.ms, raw.me, raw.replacement);
    if (!uq) {
      dropped.uniquify++;
      continue;
    }
    if (uq.old === uq.new) {
      dropped.noop++;
      continue;
    }

    const key = f.rel + "\u0000" + uq.old + "\u0000" + uq.new;
    const existing = seen.get(key);
    if (existing) {
      if (existing.category !== raw.category) {
        if (!existing.also_categories) existing.also_categories = [];
        if (!existing.also_categories.includes(raw.category)) existing.also_categories.push(raw.category);
      }
      continue;
    }

    const base = {
      file: f.rel,
      line: lineOf(f.text, raw.ms),
      category: raw.category,
      kind: raw.kind,
      function: raw.fn,
      change: raw.change,
      old: uq.old,
      new: uq.new,
    };
    const parsed = validateMutation(f.text, uq.old, uq.new);
    if (!parsed.ok) {
      seen.set(key, { category: raw.category, failed: true });
      parseFailures.push({ ...base, parse_ok: false, parse_error: parsed.error });
      continue;
    }
    seen.set(key, base);
    mutants.push(base);
  }

  mutants.forEach((m, i) => {
    m.id = "m" + String(i + 1).padStart(6, "0");
  });
  const orderedMutants = mutants.map((m) => ({
    id: m.id,
    file: m.file,
    line: m.line,
    category: m.category,
    kind: m.kind,
    function: m.function,
    change: m.change,
    old: m.old,
    new: m.new,
    ...(m.also_categories ? { also_categories: m.also_categories } : {}),
  }));

  const byFile = {};
  for (const rel of FILE_RELS) byFile[rel] = 0;
  const byCategory = {};
  for (const m of orderedMutants) {
    byFile[m.file] = (byFile[m.file] || 0) + 1;
    byCategory[m.category] = (byCategory[m.category] || 0) + 1;
  }
  const counts = {
    total: orderedMutants.length,
    by_file: byFile,
    by_category: byCategory,
    parse_failures: parseFailures.length,
  };

  // ---- self-check the produced output against golden files re-read from disk ----
  const diskTexts = new Map();
  for (const rel of FILE_RELS) {
    diskTexts.set(rel, fs.readFileSync(path.join(GOLDEN_ROOT, rel), "utf8"));
  }
  for (const m of orderedMutants) {
    const text = diskTexts.get(m.file);
    if (typeof text !== "string") throw new Error(`self-check: missing golden ${m.file}`);
    if (countOccurrences(text, m.old) !== 1) {
      throw new Error(`self-check: old not unique in ${m.file} (${m.id})`);
    }
    if (m.old === m.new) throw new Error(`self-check: no-op in ${m.file} (${m.id})`);
    const check = validateMutation(text, m.old, m.new);
    if (!check.ok) throw new Error(`self-check: parse failure in ${m.file} (${m.id}): ${check.error}`);
  }
  for (const m of parseFailures) {
    if (countOccurrences(diskTexts.get(m.file), m.old) !== 1) {
      throw new Error(`self-check: parse-failure old not unique (${m.file})`);
    }
  }

  const output = {
    generated_at: new Date().toISOString(),
    tool: "tools/mutants/generator.mjs",
    mutants: orderedMutants,
    parse_failures: parseFailures,
    counts,
  };
  fs.mkdirSync(path.dirname(OUT_PATH), { recursive: true });
  fs.writeFileSync(OUT_PATH, JSON.stringify(output, null, 2) + "\n");

  console.log(
    `mutants: total=${counts.total} | by_file=${JSON.stringify(byFile)} | by_category=${JSON.stringify(byCategory)} | parse_failures=${counts.parse_failures} | dropped_noop=${dropped.noop} | dropped_uniquify=${dropped.uniquify} | out=${OUT_PATH}`
  );
  if (parseFailures.length > 0) process.exitCode = 1;
}

main();

