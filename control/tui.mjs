// TUI MIRROR — read-only capture of a board cell's screen.
//
// No screen endpoint returns what the terminal actually shows, so a capture
// runs the client the screen contract (screens.mjs) hands it in a pseudo-
// terminal and interprets what it paints. Strictly read-only: nothing is ever
// written to the PTY (a keystroke could submit a prompt or abort a live cell).
// A second client is a second view with its own scroll position, not a
// screen-share. A capture that writes files runs under a throw-away home of
// its own, so it can never touch the operator's state. Unimplemented
// sequences are skipped, never printed. The capture starts on demand and stops
// itself when nothing has polled it for a while. What to run, where, and how
// to clean it up is the CaptureSpec's business; this module executes whatever
// spec it is given.

import { spawn } from "node:child_process";
import { dirname, join } from "node:path";
import { StringDecoder } from "node:string_decoder";
import { fileURLToPath } from "node:url";

import { opencodeCapture } from "./screens.mjs";

// The mirror-home helpers moved to screens.mjs (the contract owns every
// harness-specific detail); kept exported here for existing importers.
export { makeMirrorHome, mirrorEnv, mirrorCommand } from "./screens.mjs";

/** Fixed grid, so the board gets a predictable frame shape. */
const TUI_ROWS = 40;
const TUI_COLS = 130;

/**
 * How long a capture survives with no reader. Must exceed first paint (~10s),
 * or the capture is killed just before it renders.
 */
const TUI_IDLE_STOP_MS = 30000;

/** No first byte after this long is a real fault, and reported as one. */
const TUI_FIRST_PAINT_TIMEOUT_MS = 25000;

/**
 * A buffered reload whose client has painted must then go quiet this long
 * before it is swapped in, so its alt-screen/clear preamble never flashes on
 * the board.
 */
const RELOAD_QUIESCE_MS = 300;

// ── A CAPTURE THAT EXITS IS RETRIED, A FEW TIMES ────────────────────────────
//
// Measured 2026-09-23, N=8 batch: s0001's mirror attached 3.5s after its
// cell.start, before its serve port answered; the attach client printed
// "Unable to connect" and exited 1. The dead capture then stayed in the map —
// pollFor reuses a capture while its session id is unchanged, and the idle
// sweep never fires on a card being watched — so that one cell showed
// "capture client exited" for the rest of the run while the other seven were
// live. A capture that exits on its own (not torn down with its cell) is
// restarted after a backoff; after the last attempt it stays exited and says so.
export const TUI_RETRY_DELAYS_MS = [2000, 4000, 8000, 16000, 30000];

/**
 * Bound on concurrent captures (one per mirrored cell). Each capture holds a
 * PTY child process, so the map is capped: past this many, the least-recently
 * polled capture is stopped and dropped (Map insertion order is the LRU order —
 * every poll re-inserts its key at the end).
 */
export const MAX_CAPTURES = 16;

// The bench's own attach client, at the worker's pinned version
// (scripts/install_attach_client.py). Never the host's installed copy: that is
// the operator's, upgraded on its own schedule, and may not speak the protocol
// this bench pins.
const DEFAULT_ATTACH_BIN = join(
  dirname(fileURLToPath(import.meta.url)), "..", ".attach-client", "opencode",
);

// ── the screen ───────────────────────────────────────────────────────────────

/** A cursor-addressable cell grid, style per cell (CUP can paint anywhere). */
export class Screen {
  constructor(rows = TUI_ROWS, cols = TUI_COLS) {
    this.rows = rows;
    this.cols = cols;
    this.row = 0;
    this.col = 0;
    this.fg = null;
    this.bg = null;
    this.bold = false;
    this.dirty = true;
    this.scrollTop = 0;
    this.scrollBottom = rows - 1;
    this.cells = new Array(rows * cols);
    this.clear();
  }

  clear() {
    for (let i = 0; i < this.cells.length; i += 1) {
      this.cells[i] = { ch: " ", fg: null, bg: null, bold: false };
    }
    this.dirty = true;
  }

  blankRow(row) {
    const base = row * this.cols;
    for (let c = 0; c < this.cols; c += 1) {
      this.cells[base + c] = { ch: " ", fg: null, bg: null, bold: false };
    }
  }

  /** Copy a row's cells as fresh objects: cells are mutated in place by put(). */
  copyRow(dst, src) {
    const d = dst * this.cols;
    const s = src * this.cols;
    for (let c = 0; c < this.cols; c += 1) {
      this.cells[d + c] = { ...this.cells[s + c] };
    }
  }

  insertLines(at, count) {
    if (at < this.scrollTop || at > this.scrollBottom) return;
    const n = Math.max(1, Math.min(count, this.scrollBottom - at + 1));
    for (let r = this.scrollBottom; r >= at + n; r -= 1) this.copyRow(r, r - n);
    for (let r = at; r < at + n; r += 1) this.blankRow(r);
    this.dirty = true;
  }

  deleteLines(at, count) {
    if (at < this.scrollTop || at > this.scrollBottom) return;
    const n = Math.max(1, Math.min(count, this.scrollBottom - at + 1));
    for (let r = at; r <= this.scrollBottom - n; r += 1) this.copyRow(r, r + n);
    for (let r = this.scrollBottom - n + 1; r <= this.scrollBottom; r += 1) this.blankRow(r);
    this.dirty = true;
  }

  scrollUp(count) {
    const top = this.scrollTop;
    const bottom = this.scrollBottom;
    const n = Math.max(1, Math.min(count, bottom - top + 1));
    for (let r = top; r <= bottom - n; r += 1) this.copyRow(r, r + n);
    for (let r = bottom - n + 1; r <= bottom; r += 1) this.blankRow(r);
    this.dirty = true;
  }

  scrollDown(count) {
    const top = this.scrollTop;
    const bottom = this.scrollBottom;
    const n = Math.max(1, Math.min(count, bottom - top + 1));
    for (let r = bottom; r >= top + n; r -= 1) this.copyRow(r, r - n);
    for (let r = top; r < top + n; r += 1) this.blankRow(r);
    this.dirty = true;
  }

  insertChars(count) {
    if (this.row < 0 || this.row >= this.rows) return;
    const n = Math.max(1, Math.min(count, this.cols - this.col));
    const base = this.row * this.cols;
    for (let c = this.cols - 1; c >= this.col + n; c -= 1) {
      this.cells[base + c] = { ...this.cells[base + c - n] };
    }
    for (let c = this.col; c < this.col + n; c += 1) {
      this.cells[base + c] = { ch: " ", fg: null, bg: null, bold: false };
    }
    this.dirty = true;
  }

  deleteChars(count) {
    if (this.row < 0 || this.row >= this.rows) return;
    const n = Math.max(1, Math.min(count, this.cols - this.col));
    const base = this.row * this.cols;
    for (let c = this.col; c < this.cols - n; c += 1) {
      this.cells[base + c] = { ...this.cells[base + c + n] };
    }
    for (let c = this.cols - n; c < this.cols; c += 1) {
      this.cells[base + c] = { ch: " ", fg: null, bg: null, bold: false };
    }
    this.dirty = true;
  }

  /** Cursor rows moved by relative sequences stay inside the scroll region. */
  clampRow(row) {
    return Math.max(this.scrollTop, Math.min(this.scrollBottom, row));
  }

  put(ch) {
    if (this.row < 0 || this.row >= this.rows) return;
    if (this.col < 0 || this.col >= this.cols) return;
    const cell = this.cells[this.row * this.cols + this.col];
    cell.ch = ch;
    cell.fg = this.fg;
    cell.bg = this.bg;
    cell.bold = this.bold;
    this.col += 1;
    this.dirty = true;
  }

  /** Rows of runs: adjacent same-style cells collapse into one run. */
  serialise() {
    const out = [];
    for (let r = 0; r < this.rows; r += 1) {
      const runs = [];
      let cur = null;
      for (let c = 0; c < this.cols; c += 1) {
        const cell = this.cells[r * this.cols + c];
        if (cur && cur.fg === cell.fg && cur.bg === cell.bg && cur.bold === cell.bold) {
          cur.t += cell.ch;
        } else {
          cur = { t: cell.ch, fg: cell.fg, bg: cell.bg, bold: cell.bold };
          runs.push(cur);
        }
      }
      // Trailing blank space is dropped.
      while (runs.length && runs[runs.length - 1].t.trim() === "" && runs[runs.length - 1].bg === null) {
        runs.pop();
      }
      out.push(runs);
    }
    return out;
  }
}

// ── the parser ───────────────────────────────────────────────────────────────

/**
 * Feed bytes, mutate the screen. A PTY read can split an escape sequence, so a
 * partial one is kept for the next chunk.
 */
export class AnsiParser {
  constructor(screen) {
    this.s = screen;
    this.pending = "";
  }

  write(str) {
    const buf = this.pending + str;
    this.pending = "";
    let i = 0;
    while (i < buf.length) {
      const ch = buf[i];

      if (ch !== "\x1b") {
        i += this.text(buf, i);
        continue;
      }

      // An ESC at the very end of a chunk is an incomplete sequence.
      if (i + 1 >= buf.length) { this.pending = buf.slice(i); return; }

      const next = buf[i + 1];

      if (next === "[") {
        // CSI = ESC [ params intermediates final. The intermediate bytes matter:
        // DECRQM (`ESC[?2026$p`) carries `$`, and missing it once swallowed the whole
        // stream as one incomplete sequence.
        const m = /^\x1b\[([0-9;:?<>!]*)([ -\/]*)([@-~])/.exec(buf.slice(i));
        if (!m) {
          // Incomplete only if it could still become valid; bounded.
          if (buf.length - i < 32) { this.pending = buf.slice(i); return; }
          i += 2;
          continue;
        }
        // Sequences with intermediates are queries/reports: ignore.
        if (m[2]) { i += m[0].length; continue; }
        this.csi(m[1], m[3]);
        i += m[0].length;
        continue;
      }

      // OSC/DCS/SOS/PM/APC (terminated by BEL or ST) paint nothing: discard.
      // Kitty graphics use APC (`ESC _ G ... ST`), so this drops them whole.
      if (next === "]" || next === "P" || next === "X" || next === "_" || next === "^") {
        const rest = buf.slice(i);
        const end = /\x07|\x1b\\/.exec(rest);
        if (!end) { this.pending = rest; return; }
        i += end.index + end[0].length;
        continue;
      }

      // Two-byte escapes (charset selection, keypad mode). No visual effect.
      if (next === "(" || next === ")" || next === "=" || next === ">" || next === "<") {
        i += 2;
        continue;
      }

      i += 1;
    }
  }

  /** Consume a run of printable text, honouring the control chars that matter. */
  text(buf, i) {
    const ch = buf[i];
    if (ch === "\n") { this.s.row += 1; this.s.col = 0; return 1; }
    if (ch === "\r") { this.s.col = 0; return 1; }
    if (ch === "\t") { this.s.col = Math.min(this.s.cols - 1, (Math.floor(this.s.col / 8) + 1) * 8); return 1; }
    if (ch === "\b") { this.s.col = Math.max(0, this.s.col - 1); return 1; }
    if (ch === "\x07") return 1;
    if (ch < " ") return 1;
    this.s.put(ch);
    return 1;
  }

  csi(params, final) {
    const s = this.s;
    // DEC private (`?`), modifyOtherKeys (`>4;0m`/`>4;1m`), `=` and `<` forms
    // paint nothing — never feed them to sgr().
    if (params.startsWith("?") || params.startsWith(">") || params.startsWith("<") || params.startsWith("=")) return;
    const nums = params.split(";").map((x) => (x === "" ? null : Number.parseInt(x, 10)));
    const n = (idx, dflt) => (Number.isFinite(nums[idx]) ? nums[idx] : dflt);

    switch (final) {
      case "H": case "f": // CUP — the workhorse: 1-based row;col
        s.row = n(0, 1) - 1;
        s.col = n(1, 1) - 1;
        return;
      case "A": s.row = s.clampRow(s.row - n(0, 1)); return;
      case "B": s.row = s.clampRow(s.row + n(0, 1)); return;
      case "C": s.col = Math.min(s.cols - 1, s.col + n(0, 1)); return;
      case "D": s.col = Math.max(0, s.col - n(0, 1)); return;
      case "E": s.row = s.clampRow(s.row + n(0, 1)); s.col = 0; return; // CNL
      case "F": s.row = s.clampRow(s.row - n(0, 1)); s.col = 0; return; // CPL
      case "G": s.col = n(0, 1) - 1; return;
      case "d": s.row = n(0, 1) - 1; return;
      case "L": s.insertLines(s.row, n(0, 1)); return; // IL
      case "M": s.deleteLines(s.row, n(0, 1)); return; // DL
      case "S": s.scrollUp(n(0, 1)); return; // SU
      case "T": s.scrollDown(n(0, 1)); return; // SD
      case "@": s.insertChars(n(0, 1)); return; // ICH
      case "P": s.deleteChars(n(0, 1)); return; // DCH
      case "r": { // DECSTBM — set scroll region, cursor homes to its top
        const top = n(0, 1);
        const bottom = n(1, s.rows);
        if (top >= 1 && bottom > top && bottom <= s.rows) {
          s.scrollTop = top - 1;
          s.scrollBottom = bottom - 1;
        } else {
          s.scrollTop = 0;
          s.scrollBottom = s.rows - 1;
        }
        s.row = s.scrollTop;
        s.col = 0;
        return;
      }
      case "J": { // ED
        const mode = n(0, 0);
        if (mode === 2 || mode === 3) { s.clear(); return; }
        const from = mode === 0 ? s.row * s.cols + s.col : 0;
        const to = mode === 0 ? s.cells.length : s.row * s.cols + s.col;
        for (let k = from; k < to; k += 1) s.cells[k] = { ch: " ", fg: null, bg: null, bold: false };
        s.dirty = true;
        return;
      }
      case "K": { // EL
        const mode = n(0, 0);
        const start = mode === 0 ? s.col : 0;
        const end = mode === 1 ? s.col + 1 : s.cols;
        for (let c = start; c < end; c += 1) {
          if (c >= 0 && c < s.cols) s.cells[s.row * s.cols + c] = { ch: " ", fg: null, bg: null, bold: false };
        }
        s.dirty = true;
        return;
      }
      case "X": { // ECH
        const count = n(0, 1);
        for (let c = s.col; c < Math.min(s.cols, s.col + count); c += 1) {
          s.cells[s.row * s.cols + c] = { ch: " ", fg: null, bg: null, bold: false };
        }
        s.dirty = true;
        return;
      }
      case "m": this.sgr(nums); return;
      default: return; // unimplemented — skipped, never printed as literal text
    }
  }

  sgr(nums) {
    const s = this.s;
    if (!nums.length || (nums.length === 1 && (nums[0] === null || nums[0] === 0))) {
      s.fg = null; s.bg = null; s.bold = false;
      return;
    }
    for (let i = 0; i < nums.length; i += 1) {
      const v = nums[i];
      if (v === null || v === 0) { s.fg = null; s.bg = null; s.bold = false; continue; }
      if (v === 1) { s.bold = true; continue; }
      if (v === 22) { s.bold = false; continue; }
      if (v === 39) { s.fg = null; continue; }
      if (v === 49) { s.bg = null; continue; }
      // 24-bit colour (38;2;r;g;b), which is what this TUI emits.
      if ((v === 38 || v === 48) && nums[i + 1] === 2) {
        const hex = rgb(nums[i + 2], nums[i + 3], nums[i + 4]);
        if (v === 38) s.fg = hex; else s.bg = hex;
        i += 4;
        continue;
      }
      if ((v === 38 || v === 48) && nums[i + 1] === 5) {
        const hex = xterm256(nums[i + 2]);
        if (v === 38) s.fg = hex; else s.bg = hex;
        i += 2;
        continue;
      }
      if (v >= 30 && v <= 37) { s.fg = BASIC[v - 30]; continue; }
      if (v >= 40 && v <= 47) { s.bg = BASIC[v - 40]; continue; }
      if (v >= 90 && v <= 97) { s.fg = BASIC_BRIGHT[v - 90]; continue; }
      if (v >= 100 && v <= 107) { s.bg = BASIC_BRIGHT[v - 100]; continue; }
    }
  }
}

const BASIC = ["#000000", "#cc5555", "#5ad27a", "#d7b562", "#82aaff", "#c792ea", "#5fb3b3", "#aeb9cc"];
const BASIC_BRIGHT = ["#43506a", "#ff6b6b", "#7ee08f", "#ffcb6b", "#9dbcff", "#e0b0ff", "#7fd8d8", "#e6edf6"];

function rgb(r, g, b) {
  const h = (x) => Math.max(0, Math.min(255, Number.isFinite(x) ? x : 0)).toString(16).padStart(2, "0");
  return `#${h(r)}${h(g)}${h(b)}`;
}

function xterm256(i) {
  if (!Number.isFinite(i)) return null;
  if (i < 8) return BASIC[i];
  if (i < 16) return BASIC_BRIGHT[i - 8];
  if (i < 232) {
    const n = i - 16;
    const steps = [0, 95, 135, 175, 215, 255];
    return rgb(steps[Math.floor(n / 36) % 6], steps[Math.floor(n / 6) % 6], steps[n % 6]);
  }
  const g = 8 + (i - 232) * 10;
  return rgb(g, g, g);
}

// ── secrets ──────────────────────────────────────────────────────────────────

/** Keep a secret out of any status/error string the board can see. */
function maskSecret(text, secret) {
  const s = String(text ?? "");
  if (!secret) return s;
  return s.split(secret).join("***");
}

/**
 * Strip the leading pty EOF echo that macOS `script` emits when its stdin is
 * `/dev/null`: it writes the terminal's EOF char into the pty master, the line
 * discipline echoes it as a caret `^D` (0x5e 0x44), and `script` appends
 * backspaces to erase it on a real tty. That is not screen content (stdin is
 * never written), so drop a leading `^D` and any backspaces that follow it.
 */
function stripLeadingPtyEcho(text) {
  let i = 0;
  if (text.startsWith("^D")) i = 2;
  while (i < text.length && text.charCodeAt(i) === 0x08) i += 1;
  return i === 0 ? text : text.slice(i);
}

// ── the capture ──────────────────────────────────────────────────────────────

/**
 * One live capture of one session, executing the CaptureSpec its cell's screen
 * contract returned. Owns the child process, the screen, and the cleanup of
 * whatever `prepare()` created (a throw-away home, an in-container client).
 */
export class Capture {
  constructor({ key, sessionId, captureSpec, bin }) {
    this.key = key;
    this.sessionId = sessionId;
    this.spec = captureSpec;
    this.bin = bin;
    this.home = null;
    this.argv = null;
    this.command = null;
    this.env = null;
    this.cleanup = null;
    this.screen = new Screen();
    this.parser = new AnsiParser(this.screen);
    this.child = null;
    this.startedAt = null;
    this.lastReadAt = null;
    this.lastPollAt = Date.now();
    this.bytes = 0;
    this.error = null;
    this.exited = null;
    this.frame = null;
    this.detached = false;
    // Restarts after an exit (TUI_RETRY_DELAYS_MS), and the exit that caused the last one.
    this.retries = 0;
    this.lastExit = null;
  }

  /**
   * Restart a capture that exited on its own, once its backoff has passed.
   * A torn-down capture (detached) is never restarted. Returns true on restart.
   * A retry re-prepares the SAME spec, so it gets a fresh home every time.
   */
  retryIfDue(now = Date.now()) {
    if (!this.exited || this.detached || this.child) return false;
    if (this.retries >= TUI_RETRY_DELAYS_MS.length) return false;
    if (now - this.exited.at < TUI_RETRY_DELAYS_MS[this.retries]) return false;
    this.retries += 1;
    this.lastExit = { ...this.exited, error: this.error };
    this.exited = null;
    this.error = null;
    this.bytes = 0;
    this.screen = new Screen();
    this.parser = new AnsiParser(this.screen);
    this.frame = null;
    this.start();
    return true;
  }

  /** Run the spec's cleanup once (throw-away home, in-container client). */
  runCleanup() {
    const cleanup = this.cleanup;
    this.cleanup = null;
    if (!cleanup) return Promise.resolve();
    // Call synchronously: the opencode home rmSync must complete before an
    // exit/SIGINT/SIGTERM handler returns, or the throwaway home leaks (Node
    // does not drain microtasks from an `exit` handler).
    try {
      return Promise.resolve(cleanup()).catch(() => { /* best effort: leave nothing behind, never fail the read */ });
    } catch {
      return Promise.resolve();
    }
  }

  /**
   * Prepare a fresh capture from the spec and spawn it under `script` (a PTY
   * with no native dependency; stdin is ignored (/dev/null), so nothing can
   * ever reach the session — strictly read-only, nothing is ever written to
   * the PTY). The spec decides the argv, the env, and how to clean up.
   *
   * NON-async on purpose: a synchronous `prepare()` plan is applied by
   * `_applyPlan` before this returns, so a caller reading the capture right
   * after `pollFor` (no await) sees `env`/`command`/`argv`/`home`/`child`.
   * An async `prepare()` (a Promise) is still supported and applied on settle.
   * Always returns a Promise.
   */
  start() {
    if (this.child) return Promise.resolve();
    // A fresh capture is not detached.
    this.detached = false;
    let plan;
    try {
      plan = this.spec.prepare();
    } catch (err) {
      this.error = maskSecret(`could not prepare capture: ${String(err?.message ?? err)}`);
      return Promise.resolve();
    }
    if (plan && typeof plan.then === "function") {
      return Promise.resolve(plan)
        .then((p) => this._applyPlan(p))
        .catch((err) => {
          this.error = maskSecret(`could not prepare capture: ${String(err?.message ?? err)}`);
        });
    }
    this._applyPlan(plan);
    return Promise.resolve();
  }

  /**
   * Apply a plan returned by the spec's `prepare()`: validate it, release a
   * capture stopped before it spawned, record argv/env/home/cleanup/command,
   * and spawn the PTY child. Runs synchronously up to `spawn` on the sync path.
   */
  async _applyPlan(plan) {
    if (!plan || !Array.isArray(plan.argv)) {
      this.error = maskSecret("could not prepare capture: the spec returned no argv");
      return;
    }
    // Stopped while its spec was preparing: release what prepare built, never spawn.
    if (this.detached) {
      this.home = plan.home ?? null;
      this.cleanup = plan.cleanup ?? null;
      await this.runCleanup();
      return;
    }
    this.argv = plan.argv;
    this.env = plan.env;
    this.home = plan.home;
    this.cleanup = plan.cleanup ?? null;
    // Back-compat: the inner `sh -c` command when the spec spawns through
    // `script -q /dev/null sh -c <inner>` (what the board's legacy probe reads).
    this.command = (
      Array.isArray(plan.argv) &&
      plan.argv.length >= 5 &&
      plan.argv[0] === "-q" &&
      plan.argv[1] === "/dev/null" &&
      plan.argv[2] === "sh" &&
      plan.argv[3] === "-c"
    ) ? plan.argv[4] : null;
    try {
      this.child = spawn("script", this.argv, {
        stdio: ["ignore", "pipe", "pipe"],
        env: this.env,
      });
    } catch (err) {
      this.error = maskSecret(`could not spawn capture: ${String(err?.message ?? err)}`);
      void this.runCleanup();
      return;
    }

    this.startedAt = Date.now();
    // A fresh decoder per spawn: a multi-byte character can be split across
    // two stdout chunks, and decoding each chunk alone would corrupt it.
    this.decoder = new StringDecoder("utf8");
    this.stripLeadingEcho = true;

    this.child.stdout.on("data", (chunk) => {
      this.bytes += chunk.length;
      this.lastReadAt = Date.now();
      let text = this.decoder.write(chunk);
      if (this.stripLeadingEcho) {
        this.stripLeadingEcho = false;
        text = stripLeadingPtyEcho(text);
      }
      this.parser.write(text);
    });
    // stderr is for diagnosis only, never screen content.
    this.child.stderr.on("data", (chunk) => {
      const s = chunk.toString("utf8").trim();
      if (s) this.error = maskSecret(s.slice(0, 300));
    });
    this.child.on("error", (err) => {
      this.error = maskSecret(String(err?.message ?? err));
      void this.runCleanup();
    });
    this.child.on("exit", (code, signal) => {
      // Flush any character the decoder held back, so a multi-byte char
      // completed at EOF still lands in the final frame.
      const tail = this.decoder.end();
      if (tail) this.parser.write(tail);
      this.exited = { code, signal: signal ?? null, at: Date.now() };
      this.child = null;
      void this.runCleanup();
    });
  }

  stop() {
    const c = this.child;
    this.child = null;
    // Detached is set at once (the exit handler lands later), so a torn-down mirror
    // never reports live.
    this.detached = true;
    if (c) {
      // SIGTERM first so the client drops its session cleanly.
      try { c.kill("SIGTERM"); } catch { /* already gone */ }
      setTimeout(() => { try { c.kill("SIGKILL"); } catch { /* already gone */ } }, 1500);
    }
    // Release whatever the spec prepared (throw-away home, container client);
    // best effort and never blocking the caller.
    void this.runCleanup();
  }

  /**
   * Has a buffered capture finished its first paint and gone quiet? Only then
   * is its screen complete enough to swap in without a flash.
   */
  firstPaintComplete(now = Date.now()) {
    return this.bytes > 0 && (now - this.lastReadAt) >= RELOAD_QUIESCE_MS;
  }

  /** Serialise only when the screen changed since the last poll. */
  read() {
    this.lastPollAt = Date.now();
    if (this.screen.dirty || !this.frame) {
      this.frame = this.screen.serialise();
      this.screen.dirty = false;
    }
    // A blank screen has distinct causes (starting vs died) with opposite remedies.
    const waited = this.startedAt ? Date.now() - this.startedAt : 0;
    let status = "live";
    let reason = null;
    if (this.detached) {
      // Checked first: torn down with the cell, not crashed. The last frame is kept
      // and labelled as history.
      status = "detached";
      reason = "the cell was stopped and the mirror was closed with it — this is the last frame, not a live view";
    } else if (this.exited) {
      const how = `capture client exited (code ${this.exited.code ?? "?"}${this.exited.signal ? `, ${this.exited.signal}` : ""})`;
      if (this.retries < TUI_RETRY_DELAYS_MS.length) {
        status = "reconnecting";
        const wait = Math.max(0, TUI_RETRY_DELAYS_MS[this.retries] - (Date.now() - this.exited.at));
        reason = `${how} — retrying in ${Math.ceil(wait / 1000)}s (attempt ${this.retries + 1} of ${TUI_RETRY_DELAYS_MS.length})`;
      } else {
        status = "exited";
        reason = `${how} — gave up after ${TUI_RETRY_DELAYS_MS.length} retries`;
      }
    } else if (this.error && this.bytes === 0) {
      status = "failed";
      reason = this.error;
    } else if (this.bytes === 0 && waited < TUI_FIRST_PAINT_TIMEOUT_MS) {
      status = "starting";
      reason = "attaching — the client connects and loads history before it paints";
    } else if (this.bytes === 0) {
      status = "silent";
      reason = `no output after ${Math.round(waited / 1000)}s — the attach client produced nothing`;
    }

    return {
      session_id: this.sessionId,
      running: Boolean(this.child),
      status,
      reason,
      rows: this.screen.rows,
      cols: this.screen.cols,
      frame: this.frame,
      bytes: this.bytes,
      started_at: this.startedAt,
      last_data_at: this.lastReadAt,
      painted: this.bytes > 0,
      error: this.error,
      exited: this.exited,
      retries: this.retries,
      last_exit: this.lastExit,
    };
  }

  idleFor(now) {
    return now - this.lastPollAt;
  }
}

// ── the manager ──────────────────────────────────────────────────────────────

/** One bounded capture per mirrored cell, keyed on the run identity. */
export class TuiMirror {
  constructor({ bin = DEFAULT_ATTACH_BIN } = {}) {
    this.bin = bin;
    /** runId → Capture, bounded by MAX_CAPTURES with LRU eviction. */
    this.captures = new Map();
    /** key → buffered Capture waiting for its first complete paint, to swap in. */
    this.pending = new Map();
    /** Re-entrancy guard for the sweeper's async reload leg. */
    this.reloading = false;
    this.sweeper = setInterval(() => {
      this.sweep();
      void this.reloadSweep();
    }, 2000);
    // Never hold the process open on this timer alone.
    if (this.sweeper.unref) this.sweeper.unref();
  }

  /**
   * Poll a frame of the cell identified by `key` (its address,
   * `<run_dir>::<sequence_index>`), starting its capture if needed. Polling is
   * the keepalive.
   *
   * Primary form: `pollFor(key, captureSpec, sessionId)` — the screen contract
   * (screens.mjs) says how to open this cell's screen. With no spec or no
   * session there is nothing to attach to, and it says so.
   *
   * Legacy form: `pollFor(key, sessionId, serveUrl, password)` — kept for
   * existing callers and the conformance probe; builds the default host
   * capture spec and delegates to the primary form.
   */
  pollFor(key, specOrSessionId, sessionIdOrServeUrl, maybePassword) {
    const isSpec = Boolean(specOrSessionId) && typeof specOrSessionId === "object"
      && typeof specOrSessionId.prepare === "function";
    if (!isSpec) {
      // Legacy signature: (key, sessionId, serveUrl, password).
      const sessionId = specOrSessionId;
      const serveUrl = sessionIdOrServeUrl;
      const password = maybePassword;
      if (!sessionId || !serveUrl || !password) {
        return {
          running: false,
          cell: key ?? null,
          session_id: sessionId ?? null,
          frame: null,
          reason: !sessionId
            ? "no session observed yet — the mirror attaches once the cell has started its session"
            : !serveUrl
              ? "the cell has not published its serve address yet"
              : "the cell has not published its serve password yet",
        };
      }
      const spec = opencodeCapture({ bin: this.bin, serveUrl, sessionId, password });
      return this.pollFor(key, spec, sessionId);
    }

    const spec = specOrSessionId;
    const sessionId = sessionIdOrServeUrl;
    if (!sessionId || !spec) {
      return {
        running: false,
        cell: key ?? null,
        session_id: sessionId ?? null,
        frame: null,
        reason: !sessionId
          ? "no session observed yet — the mirror attaches once the cell has started its session"
          : "no screen capture is available for this cell yet",
      };
    }

    const runId = key;
    let capture = this.captures.get(runId);
    if (capture && capture.sessionId !== sessionId) {
      // The cell moved to a new session: drop the old view (and any buffer for it).
      this.dropKey(runId);
      capture = null;
    }

    if (!capture) {
      capture = new Capture({ key, sessionId, captureSpec: spec, bin: this.bin });
      this.captures.set(runId, capture);
      capture.start();
      this.evict();
    }

    // A capture that exited on its own is restarted once its backoff passes.
    capture.retryIfDue();

    // LRU touch: re-inserting moves this runId to the end of the Map order.
    this.captures.delete(runId);
    this.captures.set(runId, capture);

    return { ...capture.read(), cell: key };
  }

  /** Stop and forget one key's current capture and any buffered swap for it. */
  dropKey(key) {
    const capture = this.captures.get(key);
    if (capture) {
      capture.stop();
      this.captures.delete(key);
    }
    const pending = this.pending.get(key);
    if (pending) {
      pending.stop();
      this.pending.delete(key);
    }
  }

  /**
   * Stop and clean every capture (and buffered swap) under a key prefix: the
   * exact key, or a helper keyed `<key>::<helper>`. Stopping a cell or a whole
   * run tears down helper captures too, so nothing is left behind in a
   * container.
   */
  stopKeyPrefix(prefix) {
    if (!prefix) return;
    const head = `${prefix}::`;
    for (const key of [...this.captures.keys(), ...this.pending.keys()]) {
      if (key === prefix || String(key).startsWith(head)) this.dropKey(key);
    }
  }

  /**
   * A cell that is not running has no session to attach to: its serve address
   * outlives it on the cell.start record, and attaching to the dead address
   * failed and retried five times, the mirror flickering throughout (the
   * operator, 2026-10-18). Stop any capture of it and say so.
   */
  notRunning(key, sessionId) {
    const capture = this.captures.get(key);
    if (capture) {
      capture.stop();
      this.captures.delete(key);
    }
    // Helper captures are keyed `<cell>::<helper>`; stopping the cell (or its
    // whole run) tears those down too, pending swaps included.
    this.stopKeyPrefix(key);
    return {
      running: false,
      cell: key ?? null,
      session_id: sessionId ?? null,
      frame: null,
      reason: "this cell is not running — there is no session to attach to",
    };
  }

  /** Enforce MAX_CAPTURES by stopping the least-recently-polled captures. */
  evict() {
    while (this.captures.size > MAX_CAPTURES) {
      const lru = this.captures.keys().next().value;
      this.dropKey(lru);
    }
  }

  /** Stop captures nobody is reading. */
  sweep() {
    const now = Date.now();
    for (const [runId, capture] of [...this.captures]) {
      if (capture.idleFor(now) > TUI_IDLE_STOP_MS) this.dropKey(runId);
    }
  }

  /**
   * The sweeper's reload leg. For each live capture:
   *  - a buffered swap is promoted once it has painted and gone quiet; one
   *    that never paints within TUI_FIRST_PAINT_TIMEOUT_MS is dropped and the
   *    current frame stays up;
   *  - otherwise, ask the spec whether the source changed, and if so buffer a
   *    fresh capture of the same spec in the background. Its output lands in
   *    its own Screen and is never rendered until the swap, so a clean/alt-
   *    screen preamble never shows as a blank frame. The pending capture's
   *    lastPollAt is its buffering start: it is never polled. One run at a time
   *    (guard): a refresh can take longer than the 2 s tick.
   */
  async reloadSweep() {
    if (this.reloading) return;
    this.reloading = true;
    try {
      const now = Date.now();
      for (const [key, current] of [...this.captures]) {
        const next = this.pending.get(key);
        if (next) {
          if (next.firstPaintComplete(now)) {
            // Swap: the old client goes, the buffered screen becomes the view.
            current.stop();
            this.pending.delete(key);
            this.captures.set(key, next);
          } else if (now - next.lastPollAt > TUI_FIRST_PAINT_TIMEOUT_MS) {
            // Never painted: abandon it; the current frame stays.
            next.stop();
            this.pending.delete(key);
          }
          continue;
        }
        const refresh = current.spec?.refresh;
        if (typeof refresh !== "function" || current.detached) continue;
        let result;
        try {
          result = await refresh.call(current.spec);
        } catch {
          result = { changed: false };
        }
        if (!result?.changed) continue;
        // The capture may have been dropped or replaced while refresh awaited.
        if (current.detached || this.captures.get(key) !== current || this.pending.has(key)) continue;
        const buffered = new Capture({
          key,
          sessionId: current.sessionId,
          captureSpec: current.spec,
          bin: this.bin,
        });
        this.pending.set(key, buffered);
        await buffered.start();
      }
    } finally {
      this.reloading = false;
    }
  }

  shutdown() {
    clearInterval(this.sweeper);
    for (const capture of this.captures.values()) capture.stop();
    this.captures.clear();
    for (const capture of this.pending.values()) capture.stop();
    this.pending.clear();
  }
}
