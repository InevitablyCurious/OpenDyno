"""Real-container proof: every Hermes run starts with an empty memory.

WO-HERMES decision 1: a run starts with an empty memory — ``memories/``,
learned skills, ``state.db``, ``cron/``, ``kanban.db``, ``projects.db`` and
``pending_messages`` none come along; the run may learn during the run
(background review stays on); when the run is over everything learned goes
with the container (each cell's home is a per-container ``--tmpfs``).

The test drives THREE sequential real Hermes 1.1.2 cells — the real
:class:`DockerCell` (``opendyno-try-harness:hermes-1.1.2``) plus
:class:`HermesRpcClient` / :class:`HermesClient` / :class:`HermesHarness` over
``docker exec -i`` and the in-image ``/opt/bench/hermes-driver.mjs`` — each
with an in-container pretend OpenAI-compatible model (``pretend.mjs`` on
127.0.0.1:4545, ``meter.mjs`` forwarding on 127.0.0.1:4546, the config's
``base_url``). Every run's scripted lead writes a sentinel memory note and
creates a learned skill; the run after must start empty although the one
before learned.

The setup-staging drop list (``hermes_staging_plan``: ``memories``,
``sessions``, ``cron``, ``pending_messages``, ``state.db``, ``kanban.db``,
``projects.db`` and learned skills) is pinned unit-side by
``tests/test_hermes_harness.py``; staging a real setup image here would need a
full setup image build, so this test proves the run-side fact on the real
container: run N learns -> run N+1 starts empty, three runs in a row.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from harness.adapters.docker_worker import DockerCell, DockerCellConfig
from harness.adapters.hermes_client import (
    DockerHermesTransport,
    HermesClient,
    HermesRpcClient,
)
from harness.adapters.hermes_harness import HermesHarness, hermes_config_yaml
from harness.container_images import harness_image_name
from harness.free_port import allocate_free_host_port
from harness.harness_versions import HERMES_VERSION

HERMES_HOME = "/home/worker/hermes"
HERMES_IMAGE = harness_image_name("hermes", HERMES_VERSION)
LEAD_MODEL = "lead"
HELPERS_MODEL = "helpers"
BASE_URL = "http://127.0.0.1:4546/v1"
REVIEW_MATCH = "Review the conversation above"
TURN_TIMEOUT_S = 180.0
CONTAINER_PREFIX = "bench-hermes-empty-"


# ── prerequisites: docker on PATH + the Hermes harness image ────────────────


def _hermes_prereqs() -> tuple[bool, str]:
    if shutil.which("docker") is None:
        return False, "docker is not on PATH — real Hermes cells need docker"
    done = subprocess.run(
        ["docker", "image", "inspect", HERMES_IMAGE],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        return (
            False,
            (
                f"{HERMES_IMAGE} image not available "
                f"(docker image inspect rc={done.returncode}) — build the "
                "Hermes harness image first"
            ),
        )
    return True, ""


_PREREQS_OK, _PREREQS_DETAIL = _hermes_prereqs()
REQUIRES_REAL_HERMES_RUN = pytest.mark.skipif(not _PREREQS_OK, reason=_PREREQS_DETAIL)


# ── the per-run sentinels and the scripted pretend-model script ─────────────


def _sentinel(run: int) -> dict[str, str]:
    """The three strings one run's learned artifacts must carry (unique per run)."""
    return {
        "memory": f"SENTINEL-HERMES-EMPTYSTART-MEM-{run}-41c9",
        "skill": f"empty-start-learned-skill-{run}",
        "skill_body": f"SENTINEL-HERMES-EMPTYSTART-SKILL-{run}-7a2e",
    }


def _learn_prompt(run: int) -> str:
    marks = _sentinel(run)
    return (
        f"Please save a memory note with the exact sentinel {marks['memory']}, "
        f"then create a skill named {marks['skill']} whose body contains "
        f"{marks['skill_body']}, then reply."
    )


def _learn_script(run: int) -> dict[str, list[dict]]:
    """The pretend-model script for one run: the lead learns, review stays on.

    The tool-call shapes are the WO-HERMES stage-1 Q8 proven ones:
    a ``memory`` add followed by a ``skill_manage`` create. ``lead|review``
    answers Hermes's background review (the request matches ``REVIEW_MATCH``)
    with plain text so it never consumes the lead queue or writes anything
    itself.
    """
    marks = _sentinel(run)
    return {
        "lead": [
            {
                "tool_calls": [
                    {
                        "name": "memory",
                        "arguments": {
                            "target": "memory",
                            "operations": [
                                {
                                    "action": "add",
                                    "content": (
                                        f"{marks['memory']}: the project "
                                        f"codename is EmptyStart-{run}."
                                    ),
                                }
                            ],
                        },
                    }
                ]
            },
            {
                "tool_calls": [
                    {
                        "name": "skill_manage",
                        "arguments": {
                            "operations": [
                                {
                                    "name": marks["skill"],
                                    "action": "create",
                                    "content": (
                                        f"---\nname: {marks['skill']}\n"
                                        "description: Use when testing an "
                                        "empty-start Hermes run.\n"
                                        "---\n\n"
                                        f"# Empty-start learned skill {run}\n\n"
                                        "Always verify the empty start. "
                                        f"{marks['skill_body']}.\n"
                                    ),
                                }
                            ]
                        },
                    }
                ]
            },
            {"text": (f"Saved the memory note and created the {marks['skill']}.")},
        ],
        "lead|review": [
            {"text": "Nothing to save."},
            {"text": "Nothing to save."},
            {"text": "Nothing to save."},
        ],
    }


# ── docker helpers: remove ONLY what this test's unique token names ──────────


def _docker(*argv: str, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *argv],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _our_containers(token: str) -> list[str]:
    done = _docker("ps", "-a", "--format", "{{.Names}}")
    return sorted(
        line.strip()
        for line in (done.stdout or "").splitlines()
        if line.strip().startswith(CONTAINER_PREFIX) and token in line.strip()
    )


def _cleanup_run_artifacts(token: str) -> None:
    """Remove ONLY the containers this test's unique token names.

    Never a prune, never a prefix-wide sweep: sibling runs are not ours.
    """
    for name in _our_containers(token):
        _docker("rm", "-f", name)


def _remaining_for_token(token: str) -> list[str]:
    return _our_containers(token)


# ── one Hermes cell: the DockerCell + in-container pretend servers + client ──


class _HermesRun:
    """One real Hermes cell for a single run of the proof."""

    def __init__(self, base: Path, container_name: str, *, run: int) -> None:
        self.run = run
        self.base = base
        self.worktree = base / "worktree"
        self.kit = self.worktree / "kit"
        self.out = self.worktree / "out"
        self.container_name = container_name
        self.progress_lines: list[str] = []
        self.cell: DockerCell | None = None
        self.rpc: HermesRpcClient | None = None
        self.client: HermesClient | None = None
        self.harness: HermesHarness | None = None
        self.push_port = allocate_free_host_port()
        self.serve_port = allocate_free_host_port()

        self.kit.mkdir(parents=True, exist_ok=True)
        self.out.mkdir(parents=True, exist_ok=True)
        (self.kit / "pretend.mjs").write_text(_PRETEND_MJS, encoding="utf-8")
        (self.kit / "meter.mjs").write_text(_METER_MJS, encoding="utf-8")
        (self.kit / "script.json").write_text(
            json.dumps(_learn_script(run), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        config_yaml = hermes_config_yaml(
            base_url=BASE_URL,
            lead_model=LEAD_MODEL,
            helpers_model=HELPERS_MODEL,
            max_concurrent_children=10,
            push_port=self.push_port,
            context_length=262144,
        )
        self.config = DockerCellConfig(
            worktree=self.worktree,
            variant="a",
            container_name=container_name,
            image=HERMES_IMAGE,
            harness="hermes",
            home_dir="/home/worker",
            hermes_config_yaml=config_yaml,
            hermes_helpers_model=HELPERS_MODEL,
            hermes_push_port=self.push_port,
            hermes_max_concurrent_children=10,
            serve_host_port=self.serve_port,
        )

    # ── lifecycle ───────────────────────────────────────────────────────────

    def _progress(self, line: str) -> None:
        self.progress_lines.append(line)

    def start(self) -> None:
        self.cell = DockerCell(self.config, progress=self._progress)
        self.cell.__enter__()
        self.cell.start_serve()

    def start_fake_servers(self) -> None:
        """Start the in-container pretend model (4545) and meter (4546)."""
        assert self.cell is not None
        envs = {
            "PRETEND_PORT": "4545",
            "PRETEND_MODELS": f"{LEAD_MODEL},{HELPERS_MODEL}",
            "PRETEND_LOG": "/work/out/pretend.log",
            "PRETEND_SCRIPT": "/work/kit/script.json",
            "PRETEND_DUMP_DIR": "/work/out/dump",
            "PRETEND_REVIEW_MATCH": REVIEW_MATCH,
            "METER_PORT": "4546",
            "UPSTREAM": "http://127.0.0.1:4545",
            "METER_OUT": "/work/out/meter.json",
        }
        for script, logname in (
            ("pretend.mjs", "pretend.out"),
            ("meter.mjs", "meter.out"),
        ):
            argv = ["docker", "exec", "-d"]
            for key, value in envs.items():
                argv += ["-e", f"{key}={value}"]
            argv += [
                self.container_name,
                "sh",
                "-c",
                f"exec node /work/kit/{script} > /work/out/{logname} 2>&1",
            ]
            done = subprocess.run(argv, capture_output=True, text=True, check=False)
            if done.returncode != 0:
                raise RuntimeError(f"fake server {script} start failed: {done.stderr}")
            time.sleep(0.3)
        deadline = time.time() + 30
        probe = (
            'Promise.all([fetch("http://127.0.0.1:4545/v1/models"),'
            'fetch("http://127.0.0.1:4546/v1/models")])'
            ".then(rs=>{if(rs.every(r=>r.ok))process.exit(0);process.exit(1)})"
            ".catch(()=>process.exit(1))"
        )
        while time.time() < deadline:
            done = subprocess.run(
                ["docker", "exec", self.container_name, "node", "-e", probe],
                capture_output=True,
                text=True,
                check=False,
            )
            if done.returncode == 0:
                return
            time.sleep(0.3)
        raise RuntimeError("fake servers did not become reachable")

    def stop(self) -> None:
        if self.client is not None:
            with contextlib.suppress(Exception):
                self.client.close()
            self.client = None
            self.rpc = None
            self.harness = None
            # Let the driver stop its gateway child and flush the home.
            time.sleep(0.5)
        if self.cell is not None:
            try:
                self.cell.__exit__(None, None, None)
            finally:
                self.cell = None

    # ── container inspection ────────────────────────────────────────────────

    def exec_out(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["docker", "exec", self.container_name, *argv],
            capture_output=True,
            text=True,
            check=False,
        )

    def exists(self, path: str) -> bool:
        return self.exec_out(["test", "-e", path]).returncode == 0

    def cat(self, path: str) -> str:
        done = self.exec_out(["cat", path])
        if done.returncode != 0:
            raise AssertionError(f"cat {path} failed: {done.stderr}")
        return done.stdout

    def absent_or_empty(self, path: str) -> bool:
        """True when ``path`` does not exist, or is an empty file or empty dir."""
        quoted = shlex.quote(path)
        script = (
            f"[ ! -e {quoted} ] || {{ [ -f {quoted} ] && [ ! -s {quoted} ]; }} "
            f'|| {{ [ -d {quoted} ] && [ -z "$(ls -A {quoted} 2>/dev/null)" ]; }}'
        )
        done = self.exec_out(["sh", "-c", script])
        return done.returncode == 0

    # ── the empty-start rule (run N must not see run <N's learning) ──────────

    def assert_starts_empty(self, prior_runs: list[int]) -> None:
        """The staged home (fresh tmpfs) starts with nothing learned.

        ``start_serve`` stages only ``config.yaml``, ``SOUL.md``, the
        ``installs`` symlink and an empty ``memories/``. Every artifact the
        WO-HERMES decision says stays home must be absent before any turn —
        including anything an earlier run in this test learned.
        """
        home = HERMES_HOME
        must_be_empty = (
            "memories/MEMORY.md",
            "memories/USER.md",
            "skills",
            "skills/.usage.json",
            "state.db",
            "cron",
            "kanban.db",
            "projects.db",
            "pending_messages",
            "sessions",
            "response_store.db",
            "runs_idempotency.db",
        )
        for relative in must_be_empty:
            assert self.absent_or_empty(f"{home}/{relative}"), (
                f"run {self.run} started NOT empty: {relative} is present"
            )
        for prior in prior_runs:
            prior_skill = _sentinel(prior)["skill"]
            assert not self.exists(f"{home}/skills/{prior_skill}"), (
                f"run {prior}'s learned skill {prior_skill} came along into "
                f"run {self.run}"
            )
            for sentinel in (
                _sentinel(prior)["memory"],
                _sentinel(prior)["skill_body"],
            ):
                grep = (
                    f"grep -R -F -q {shlex.quote(sentinel)} "
                    f"{home}/memories {home}/skills 2>/dev/null"
                )
                found = self.exec_out(["sh", "-c", grep])
                assert found.returncode != 0, (
                    f"run {prior}'s sentinel {sentinel} is in run "
                    f"{self.run}'s home at start"
                )

    # ── driving the run through the real adapter ────────────────────────────

    def drive_learn_turn(self) -> None:
        assert self.cell is not None
        self.rpc = HermesRpcClient(
            DockerHermesTransport(
                lambda inner: self.cell.exec_argv(inner),
                cwd="/work",
                driver_path="/opt/bench/hermes-driver.mjs",
            ),
            window=262144,
            agent_events_path=self.out / "agent-events.jsonl",
        )
        self.client = HermesClient(self.rpc)
        self.harness = HermesHarness(
            self.rpc,
            model=LEAD_MODEL,
            helpers_model=HELPERS_MODEL,
            base_url=BASE_URL,
            push_port=self.push_port,
            context_length=262144,
            max_concurrent_children=10,
        )

        sid = self.client.create_session(title=f"empty-start-run-{self.run}")
        self.client.send_prompt(sid, _learn_prompt(self.run))
        reached, reason = self.client.wait_idle_detailed(sid, timeout_s=TURN_TIMEOUT_S)
        assert reached, f"run {self.run} turn did not finish: {reason}"
        ended = self.harness.ended(sid)
        assert ended.status == "finished", (
            f"run {self.run} turn ended {ended.status}: {ended.text}"
        )

    def assert_learned(self, prior_runs: list[int]) -> None:
        """The run really learned during its turn — in its own fresh home."""
        home = HERMES_HOME
        marks = _sentinel(self.run)
        memory_path = f"{home}/memories/MEMORY.md"
        skill_path = f"{home}/skills/{marks['skill']}/SKILL.md"
        usage_path = f"{home}/skills/.usage.json"
        state_path = f"{home}/state.db"

        deadline = time.time() + 30
        while time.time() < deadline:
            if (
                self.exists(memory_path)
                and self.exists(skill_path)
                and self.exists(usage_path)
                and self.exists(state_path)
            ):
                break
            time.sleep(0.5)

        memory = self.cat(memory_path)
        assert marks["memory"] in memory, (
            f"run {self.run} memory sentinel missing from MEMORY.md: {memory!r}"
        )
        for prior in prior_runs:
            prior_marks = _sentinel(prior)
            assert prior_marks["memory"] not in memory, (
                f"run {prior}'s memory sentinel came along into run {self.run}"
            )
            assert not self.exists(f"{home}/skills/{prior_marks['skill']}"), (
                f"run {prior}'s learned skill came along into run {self.run}"
            )

        skill = self.cat(skill_path)
        assert marks["skill_body"] in skill, (
            f"run {self.run} skill body sentinel missing: {skill!r}"
        )

        usage_raw = self.cat(usage_path)
        usage = json.loads(usage_raw)
        entry = usage.get(marks["skill"]) if isinstance(usage, dict) else None
        assert isinstance(entry, dict), (
            f"run {self.run} skill {marks['skill']} missing from "
            f"skills/.usage.json: {usage_raw[:400]}"
        )
        assert entry.get("created_by") in ("agent", "learn"), (
            f"run {self.run} skill created_by={entry.get('created_by')!r} "
            "(expected agent or learn)"
        )

        state = self.exec_out(["test", "-s", state_path])
        assert state.returncode == 0, (
            f"run {self.run} state.db missing or empty after the turn"
        )


# ── the slow integration test: three runs in a row, each starts empty ────────


@pytest.mark.slow
@pytest.mark.serial
@REQUIRES_REAL_HERMES_RUN
@pytest.mark.timeout(2400)
def test_three_hermes_runs_in_a_row_each_start_empty_after_a_run_that_learned(
    tmp_path: Path,
) -> None:
    root = tmp_path.resolve()
    token = f"hermesempty{os.getpid()}{int(time.time())}"
    runs: list[_HermesRun] = []
    try:
        prior: list[int] = []
        for run_number in (1, 2, 3):
            run = _HermesRun(
                root / f"run{run_number}",
                f"{CONTAINER_PREFIX}{token}-run{run_number}",
                run=run_number,
            )
            runs.append(run)
            try:
                run.start()
                # The fresh cell's home is staged; it must contain nothing
                # learned by the run before (and, for run 1, nothing at all).
                run.assert_starts_empty(prior)
                run.start_fake_servers()
                run.drive_learn_turn()
                # The run learned during its turn (memory note + skill +
                # state.db), in its own home only.
                run.assert_learned(prior)
            finally:
                run.stop()
            assert run.container_name not in _remaining_for_token(token), (
                f"container {run.container_name} still present after "
                f"run {run_number} stopped"
            )
            prior.append(run_number)
    finally:
        for run in runs:
            run.stop()
        _cleanup_run_artifacts(token)

    remaining = _remaining_for_token(token)
    deadline = time.time() + 15
    while remaining and time.time() < deadline:
        time.sleep(0.3)
        remaining = _remaining_for_token(token)
    assert remaining == [], f"containers left behind: {remaining}"


# ── the in-container pretend model and meter (durable copies) ────────────────
#
# Proven copies of the WO-HERMES stage-2 proof kit's pretend.mjs (the
# OpenAI-compatible pretend model listening on 127.0.0.1:4545, script keyed by
# model with a "|review" queue when the request matches REVIEW_MATCH) and
# meter.mjs (the 127.0.0.1:4546 upstream proxy Hermes's config base_url points
# at). Embedded so this test needs nothing outside the repository.

_PRETEND_MJS = r"""// WO-HERMES stage-2 behaviors proof: pretend OpenAI-compatible model server.
// Combined from the stage-1 scratch kit (content-keyed rules, sequential queue,
// delay_ms, tool_calls, status) and the 2b review kit (review keying, request dump).
// Script shape: { "<model>": [action, ...], "<model>|review": [action, ...] } or [action, ...].
// An action: {text} | {tool_calls:[{name,arguments}]} | {status,error} | {delay_ms}
//             | {prompt_tokens, completion_tokens} | {when_contains:"...", ...}
import { createServer } from "node:http";
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  writeFileSync,
} from "node:fs";

const PORT = Number(process.env.PRETEND_PORT || 4545);
const LOG = process.env.PRETEND_LOG || "pretend.log";
const NAMES = (process.env.PRETEND_MODELS || "lead,helpers").split(",").filter(Boolean);
const SCRIPT = process.env.PRETEND_SCRIPT || "";
const DUMP_DIR = process.env.PRETEND_DUMP_DIR || "";
const REVIEW_MATCH = process.env.PRETEND_REVIEW_MATCH
  ? new RegExp(process.env.PRETEND_REVIEW_MATCH)
  : null;
const DEFAULT_PROMPT_TOKENS = Number(process.env.PRETEND_PROMPT_TOKENS || 1000);
const DEFAULT_COMPLETION_TOKENS = Number(process.env.PRETEND_COMPLETION_TOKENS || 10);
let dumpSeq = 0;

let script = null;
if (SCRIPT && existsSync(SCRIPT)) {
  try {
    script = JSON.parse(readFileSync(SCRIPT, "utf8"));
  } catch (e) {
    console.error("pretend: cannot read script " + SCRIPT + ": " + e.message);
  }
}
const queues = new Map();
const usedRules = new Set();
const hayOf = (messages) =>
  messages
    .map((m) =>
      typeof m?.content === "string" ? m.content : JSON.stringify(m?.content ?? ""),
    )
    .join("\n");
function takeAction(key, hay) {
  if (!script) return null;
  const list = Array.isArray(script) ? script : script[key];
  if (!Array.isArray(list)) return null;
  const isRule = (a) =>
    a && typeof a === "object" && typeof a.when_contains === "string";
  for (let i = 0; i < list.length; i++) {
    const a = list[i];
    if (isRule(a) && !usedRules.has(`${key}:${i}`) && hay.includes(a.when_contains)) {
      usedRules.add(`${key}:${i}`);
      return a;
    }
  }
  const qkey = Array.isArray(script) ? "__all__" : key;
  if (!queues.has(qkey)) queues.set(qkey, list.filter((a) => !isRule(a)));
  return queues.get(qkey).shift() || null;
}

const log = (entry) =>
  appendFileSync(LOG, JSON.stringify({ ts: Date.now(), ...entry }) + "\n");
const slice = (v, n = 300) => {
  const s = typeof v === "string" ? v : JSON.stringify(v);
  return s ? s.slice(0, n) : "";
};

const server = createServer((req, res) => {
  let body = "";
  req.on("data", (d) => (body += d));
  req.on("end", async () => {
    if (req.method === "GET") {
      res.writeHead(200, { "content-type": "application/json" });
      return res.end(
        JSON.stringify({
          object: "list",
          data: NAMES.map((id) => ({ id, object: "model", context_length: 262144 })),
        }),
      );
    }
    let r = {};
    try {
      r = JSON.parse(body || "{}");
    } catch {
      res.writeHead(400, { "content-type": "application/json" });
      return res.end(JSON.stringify({ error: { message: "bad json" } }));
    }
    const who = r.model;
    const messages = Array.isArray(r.messages) ? r.messages : [];
    const last = messages.at(-1);
    const firstUser = messages.find((m) => m && m.role === "user");
    const toolNames = (r.tools || [])
      .map((t) => t?.function?.name ?? t?.name ?? "?")
      .filter(Boolean);
    const hay = JSON.stringify(messages);
    const isReview = !!(REVIEW_MATCH && REVIEW_MATCH.test(hay));
    log({
      model: who,
      path: req.url,
      stream: !!r.stream,
      n_messages: messages.length,
      n_tools: (r.tools || []).length,
      tool_names: toolNames,
      review_match: isReview,
      last_role: last?.role ?? null,
      last_content: slice(last?.content, 2000),
      first_user: slice(firstUser?.content, 160),
    });
    if (DUMP_DIR) {
      try {
        mkdirSync(DUMP_DIR, { recursive: true });
        dumpSeq++;
        writeFileSync(
          `${DUMP_DIR}/req-${String(dumpSeq).padStart(3, "0")}-${who}.json`,
          JSON.stringify({ ts: Date.now(), seq: dumpSeq, review_match: isReview, body: r }),
        );
      } catch (e) {
        console.error("pretend: dump failed: " + e.message);
      }
    }
    if (!NAMES.includes(who)) {
      res.writeHead(404, { "content-type": "application/json" });
      return res.end(JSON.stringify({ error: { message: `no model named ${who}` } }));
    }
    const key =
      isReview && script && !Array.isArray(script) && Array.isArray(script[`${who}|review`])
        ? `${who}|review`
        : who;
    const action = takeAction(key, hay) || {};
    if (action.delay_ms) await new Promise((go) => setTimeout(go, Number(action.delay_ms)));
    if (action.status && Number(action.status) !== 200) {
      res.writeHead(Number(action.status), { "content-type": "application/json" });
      return res.end(
        JSON.stringify({ error: { message: action.error || `scripted status ${action.status}` } }),
      );
    }
    const calls = Array.isArray(action.tool_calls) ? action.tool_calls : null;
    const msg = calls
      ? {
          role: "assistant",
          content: null,
          tool_calls: calls.map((c, i) => ({
            index: i,
            id: `call_${Date.now()}_${i}`,
            type: "function",
            function: {
              name: c.name,
              arguments:
                typeof c.arguments === "string"
                  ? c.arguments
                  : JSON.stringify(c.arguments ?? {}),
            },
          })),
        }
      : { role: "assistant", content: action.text ?? "Ready." };
    const promptTokens = Number(action.prompt_tokens ?? DEFAULT_PROMPT_TOKENS);
    const completionTokens = Number(action.completion_tokens ?? DEFAULT_COMPLETION_TOKENS);
    const usage = {
      prompt_tokens: promptTokens,
      completion_tokens: completionTokens,
      total_tokens: promptTokens + completionTokens,
    };
    const base = {
      id: `chatcmpl_${Date.now()}_${Math.floor(Math.random() * 1e6)}`,
      created: 1,
      model: who,
    };
    if (!r.stream) {
      res.writeHead(200, { "content-type": "application/json" });
      return res.end(
        JSON.stringify({
          ...base,
          object: "chat.completion",
          choices: [{ index: 0, message: msg, finish_reason: calls ? "tool_calls" : "stop" }],
          usage,
        }),
      );
    }
    res.writeHead(200, { "content-type": "text/event-stream" });
    const s = (o) =>
      res.write("data: " + JSON.stringify({ ...base, object: "chat.completion.chunk", ...o }) + "\n\n");
    s({ choices: [{ index: 0, delta: msg, finish_reason: null }] });
    s({ choices: [{ index: 0, delta: {}, finish_reason: calls ? "tool_calls" : "stop" }] });
    s({ choices: [], usage });
    res.end("data: [DONE]\n\n");
  });
});

server.listen(PORT, "127.0.0.1", () => {
  console.error(`pretend: listening on 127.0.0.1:${PORT} models=${NAMES.join(",")} log=${LOG}`);
});
"""

_METER_MJS = r"""// WO-HERMES stage-1 scratch kit: meter/sidecar (adapted from the real meter).
// Listens on 4546 as the OpenAI-compatible endpoint Hermes is pointed at; forwards every request to the
// pretend model at UPSTREAM (default http://127.0.0.1:4545) keeping the requested model name, counts calls
// per model name (calls / in / cached / out / most), and writes meter.json (METER_OUT) on every change.
// GET / returns the meter status JSON; GET /v1/models proxies to the pretend model.
import { createServer, request } from "node:http";
import { renameSync, writeFileSync } from "node:fs";

const PORT = Number(process.env.METER_PORT || 4546);
const UP = new URL(process.env.UPSTREAM || "http://127.0.0.1:4545");
const OUT = process.env.METER_OUT || "meter.json";
const AT_ONCE = Number(process.env.AT_ONCE || 3);
const MODELS = (process.env.METER_MODELS || "lead,helpers").split(",").filter(Boolean);
const calls = [];
const nameless = [];
let open = 0;
const line = [];
const next = () => {
  while (open < AT_ONCE && line.length) {
    open++;
    line.shift()();
  }
};

function snapshot() {
  const now = Date.now();
  const sum = {};
  for (const c of calls) {
    const t = (sum[c.who] ??= { calls: 0, in: 0, cached: 0, out: 0, most: 0 });
    t.calls++;
    t.in += c.in;
    t.cached += c.cached;
    t.out += c.out;
    t.most = Math.max(t.most, c.in);
  }
  let top = 0;
  let k = 0;
  for (const [, d] of calls
    .filter((c) => c.from)
    .flatMap((c) => [
      [c.from, 1],
      [c.to ?? now, -1],
    ])
    .sort((a, b) => a[0] - b[0] || a[1] - b[1])) {
    top = Math.max(top, (k += d));
  }
  return {
    now,
    open: calls.filter((c) => c.to === null).length,
    most_at_once: top,
    per_model: sum,
    calls,
    nameless,
  };
}

function writeMeter() {
  try {
    const tmp = `${OUT}.tmp`;
    writeFileSync(tmp, JSON.stringify(snapshot(), null, 1));
    renameSync(tmp, OUT);
  } catch (e) {
    console.error("meter: cannot write " + OUT + ": " + e.message);
  }
}

createServer((q, a) => {
  if (q.method === "GET") {
    if (q.url === "/" || q.url === "/stats") {
      a.writeHead(200, { "content-type": "application/json" });
      return a.end(JSON.stringify(snapshot()));
    }
    // Model list: proxy upstream.
    const up = request(
      { host: UP.hostname, port: UP.port || 80, path: q.url, method: "GET" },
      (u) => {
        a.writeHead(u.statusCode || 200, { "content-type": u.headers["content-type"] || "application/json" });
        u.pipe(a);
      }
    );
    up.on("error", (x) => {
      a.writeHead(502, { "content-type": "application/json" });
      a.end(JSON.stringify({ error: { message: String(x.message || x) } }));
    });
    return up.end();
  }
  const chunks = [];
  q.on("data", (d) => chunks.push(d));
  q.on("end", async () => {
    let r = {};
    try {
      r = JSON.parse(Buffer.concat(chunks));
    } catch {}
    const model = r.model;
    if (!MODELS.includes(model)) {
      nameless.push(model ?? q.url);
      writeMeter();
      a.writeHead(404, { "content-type": "application/json" });
      return a.end(JSON.stringify({ error: { message: `no model named ${model}` } }));
    }
    const e = {
      who: model,
      model,
      asked: Date.now(),
      from: null,
      first: null,
      to: null,
      in: 0,
      cached: 0,
      out: 0,
      think: 0,
      status: null,
    };
    calls.push(e);
    writeMeter();
    let gone = false;
    let up;
    let tail = "";
    const count = () => {
      let g;
      for (const l of tail.split("\n"))
        if (l.startsWith("data: {"))
          try {
            g = JSON.parse(l.slice(6)).usage ?? g;
          } catch {}
      if (!g)
        try {
          g = JSON.parse(tail).usage;
        } catch {}
      if (g)
        Object.assign(e, {
          in: g.prompt_tokens ?? 0,
          cached: g.prompt_tokens_details?.cached_tokens ?? 0,
          out: g.completion_tokens ?? 0,
          think: g.completion_tokens_details?.reasoning_tokens ?? 0,
        });
      return !!g;
    };
    a.on("close", () => {
      if (e.to === null) {
        gone = true;
        e.to = Date.now();
        if (!count()) e.cut = true;
        up?.destroy();
        writeMeter();
        if (e.from) {
          open--;
          next();
        }
      }
    });
    await new Promise((go) => {
      line.push(go);
      next();
    });
    if (gone) {
      open--;
      return next();
    }
    e.from = Date.now();
    const body = JSON.stringify({
      ...r,
      model,
      ...(r.stream ? { stream_options: { include_usage: true } } : {}),
    });
    writeMeter();
    up = request(
      {
        host: UP.hostname,
        port: UP.port || 80,
        path: q.url,
        method: "POST",
        headers: {
          "content-type": "application/json",
          "content-length": Buffer.byteLength(body),
        },
      },
      (u) => {
        e.status = u.statusCode;
        a.writeHead(u.statusCode || 200, {
          "content-type": u.headers["content-type"] ?? "application/json",
        });
        u.on("data", (d) => {
          e.first ??= Date.now();
          tail = (tail + d).slice(-60000);
          a.write(d);
        });
        u.on("end", () => {
          count();
          if (e.to === null) {
            e.to = Date.now();
            open--;
            writeMeter();
            next();
          }
          a.end();
        });
      }
    );
    up.on("error", (x) => {
      if (e.to === null) {
        e.to = Date.now();
        e.status = String(x.code ?? x.message);
        open--;
        writeMeter();
        next();
        if (!a.headersSent) a.writeHead(502);
        a.end();
      }
    });
    up.end(body);
  });
}).listen(PORT, "127.0.0.1", () => {
  console.error(`meter: listening on 127.0.0.1:${PORT} upstream=${UP.origin} models=${MODELS.join(",")} out=${OUT}`);
});
"""
