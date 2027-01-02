// TuiMirror.pollFor — one bounded capture per cell address. The captures are
// real (PTY child processes) but exec /usr/bin/true, so they start and exit
// immediately without an opencode binary, a cell, or a serve port.

import test from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { existsSync, readFileSync, mkdtempSync, rmSync } from "node:fs";
import { createRequire, syncBuiltinESMExports } from "node:module";
import { homedir, tmpdir } from "node:os";
import { join, sep } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

import { TuiMirror, MAX_CAPTURES, AnsiParser, Screen, Capture } from "./tui.mjs";

const HARMLESS_BIN = "/usr/bin/true";

function makeMirror() {
  return new TuiMirror({ bin: HARMLESS_BIN });
}

test("pollFor keys one capture per cell and echoes the cell in the payload", (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  const a = m.pollFor("run-a", "ses_a", "http://127.0.0.1:9001", "pw");
  const b = m.pollFor("run-b", "ses_b", "http://127.0.0.1:9002", "pw");

  assert.equal(a.cell, "run-a");
  assert.equal(b.cell, "run-b");
  assert.equal(a.session_id, "ses_a");
  assert.equal(b.session_id, "ses_b");
  assert.equal(m.captures.size, 2);
  assert.notEqual(m.captures.get("run-a"), m.captures.get("run-b"));
  // Each capture belongs to its own cell (the serve URL lives in its spec now).
  assert.equal(m.captures.get("run-a").sessionId, "ses_a");
  assert.equal(m.captures.get("run-b").sessionId, "ses_b");
});

test("pollFor replaces the capture when a cell's sessionId changes", (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  m.pollFor("run-a", "ses_old", "http://127.0.0.1:9001", "pw");
  const old = m.captures.get("run-a");
  const res = m.pollFor("run-a", "ses_new", "http://127.0.0.1:9001", "pw");

  assert.equal(m.captures.size, 1);
  assert.notEqual(m.captures.get("run-a"), old);
  assert.equal(old.detached, true, "old capture was stopped");
  assert.equal(res.session_id, "ses_new");
  assert.equal(res.cell, "run-a");
});

test("pollFor without a sessionId reports not-running with the cell", (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  const res = m.pollFor("run-a", null, "http://127.0.0.1:9001", "pw");
  assert.equal(res.running, false);
  assert.equal(res.cell, "run-a");
  assert.equal(res.session_id, null);
  assert.equal(m.captures.size, 0);
});

test("pollFor without a serve URL attaches nothing — there is no default port", (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  const res = m.pollFor("run-a", "ses_a", null, "pw");
  assert.equal(res.running, false);
  assert.match(res.reason, /not published its serve address/);
  assert.equal(m.captures.size, 0);
});

test("captures are bounded by MAX_CAPTURES with LRU eviction", (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  for (let i = 0; i < MAX_CAPTURES; i++) {
    m.pollFor(`run-${i}`, `ses_${i}`, `http://127.0.0.1:${9100 + i}`, "pw");
  }
  assert.equal(m.captures.size, MAX_CAPTURES);

  // Touch run-0 so run-1 becomes the least-recently-used, then overflow by one.
  m.pollFor("run-0", "ses_0", "http://127.0.0.1:9100", "pw");
  const evicted = m.captures.get("run-1");
  m.pollFor("run-overflow", "ses_x", "http://127.0.0.1:9999", "pw");

  assert.equal(m.captures.size, MAX_CAPTURES, "map stays at the bound");
  assert.equal(m.captures.has("run-overflow"), true);
  assert.equal(m.captures.has("run-0"), true, "recently polled capture survives");
  assert.equal(m.captures.has("run-1"), false, "LRU capture was evicted");
  assert.equal(evicted.detached, true, "evicted capture was stopped");
});

test("shutdown stops every capture", (t) => {
  const m = makeMirror();
  m.pollFor("run-a", "ses_a", "http://127.0.0.1:9001", "pw");
  m.pollFor("run-b", "ses_b", "http://127.0.0.1:9002", "pw");
  const captures = [...m.captures.values()];

  m.shutdown();
  assert.equal(m.captures.size, 0);
  for (const c of captures) assert.equal(c.detached, true);
});

// ── the 2.7.0 mirror: `--server`, isolated HOME, password ──────────────────

test("the mirror opens the cell's session with the cell's own password", (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  m.pollFor("run-a", "ses_a", "http://127.0.0.1:9123", "pw-a");
  m.pollFor("run-b", "ses_b", "http://127.0.0.1:9124", "pw-b");
  const a = m.captures.get("run-a");
  assert.equal(
    a.command,
    `stty -echo -echoctl rows 40 cols 130 2>/dev/null; exec '${HARMLESS_BIN}' --server 'http://127.0.0.1:9123' --session 'ses_a'`,
  );
  // Every cell's serve asks for a password of its own: one for all signs in to none.
  assert.deepEqual([a.env.OPENCODE_PASSWORD, a.env.OPENCODE_SERVER_PASSWORD], ["pw-a", "pw-a"]);
  assert.equal(m.captures.get("run-b").env.OPENCODE_PASSWORD, "pw-b");
  assert.ok(!a.command.includes("pw-a"), "the password is not on the command line");
});

test("an inherited env password can never supply the mirror's password", (t) => {
  // No environment path may supply the password: the capture's password is the
  // cell's own (from the run's serve-password side file), and mirrorEnv is spread
  // AFTER ...process.env so OPENCODE_PASSWORD/OPENCODE_SERVER_PASSWORD from the
  // parent are always overwritten.
  const WRONG = "env-password-must-never-be-used";
  const CELL_PW = "cell-own-password";
  const saved = {
    OPENCODE_PASSWORD: process.env.OPENCODE_PASSWORD,
    OPENCODE_SERVER_PASSWORD: process.env.OPENCODE_SERVER_PASSWORD,
  };
  t.after(() => {
    for (const [k, v] of Object.entries(saved)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  });
  process.env.OPENCODE_PASSWORD = WRONG;
  process.env.OPENCODE_SERVER_PASSWORD = WRONG;

  const m = makeMirror();
  t.after(() => m.shutdown());

  m.pollFor("run-a", "ses_a", "http://127.0.0.1:9123", CELL_PW);
  const c = m.captures.get("run-a");
  assert.deepEqual(
    [c.env.OPENCODE_PASSWORD, c.env.OPENCODE_SERVER_PASSWORD],
    [CELL_PW, CELL_PW],
    "the spawned child env carries the CELL's password, not the inherited env value",
  );
  assert.notEqual(c.env.OPENCODE_PASSWORD, WRONG);
  assert.notEqual(c.env.OPENCODE_SERVER_PASSWORD, WRONG);
  assert.equal(
    c.command,
    `stty -echo -echoctl rows 40 cols 130 2>/dev/null; exec '${HARMLESS_BIN}' --server 'http://127.0.0.1:9123' --session 'ses_a'`,
  );
  assert.ok(!c.command.includes(WRONG), "the env password never reaches the command line");
  assert.ok(!c.command.includes(CELL_PW), "nor does the cell's password — it goes only via the child env");
});

test("without a password nothing is attached, and it says so", (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  const res = m.pollFor("run-a", "ses_a", "http://127.0.0.1:9123", null);
  assert.equal(res.running, false);
  assert.match(res.reason, /not published its serve password/);
  assert.equal(m.captures.size, 0);
});

test("a capture gets a throw-away home, never the user's own", async (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  m.pollFor("run-a", "ses_a", "http://127.0.0.1:9123", "pw");
  const c = m.captures.get("run-a");
  assert.ok(c.env.HOME.startsWith(join(tmpdir(), "opendyno-mirror-")), c.env.HOME);
  assert.notEqual(c.env.HOME, homedir());
  for (const name of ["XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "OPENCODE_CONFIG_DIR"]) {
    assert.ok(c.env[name].startsWith(c.env.HOME + sep), `${name} is under the mirror's home`);
  }
  // 2.7.0 breaks on an empty OPENCODE_CONFIG_DIR.
  assert.ok(readFileSync(join(c.env.OPENCODE_CONFIG_DIR, "opencode.json"), "utf8").trim());
  for (let i = 0; i < 100 && !c.exited; i += 1) await sleep(20);
  assert.ok(c.exited, "the stand-in client ends at once");
  assert.equal(existsSync(c.env.HOME), false, "the home goes with the capture");
});

// ── ANSI parser hardening for real 2.7.0 output ────────────────────────────

function rowTexts(screen) {
  return screen.serialise().map((runs) => runs.map((r) => r.t).join("").trimEnd());
}

test("parser discards OSC/DCS/kitty APC and private/`>` CSI without literal garbage", () => {
  const screen = new Screen(4, 20);
  const p = new AnsiParser(screen);
  p.write(
    "\x1b]0;title\x07\x1b]10;?\x1b\\\x1b]11;rgb:0/0/0\x1b\\" +
      "\x1bP+q544e\x1b\\" +
      "\x1b_Gi=1;AAAA\x1b\\" + // kitty graphics APC (ST-terminated)
      "\x1b[?2026h\x1b[?2027$p\x1b[?2004h" +
      "\x1b[>4;0m\x1b[>4;1m" +
      "\x1b[2;3Hok",
  );
  assert.equal(rowTexts(screen)[1], "  ok");
  assert.equal(rowTexts(screen).join("").trim(), "ok");
});

test("parser handles insert/delete line and char, scroll up/down", () => {
  const screen = new Screen(4, 10);
  const p = new AnsiParser(screen);
  p.write("\x1b[1;1Ha\x1b[2;1Hb\x1b[3;1Hc\x1b[4;1Hd");
  p.write("\x1b[2;1H\x1b[L"); // insert one line at row 2
  assert.deepEqual(rowTexts(screen), ["a", "", "b", "c"]);
  p.write("\x1b[M"); // delete one line at row 2
  assert.deepEqual(rowTexts(screen), ["a", "b", "c", ""]);

  const chars = new Screen(2, 10);
  const pc = new AnsiParser(chars);
  pc.write("\x1b[1;1Habcd\x1b[1;2H\x1b[2@"); // insert 2 chars at col 2
  assert.equal(rowTexts(chars)[0], "a  bcd");
  pc.write("\x1b[2P"); // delete 2 chars at col 2
  assert.equal(rowTexts(chars)[0], "abcd");

  const scroll = new Screen(3, 10);
  const ps = new AnsiParser(scroll);
  ps.write("\x1b[1;1Ha\x1b[2;1Hb\x1b[3;1Hc\x1b[S"); // scroll up 1
  assert.deepEqual(rowTexts(scroll), ["b", "c", ""]);
  ps.write("\x1b[T"); // scroll down 1
  assert.deepEqual(rowTexts(scroll), ["", "b", "c"]);
});

test("parser stores the scroll region and applies it to cursor row movement", () => {
  const screen = new Screen(5, 10);
  const p = new AnsiParser(screen);
  p.write("\x1b[1;1Htop\x1b[5;1Hbot");
  p.write("\x1b[2;4r"); // scroll region rows 2..4, cursor homes there (row index 1, col 0)
  p.write("x");
  p.write("\x1b[Ey"); // CNL → next row in region, col 0
  p.write("\x1b[Fz"); // CPL → previous row in region, col 0 (overwrites x)
  p.write("\x1b[9B\x1b[1Gq"); // B clamps to the region bottom (row index 3)
  const rows = rowTexts(screen);
  assert.equal(rows[0], "top");
  assert.equal(rows[1], "z");
  assert.equal(rows[2], "y");
  assert.equal(rows[3], "q");
  assert.equal(rows[4], "bot", "rows outside the region are untouched");
});

// ── A capture that exits on its own is retried (2026-09-23, s0001) ────────
// s0001's mirror attached before its serve port answered, exited 1, and the
// dead capture was reused for the rest of the run. These drive the backoff with
// an explicit clock; /usr/bin/true exits at once, standing in for that client.

import { TUI_RETRY_DELAYS_MS } from "./tui.mjs";

function exitedCapture(t) {
  const m = makeMirror();
  t.after(() => m.shutdown());
  m.pollFor("run-x", "ses-x", "http://127.0.0.1:1", "pw");
  const c = m.captures.get("run-x");
  c.child = null;
  c.exited = { code: 1, signal: null, at: 1_000 };
  return c;
}

test("an exited capture reads 'reconnecting' and is restarted once its backoff passes", (t) => {
  const c = exitedCapture(t);
  assert.equal(c.read().status, "reconnecting");
  assert.equal(c.retryIfDue(1_000 + TUI_RETRY_DELAYS_MS[0] - 1), false, "not before the backoff");
  assert.equal(c.retryIfDue(1_000 + TUI_RETRY_DELAYS_MS[0]), true);
  assert.equal(c.retries, 1);
  assert.equal(c.exited, null, "a fresh attach is under way");
  assert.equal(c.lastExit.code, 1, "the exit that caused it is kept");
});

test("after the last retry it stays exited and says it gave up", (t) => {
  const c = exitedCapture(t);
  c.retries = TUI_RETRY_DELAYS_MS.length;
  assert.equal(c.retryIfDue(10_000_000), false);
  const r = c.read();
  assert.equal(r.status, "exited");
  assert.match(r.reason, /gave up after 5 retries/);
});

test("a capture torn down with its cell is never restarted", (t) => {
  const c = exitedCapture(t);
  c.detached = true;
  assert.equal(c.retryIfDue(10_000_000), false);
  assert.equal(c.read().status, "detached");
});

test("a cell that is not running is never attached, and an old capture of it stops", (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());
  m.pollFor("run-a", "ses_a", "http://127.0.0.1:9001", "pw");
  assert.equal(m.captures.size, 1);
  const res = m.notRunning("run-a", "ses_a");
  assert.equal(res.running, false);
  assert.equal(res.frame, null);
  assert.match(res.reason, /not running/);
  assert.equal(m.captures.size, 0, "the capture of a finished cell is stopped, not retried");
});

// ── the generic CaptureSpec path: container argv, stdin, cleanup, swap ──────

/** A generic spec; prepare is synchronous so the capture is ready on return. */
function makeSpec({ argv, refresh, onCleanup } = {}) {
  const spec = {
    target: "host",
    prepare: () => ({
      argv: argv ?? ["-q", "/dev/null", "sh", "-c", "true"],
      env: process.env,
      home: null,
      cleanup: async () => { onCleanup?.(); },
    }),
  };
  if (refresh) spec.refresh = refresh;
  return spec;
}

test("pollFor runs a container capture via the spec's argv", async (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  const spec = {
    target: "container",
    prepare: async () => ({
      argv: ["-q", "/dev/null", "docker", "exec", "-it", "c1", "sh", "-c", "true"],
      env: process.env,
      home: null,
      cleanup: async () => {},
    }),
    refresh: async () => ({ changed: false }),
  };
  m.pollFor("cell-1", spec, "ses_c");
  await sleep(0);

  const c = m.captures.get("cell-1");
  assert.ok(c, "the capture was created for the cell");
  assert.equal(c.spec.target, "container", "the spec says where the process runs");
  assert.equal(c.argv[2], "docker", "argv is handed straight to script — the in-container client");
  assert.equal(c.command, null, "no host `sh -c` command shape for a container capture");
  assert.equal(c.sessionId, "ses_c");
});

test("stdin is ignored: the capture spawns fd 0 from /dev/null (no open pipe)", (t) => {
  const require = createRequire(import.meta.url);
  const cp = require("node:child_process");
  const orig = cp.spawn;
  const calls = [];
  cp.spawn = (...args) => { calls.push(args); return orig(...args); };
  syncBuiltinESMExports();
  t.after(() => { cp.spawn = orig; syncBuiltinESMExports(); });

  const m = makeMirror();
  t.after(() => m.shutdown());

  m.pollFor("run-a", "ses_a", "http://127.0.0.1:9001", "pw");
  const c = m.captures.get("run-a");
  assert.ok(c.child, "the capture spawned a child");
  assert.equal(c.child.stdin, null, "the child has no writable stdin (fd 0 is /dev/null)");
  assert.equal(c.child.stdio[0], null, "fd 0 is ignored, not a pipe");
  const call = calls.find(([cmd]) => cmd === "script");
  assert.ok(call, "the capture spawned through script");
  assert.deepEqual(call[2].stdio, ["ignore", "pipe", "pipe"]);
});

/** Concatenate every run's text across all rows of a capture's frame. */
function frameText(cap) {
  return cap.read().frame.map((runs) => runs.map((run) => run.t).join("")).join("\n");
}

test("a multi-byte char split across chunks decodes without replacement chars (parser + frame)", async (t) => {
  const require = createRequire(import.meta.url);
  const cp = require("node:child_process");
  const orig = cp.spawn;
  let fake = null;
  cp.spawn = () => {
    fake = new EventEmitter();
    fake.stdout = new EventEmitter();
    fake.stderr = new EventEmitter();
    fake.stdin = { write() { throw new Error("stdin must never be written"); }, end() {} };
    fake.kill = () => {};
    fake.stdio = ["ignore", "pipe", "pipe"];
    return fake;
  };
  syncBuiltinESMExports();
  t.after(() => { cp.spawn = orig; syncBuiltinESMExports(); });

  const spec = {
    target: "host",
    prepare: () => ({
      argv: ["-q", "/dev/null", "sh", "-c", "true"],
      env: {},
      home: null,
      cleanup: () => {},
    }),
  };

  const cases = [
    { label: "box-drawing", text: "─".repeat(5) },
    { label: "emoji", text: "😀" },
  ];
  for (const { label, text } of cases) {
    const buf = Buffer.from(text, "utf8");
    for (let split = 0; split <= buf.length; split += 1) {
      const cap = new Capture({
        key: `k-${label}-${split}`,
        sessionId: "s",
        captureSpec: spec,
        bin: "/usr/bin/true",
      });
      await cap.start();
      const child = fake;
      assert.ok(child, `${label} split=${split}: the capture spawned a child`);
      child.stdout.emit("data", buf.subarray(0, split));
      child.stdout.emit("data", buf.subarray(split));
      child.emit("exit", 0, null);
      const out = frameText(cap);
      assert.ok(
        !out.includes("\uFFFD"),
        `${label} split=${split}: decoded text contains a replacement char: ${JSON.stringify(out.slice(0, 120))}`,
      );
      assert.ok(
        out.includes(text),
        `${label} split=${split}: the intact string is not in the frame: ${JSON.stringify(out.slice(0, 120))}`,
      );
    }
  }
});

test("the capture never writes a byte to stdin", async (t) => {
  const require = createRequire(import.meta.url);
  const cp = require("node:child_process");
  const orig = cp.spawn;
  let fake = null;
  cp.spawn = () => {
    fake = new EventEmitter();
    fake.stdout = new EventEmitter();
    fake.stderr = new EventEmitter();
    fake.stdin = {
      write() { throw new Error("stdin must never be written"); },
      end() {},
    };
    fake.kill = () => {};
    fake.stdio = ["ignore", "pipe", "pipe"];
    return fake;
  };
  syncBuiltinESMExports();
  t.after(() => { cp.spawn = orig; syncBuiltinESMExports(); });

  const cap = new Capture({
    key: "k",
    sessionId: "s",
    captureSpec: {
      target: "host",
      prepare: () => ({
        argv: ["-q", "/dev/null", "sh", "-c", "true"],
        env: {},
        home: null,
        cleanup: () => {},
      }),
    },
    bin: "/usr/bin/true",
  });
  await cap.start();
  fake.stdout.emit("data", Buffer.from("never written to stdin", "utf8"));
  fake.emit("exit", 0, null);
  const out = frameText(cap);
  assert.match(out, /never written to stdin/);
});

test("a leading ^D pty-echo is stripped before the parser (never screen content)", async (t) => {
  const require = createRequire(import.meta.url);
  const cp = require("node:child_process");
  const orig = cp.spawn;
  let fake = null;
  cp.spawn = () => {
    fake = new EventEmitter();
    fake.stdout = new EventEmitter();
    fake.stderr = new EventEmitter();
    fake.stdin = { write() { throw new Error("stdin must never be written"); }, end() {} };
    fake.kill = () => {};
    fake.stdio = ["ignore", "pipe", "pipe"];
    return fake;
  };
  syncBuiltinESMExports();
  t.after(() => { cp.spawn = orig; syncBuiltinESMExports(); });

  const cap = new Capture({
    key: "k",
    sessionId: "s",
    captureSpec: {
      target: "host",
      prepare: () => ({ argv: ["-q", "/dev/null", "sh", "-c", "true"], env: {}, home: null, cleanup: () => {} }),
    },
    bin: "/usr/bin/true",
  });
  await cap.start();
  // macOS `script` writes a leading `^D\b\b` when its stdin is /dev/null.
  fake.stdout.emit("data", Buffer.from("^D\b\b", "utf8"));
  fake.emit("exit", 0, null);
  const out = frameText(cap);
  assert.ok(!out.includes("^D"), `frame leaked ^D: ${JSON.stringify(out)}`);
});

test("a real script pty capture leaves no ^D in the frame (filtered end-to-end)", async (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());
  m.pollFor("run-x", "ses_x", "http://127.0.0.1:9001", "pw");
  const c = m.captures.get("run-x");
  for (let i = 0; i < 200 && !c.exited; i += 1) await sleep(25);
  assert.ok(c.exited, "the harmless capture exited");
  const out = frameText(c);
  assert.ok(!out.includes("^D"), `frame leaked ^D: ${JSON.stringify(out)}`);
});

test("cleanup runs on stop", async (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  let cleanups = 0;
  const spec = makeSpec({ onCleanup: () => { cleanups += 1; } });
  m.pollFor("cell-1", spec, "ses_c");
  const c = m.captures.get("cell-1");
  assert.equal(c.detached, false);

  c.stop();
  assert.equal(c.detached, true);
  await sleep(0);
  assert.equal(cleanups, 1, "the spec's cleanup ran when the capture stopped");
});

test("cleanup runs on idle sweep", async (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  let cleanups = 0;
  const spec = makeSpec({ onCleanup: () => { cleanups += 1; } });
  m.pollFor("cell-1", spec, "ses_c");
  const c = m.captures.get("cell-1");
  c.lastPollAt = 0; // far past the idle limit

  m.sweep();
  assert.equal(m.captures.has("cell-1"), false, "the idle capture was dropped");
  assert.equal(c.detached, true);
  await sleep(0);
  assert.equal(cleanups, 1, "the spec's cleanup ran on the idle sweep");
});

test("stop removes the capture's home synchronously (no microtask deferral)", () => {
  const m = makeMirror();
  const home = mkdtempSync(join(tmpdir(), "tui-sync-home-"));
  const spec = {
    target: "host",
    prepare: () => ({
      argv: ["-q", "/dev/null", "sh", "-c", "true"],
      env: process.env,
      home,
      cleanup: () => { rmSync(home, { recursive: true, force: true }); },
    }),
  };
  m.pollFor("cell-sync", spec, "ses_c");
  const c = m.captures.get("cell-sync");
  assert.ok(c, "capture created");
  c.stop();
  // No await, no sleep: the cleanup must already have run.
  assert.equal(existsSync(home), false, "the home was removed synchronously on stop");
});

test("shutdown (the exit-hook path) removes every capture's home synchronously", () => {
  const m = makeMirror();
  const homes = [mkdtempSync(join(tmpdir(), "tui-shutdown-home-a-")), mkdtempSync(join(tmpdir(), "tui-shutdown-home-b-"))];
  const makeSpec = (home) => ({
    target: "host",
    prepare: () => ({
      argv: ["-q", "/dev/null", "sh", "-c", "true"],
      env: process.env,
      home,
      cleanup: () => { rmSync(home, { recursive: true, force: true }); },
    }),
  });
  m.pollFor("run-a", makeSpec(homes[0]), "ses_a");
  m.pollFor("run-b", makeSpec(homes[1]), "ses_b");
  m.shutdown();
  for (const home of homes) {
    assert.equal(existsSync(home), false, "a capture's home was removed synchronously by shutdown");
  }
});

test("notRunning tears down helper-keyed captures and pending swaps under the cell", async (t) => {
  const m = makeMirror();
  t.after(() => m.shutdown());

  let cleanedCell = 0;
  let cleanedHelper = 0;
  let cleanedHelper2 = 0;
  const specA = makeSpec({ onCleanup: () => { cleanedCell += 1; } });
  const specB = makeSpec({ onCleanup: () => { cleanedHelper += 1; } });
  const specC = makeSpec({
    onCleanup: () => { cleanedHelper2 += 1; },
    refresh: async () => ({ changed: true }),
  });

  m.pollFor("cell", specA, "ses");
  m.pollFor("cell::h1", specB, "ses_h1");
  m.pollFor("cell::h2", specC, "ses_h2");
  const current = m.captures.get("cell");
  const helper = m.captures.get("cell::h1");
  const helper2 = m.captures.get("cell::h2");
  await m.reloadSweep();
  const pending = m.pending.get("cell::h2");
  assert.ok(pending, "cell::h2 has a buffered swap pending");

  const res = m.notRunning("cell", null);
  assert.equal(res.running, false);

  assert.equal(current.detached, true, "the cell's capture stopped");
  assert.equal(helper.detached, true, "a helper capture under the cell stopped");
  assert.equal(helper2.detached, true, "the helper's current capture stopped");
  assert.equal(pending.detached, true, "the helper's buffered swap stopped");
  assert.equal(m.captures.size, 0);
  assert.equal(m.pending.size, 0);
  await sleep(0);
  assert.equal(cleanedCell, 1, "the cell's spec was cleaned");
  assert.equal(cleanedHelper, 1, "the helper's spec was cleaned");
  assert.equal(cleanedHelper2, 2, "both the helper's current and pending captures were cleaned");
});

test("buffered reload keeps the current frame until the pending paints, then swaps with no blank frame", async (t) => {
  const m = makeMirror();
  clearInterval(m.sweeper); // drive the reload leg explicitly, not on the 2 s timer
  t.after(() => m.shutdown());
  const spec = makeSpec({
    argv: ["-q", "/dev/null", "sh", "-c", "printf hello"],
    refresh: async () => ({ changed: true }),
  });

  m.pollFor("cell", spec, "ses");
  const C = m.captures.get("cell");
  assert.ok(C, "current capture exists");
  const oldFrame = C.frame;
  assert.equal(m.captures.get("cell"), C);
  assert.equal(m.pending.has("cell"), false, "no pending swap at first");

  await m.reloadSweep();
  const P = m.pending.get("cell");
  assert.ok(P, "a buffered capture is pending");
  assert.equal(m.captures.get("cell"), C, "the current frame stays up while the buffer paints");

  // Simulate the pending capture finishing its first paint and going quiet.
  P.child?.stdout.removeAllListeners("data");
  P.parser.write("hello");
  P.bytes = 5;
  P.lastReadAt = 0; // longer ago than RELOAD_QUIESCE_MS
  assert.equal(P.firstPaintComplete(Date.now()), true);

  await m.reloadSweep();
  assert.equal(m.captures.get("cell"), P, "the buffered screen was swapped in");
  assert.equal(m.pending.has("cell"), false, "the pending entry is gone");
  assert.equal(C.detached, true, "the old capture was stopped");
  assert.equal(P.detached, false, "the buffered capture is now current");

  // The old capture's screen must never be rendered after the swap.
  C.read = () => { throw new Error("the old capture was read after the swap"); };
  const res = m.pollFor("cell", spec, "ses");
  assert.ok(Array.isArray(res.frame), "the frame is never null or cleared");
  assert.notEqual(res.frame, oldFrame, "the old capture's frame is not shown");
  assert.equal(res.frame, P.frame, "the pending capture's frame is the view now");
  const row0 = res.frame[0].map((r) => r.t).join("");
  assert.match(row0, /hello/, "the swapped-in frame is the painted buffer, not a blank screen");
});

test("a pending capture that never paints is abandoned and the current frame stays", async (t) => {
  const m = makeMirror();
  clearInterval(m.sweeper);
  t.after(() => m.shutdown());
  const spec = makeSpec({
    argv: ["-q", "/dev/null", "sh", "-c", "printf hello"],
    refresh: async () => ({ changed: true }),
  });

  m.pollFor("cell", spec, "ses");
  const C = m.captures.get("cell");
  assert.ok(C, "current capture exists");

  await m.reloadSweep();
  const P = m.pending.get("cell");
  assert.ok(P, "a buffered capture is pending");

  // It never paints, and its buffering start is older than the first-paint timeout.
  P.child?.stdout.removeAllListeners("data");
  P.bytes = 0;
  P.lastReadAt = null;
  P.lastPollAt = 0; // farther back than TUI_FIRST_PAINT_TIMEOUT_MS
  assert.equal(P.firstPaintComplete(Date.now()), false);

  await m.reloadSweep();
  assert.equal(m.pending.has("cell"), false, "the silent pending capture was dropped");
  assert.equal(m.captures.get("cell"), C, "the current capture stays up");
  assert.equal(P.detached, true, "the abandoned pending capture was stopped");
  assert.equal(C.detached, false, "the current capture was not disturbed");

  const res = m.pollFor("cell", spec, "ses");
  assert.ok(Array.isArray(res.frame), "the current frame is still shown (non-null)");
  assert.deepEqual(res.frame, C.frame);
});
