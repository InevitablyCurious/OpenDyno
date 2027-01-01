#!/usr/bin/env node
/*
 * bench supervised shell — process-group reaper for tool commands.
 *
 * PURPOSE. opencode's shell tool runs `shell -c "<command>"` and reads its
 * output until the pipe closes. A command that backgrounds a child (`node … &`)
 * leaves that child holding the pipe after the command itself is over. This
 * wrapper runs the command in its OWN process group (detached spawn → setsid)
 * and SIGKILLs the ENTIRE group when the command ends, however it ends, so no
 * descendant outlives it.
 *
 * A JOB THAT IS MEANT TO GO ON. `nohup` (or `disown`) says so in every shell, and it is
 * how an agent starts work that takes longer than one command may. When a command with
 * that word in it returns by itself, its group lives on. Two things follow:
 *   - its output goes through this wrapper, so what lives on can't hold opencode's pipe;
 *   - its session is noted in BENCH_DETACHED_DIR, and OpenDyno ends what is left of it
 *     before the next grade (list_detached_jobs in harness/adapters/docker_worker.py).
 * Cut at the limit or stopped from outside, such a command takes its jobs with it.
 *
 * INVOCATION CONTRACT. Drop-in shell replacement:
 *   supervised-shell -c "cmd" …   →   bash -c "cmd" …
 * All argv after the wrapper name are passed to bash verbatim; stdin/stdout/
 * stderr are inherited (byte-transparent pass-through). Exit status mirrors
 * bash: the command's code on normal exit, 128+signo when signalled, 127 when
 * bash itself cannot spawn, 124 when this wrapper's timeout fires (GNU
 * timeout convention).
 *
 * TIMEOUT [HARD]. A command the agent waits for is cut after 90s
 * (BENCH_TOOL_TIMEOUT_S overrides). It MUST stay BELOW the 120s opencode 2.7.0
 * waits by default: after that opencode moves the command to the background and
 * the agent goes on beside it. Cut first, the agent hears at once that it hung.
 *
 * NO TIMEOUT for a command the agent started in the background on purpose
 * (`background: true` or `persistent: true`): that is how 2.7.0 asks for a dev
 * server, and a server cut after 90s looks to the agent like a fault in its own
 * code. OpenDyno ends it when the turn is over (_settle_turn_end in
 * harness/adapters/challenge/serve.py). The wrapper is started the same way in
 * both cases, so at the limit it looks itself up in opencode's own list of
 * commands (GET /api/shell, by pid). Anything but a clear yes means: cut.
 *
 * On timeout, if BENCH_TOOL_TIMEOUT_MARKER_DIR is set, ONE marker file
 * `timeout-<wrapper pid>` is written there: "<unix seconds> <command, first
 * 200 chars>\n" — the same best-effort forensic-marker pattern as
 * loop-kill-scanner.cjs.
 *
 * WHEN THE WRAPPER ITSELF IS STOPPED. opencode tells the agent this wrapper's
 * pid as the pid of its server, and ends a command by ending this process. So
 * a TERM, INT or HUP goes on to the whole group (KILL after a short grace), and
 * a separate watchdog process — detached, in its own session, stdio ignored so
 * it never holds opencode's pipe — kills the group as soon as the wrapper is
 * gone without having done so (SIGKILL; run 1789474325: an orphaned test server
 * spun at 100% CPU). Otherwise the agent stops its server and the port stays
 * taken.
 */
'use strict';

const { spawn } = require('node:child_process');
const fs = require('node:fs');

const args = process.argv.slice(2);

// Timeout: BENCH_TOOL_TIMEOUT_S seconds when it is a positive finite number,
// else the 90s default (see the HARD constraint in the header comment).
const DEFAULT_TIMEOUT_S = 90;
const parsedTimeoutS = Number.parseFloat(process.env.BENCH_TOOL_TIMEOUT_S || '');
const timeoutS =
  Number.isFinite(parsedTimeoutS) && parsedTimeoutS > 0 ? parsedTimeoutS : DEFAULT_TIMEOUT_S;
const timeoutMs = timeoutS * 1000;

// How long a stopped command may take to end by itself before the group is killed.
const STOP_GRACE_MS = 2000;
// How long the output of a command that left a job must be quiet before we go, and at most.
const DRAIN_MS = 100;
const DRAIN_LIMIT_MS = 2000;
const SIGNO = { SIGHUP: 1, SIGINT: 2, SIGQUIT: 3, SIGKILL: 9, SIGTERM: 15 };

const markerDir = process.env.BENCH_TOOL_TIMEOUT_MARKER_DIR;
const detachedDir = process.env.BENCH_DETACHED_DIR || '/tmp/opendyno-detached';
const startsAJob = /(^|[\s;&|(])(nohup|disown)(\s|$)/m.test(args.join(' '));

let timedOut = false;
let stoppedBy = null;

// detached:true → libuv calls setsid() on POSIX, so the child is a session
// and process-group leader and `-child.pid` names the WHOLE group (bash plus
// every descendant) on both macOS and Linux. stdio:'inherit' is the
// byte-transparent pass-through for stdout/stderr/stdin.
//
// GATE. bash first waits for one line on fd 3 and only then execs the real
// `bash <args>` (same pid, so the same group). The line is written once the
// watchdog below exists, so the command never runs unguarded: killed before
// that, the wrapper closes fd 3, the read hits EOF and the command never
// starts. Without it a kill in that window (wider on a loaded Linux host,
// where forking node is slow) orphaned the group with no watchdog at all.
const GATE = 'read -r -u 3 _ || exit 1; exec 3<&-; exec bash "$@"';
const child = spawn('bash', ['-c', GATE, 'bash', ...args], {
  detached: true,
  stdio: startsAJob ? ['inherit', 'pipe', 'pipe', 'pipe'] : ['inherit', 'inherit', 'inherit', 'pipe'],
});
if (startsAJob) {
  child.stdout.pipe(process.stdout, { end: false });
  child.stderr.pipe(process.stderr, { end: false });
}

function killGroup() {
  try {
    process.kill(-child.pid, 'SIGKILL');
  } catch {
    // Group already gone (ESRCH) or pid unavailable — nothing left to reap.
  }
}

// Stopped from outside: the command is stopped, not only this wrapper. Set up
// before the gate opens: the command can say something, and be stopped for it,
// before the rest of this file has run.
for (const signal of ['SIGTERM', 'SIGINT', 'SIGHUP']) {
  process.on(signal, () => {
    if (stoppedBy) return;
    stoppedBy = signal;
    try {
      process.kill(-child.pid, signal);
    } catch {
      // Group already gone — the exit handler below ends the wrapper.
    }
    setTimeout(killGroup, STOP_GRACE_MS).unref();
  });
}

// Out-of-process backstop (see the header). Argv: <pgid> <wrapper pid>. EPERM
// means it exists but is not ours to signal — alive. A dead wrapper nobody has
// collected yet (state Z) is gone.
const WATCHDOG_SRC = `
const fs = require('node:fs');
const [pgid, wrapper] = process.argv.slice(1).map(Number);
const alive = (id) => { try { process.kill(id, 0); return true; } catch (e) { return e.code === 'EPERM'; } };
const zombie = (pid) => { try { return fs.readFileSync('/proc/' + pid + '/stat', 'utf8').split(') ').pop()[0] === 'Z'; } catch { return false; } };
const tick = () => {
  if (!alive(-pgid)) process.exit(0);
  if (!alive(wrapper) || zombie(wrapper)) {
    try { process.kill(-pgid, 'SIGKILL'); } catch {}
    process.exit(0);
  }
  setTimeout(tick, 200);
};
tick();
`;
let watchdog = null;
if (child.pid) {
  watchdog = spawn(process.execPath, ['-e', WATCHDOG_SRC, String(child.pid), String(process.pid)], {
    detached: true,
    stdio: 'ignore',
  });
  watchdog.unref();
  // spawn() returns after the watchdog has exec'd: it exists, so open the gate.
  child.stdio[3].end('\n');
}

// Did the agent start this command in the background on purpose? Asked only at
// the limit. No password, no answer, not in the list: no.
function startedInBackground() {
  return new Promise((resolve) => {
    const password = process.env.OPENCODE_SERVER_PASSWORD;
    if (!password) return resolve(false);
    const request = require('node:http').get(
      {
        host: '127.0.0.1',
        port: Number(process.env.BENCH_SERVE_PORT) || 4096,
        path: '/api/shell',
        timeout: 5000,
        headers: {
          authorization: `Basic ${Buffer.from(`opencode:${password}`).toString('base64')}`,
        },
      },
      (response) => {
        let body = '';
        response.setEncoding('utf8');
        response.on('data', (part) => (body += part));
        response.on('error', () => resolve(false));
        response.on('end', () => {
          try {
            const answer = JSON.parse(body);
            const commands = Array.isArray(answer) ? answer : answer.data;
            const own = commands.find((c) => c.pid === process.pid && c.status === 'running');
            resolve(own?.metadata?.background === true);
          } catch {
            resolve(false);
          }
        });
      }
    );
    request.on('timeout', () => request.destroy());
    request.on('error', () => resolve(false));
  });
}

// Cut the whole group at timeoutMs, unless it is a server started on purpose.
// unref() so this timer alone never keeps the wrapper alive — the child handle
// owns the event loop.
const timer = setTimeout(async () => {
  if (await startedInBackground()) return;
  timedOut = true;
  killGroup();
}, timeoutMs);
timer.unref();

child.on('error', (err) => {
  process.stderr.write(`supervised-shell: ${err.message}\n`);
  clearTimeout(timer);
  process.exit(127); // bash could not spawn
});

// The command is over and its job goes on: note whose it is, call off the watchdog, and
// say what the command itself had still written. False: nothing goes on, or it can't be
// noted, and a job nobody knows of would run into the grade.
function letTheJobGoOn(code) {
  try {
    process.kill(-child.pid, 0);
  } catch {
    return false; // Nothing left in the group.
  }
  try {
    fs.mkdirSync(detachedDir, { recursive: true });
    fs.writeFileSync(`${detachedDir}/${child.pid}`, `${args.join(' ').slice(0, 200)}\n`);
  } catch {
    return false;
  }
  watchdog?.kill('SIGKILL');
  // The job may hold the pipe for good, so its end is no sign. What the command wrote
  // before it ended is in the pipe already: one quiet moment and it has been passed on.
  let quiet = setTimeout(() => process.exit(code), DRAIN_MS);
  for (const stream of [child.stdout, child.stderr]) {
    stream.on('data', () => {
      if (Date.now() - endedAt > DRAIN_LIMIT_MS) return;
      clearTimeout(quiet);
      quiet = setTimeout(() => process.exit(code), DRAIN_MS);
    });
  }
  const endedAt = Date.now();
  return true;
}

child.on('exit', (code, signal) => {
  clearTimeout(timer);
  if (startsAJob && !timedOut && !stoppedBy && !signal && letTheJobGoOn(code ?? 1)) return;
  // THE ESSENTIAL FIX: reap the WHOLE group on NORMAL exit too, not only on
  // timeout — a backgrounded grandchild holding the stdout pipe is killed
  // here, so the caller sees EOF the moment the command itself finishes.
  killGroup();

  if (timedOut) {
    if (markerDir) {
      try {
        fs.mkdirSync(markerDir, { recursive: true });
        const command = args.join(' ').slice(0, 200);
        fs.writeFileSync(
          `${markerDir}/timeout-${process.pid}`,
          `${Math.floor(Date.now() / 1000)} ${command}\n`
        );
      } catch {
        // Marker is best-effort forensics; never mask the 124.
      }
    }
    process.exit(124); // GNU timeout convention
  }

  const endedBy = stoppedBy ?? signal;
  if (endedBy) process.exit(128 + (SIGNO[endedBy] ?? 1));

  process.exit(code == null ? 1 : code);
});
