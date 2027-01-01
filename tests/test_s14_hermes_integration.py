"""S14 on Hermes — the whole way through the REAL runner, the REAL grader image and a REAL Hermes.

WHAT THIS PROVES (one slow integration test file, real Docker, real grader)
--------------------------------------------------------------------------
Six S14 sub-scenarios on the Hermes 1.1.2 harness, each driven through the
production CLI (``scripts/run_cumulative.py run --harness hermes``), a real
``opendyno-try-harness:hermes-1.1.2`` cell container, a real
``bench-grader:backgammon`` grading pass, and a scripted OpenAI-compatible
model (``PretendModel``) whose responses carry ``read_file``/``write_file``/
``terminal`` tool calls that Hermes's OWN tools execute inside the cell,
writing the golden code into ``/work``:

1. THREE PHASES PASS — the real grader reports PASS on phases 1, 2 and 3
   (and on every phase after them, up to the stop).
2. ONE TRY FAILS THEN IS FIXED — phase 1 first writes a deliberately wrong
   ``src/game.ts`` (the scaffold's ``not implemented`` stubs plus a marker), the
   real grader FAILS it, the harness delivers the feedback prompt to the model,
   the model writes the golden file, and the next grade PASSES.
3. ONE CONTEXT CLEAN-UP — a separate short run with ``BENCH_COMPACT_ABOVE=70``:
   at the phase-2 send point OpenDyno's compact rule fires once on Hermes (a
   real Hermes ``session.mutate compress``; live
   ``compaction {who:"opendyno", status:"done"}``), Hermes's own auto-compression
   is disabled in the cell's real ``config.yaml`` (``compression.enabled: false``),
   and the run continues (phase 2 is built and graded PASS).
4. ONE STOP + RESUME — the whole-way run is stopped mid-way with SIGINT (the
   board's Stop), resumed from ``checkpoints/cp-13`` (phase 12) through
   ``--resume-checkpoint`` with the operator pause released by the test, and the
   resumed cell completes ``gates_green``.
5. A SPEND LIMIT ENDS A RUN — a separate run with prices and a $0.39 limit ends
   with stop reason ``spend_limit`` after the first billed call (its cached-heavy
   call costs $0.39 at the card's cache-read rate, far under the $2.10 the input
   rate would charge).

WHAT IS REAL AND WHAT THE PRETEND MODEL STANDS IN FOR
-----------------------------------------------------
REAL: the CLI, the cumulative sequencer, ``RealSessionRunner`` and
``ChallengeRunner``, the phase plan (``prompts/phase-plan.json``), the grader
image (verified CURRENT before the first run, never built and never overlaid
with ``gates_dir``), the Hermes worker container, Hermes's gateway WebSocket,
Hermes's ``read_file``/``write_file``/``terminal`` tools (they write the golden
files into ``/work`` — nothing is copied in by the test; Hermes's
``write_file`` refuses an existing unread file, so every golden write is
preceded by a ``read_file``), the feedback round, the operator pause protocol
(``hold-ui.json`` + ``RELEASE_HOLD``), the checkpoint/resume path, and the spend
meter.

THE PRETEND MODEL stands in ONLY for the remote LLM: an in-process
OpenAI-compatible HTTP server the egress sidecar forwards to, scripted in this
file to emit the golden bytes as Hermes tool calls.

SKIPS LOUDLY when docker, a CURRENT ``bench-grader:backgammon`` (label
``bench.grader.source_digest`` equal to today's source digest) or the
``opendyno-try-*`` worker images are absent. It never fakes a grade and never
builds the grader.

Run alone::

    BENCH_IMAGE_PREFIX=opendyno-try PYTHONPATH=$PWD nice -n 10 .venv/bin/python \\
        -m pytest tests/test_s14_hermes_integration.py -m slow -o addopts="" -q -x
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
TASK_DIR = REPO / "task" / "backgammon"
GOLDEN = TASK_DIR / "golden"
SCAFFOLD = TASK_DIR / "scaffold"
RUN_CUMULATIVE = REPO / "scripts" / "run_cumulative.py"
PYTHON = sys.executable
IMAGE_PREFIX = os.environ.get("BENCH_IMAGE_PREFIX") or "opendyno-try"

GOLDEN_FILES: tuple[str, ...] = (
    "package.json",
    "src/game.ts",
    "src/ai.ts",
    "src/server.ts",
    "public/index.html",
    "public/style.css",
    "public/app.js",
    "src/test.ts",
)

#: Which golden files the model writes with Hermes's ``write_file`` tool in each
#: build phase. Phases 5-13 change no file in the plan; the model uses Hermes's
#: ``terminal`` tool to add a marker file under ``public/`` so the build step
#: counts as code changed (no hand-over).
PHASE_WRITES: dict[int, tuple[str, ...]] = {
    1: ("package.json", "src/game.ts"),
    2: ("src/ai.ts",),
    3: ("src/server.ts",),
    4: ("public/index.html", "public/style.css", "public/app.js"),
    14: ("src/test.ts",),
}

#: The phase at which the stop/resume test cuts the run (check-point cp-13).
STOP_BUILD_PHASE = 12


# ── prerequisites: docker, a CURRENT grader image, the try worker images ─────


def _prereqs() -> tuple[bool, str]:
    if shutil.which("docker") is None:
        return False, "docker is not on PATH — real grading needs docker"
    from harness.challenge_spec import default_spec
    from harness.grader_image import IMAGE, source_digest
    from harness.harness_versions import VERSIONS

    r = subprocess.run(
        ["docker", "image", "inspect", IMAGE],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        return (
            False,
            f"{IMAGE} image not available (docker image inspect rc={r.returncode})",
        )
    expected = source_digest(
        default_spec().grader_dir, REPO / "images" / "grader" / "Dockerfile"
    )
    label = subprocess.run(
        [
            "docker",
            "image",
            "inspect",
            IMAGE,
            "--format",
            '{{ index .Config.Labels "bench.grader.source_digest" }}',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    baked = (label.stdout or "").strip()
    if baked != expected:
        detail = (
            f"{IMAGE} is STALE (baked digest {baked!r} != source digest "
            f"{expected!r}) — the test never grades with a stale image and "
            "never builds the grader"
        )
        return False, detail
    images = [f"{IMAGE_PREFIX}-box:v1"] + [
        f"{IMAGE_PREFIX}-harness:{entry.harness}-{entry.version}"
        for entry in VERSIONS.values()
    ]
    missing = [
        img
        for img in images
        if subprocess.run(
            ["docker", "image", "inspect", img],
            capture_output=True,
            text=True,
            check=False,
        ).returncode
        != 0
    ]
    if missing:
        return (
            False,
            "worker/harness images missing: "
            + ", ".join(missing)
            + " — build with: BENCH_IMAGE_PREFIX="
            + IMAGE_PREFIX
            + " scripts/rebuild_worker_image.py",
        )
    return True, ""


_PREREQS_OK, _PREREQS_DETAIL = _prereqs()
REQUIRES_REAL_HERMES_RUN = pytest.mark.skipif(not _PREREQS_OK, reason=_PREREQS_DETAIL)


# ── the scripted OpenAI-compatible model that drives Hermes's real tools ──────

_PHASE_RE = re.compile(r"You are in phase (\d+):")


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""


def _last_user_text(messages: list[Any]) -> str:
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            return _content_text(message.get("content"))
    return ""


def _system_text(messages: list[Any]) -> str:
    return "\n".join(
        _content_text(message.get("content"))
        for message in messages
        if isinstance(message, dict) and message.get("role") in ("system", "developer")
    )


def _phase_from_build_prompt(text: str) -> int | None:
    match = _PHASE_RE.search(text or "")
    return int(match.group(1)) if match else None


class _HermesScript:
    """The scripted model's behaviour: write golden files via Hermes's tools.

    Hermes's ``write_file`` refuses an existing file the task has not fully read
    (stale-overwrite guard; the cell env does NOT disable it), so every golden
    write is preceded by a ``read_file`` of the same path. When ``extra_reads``
    is set, phase 1 also makes that many no-op ``read_file`` rounds (each one an
    assistant tool call plus its tool result) so the lead session exceeds
    Hermes's compress minimum (>7 messages; ≥25 here) before the phase-2 send
    point.
    """

    def __init__(
        self,
        *,
        fail_phase_one: bool = False,
        extra_reads: int = 0,
        spend_usage: dict[str, Any] | None = None,
        phase_delays: dict[int, float] | None = None,
        write_nothing: bool = False,
    ) -> None:
        self.golden = {
            rel: (GOLDEN / rel).read_text(encoding="utf-8") for rel in GOLDEN_FILES
        }
        self.scaffold_game = (SCAFFOLD / "src" / "game.ts").read_text(encoding="utf-8")
        self.fail_phase_one = bool(fail_phase_one)
        self.extra_reads = int(extra_reads)
        self.spend_usage = dict(spend_usage or {})
        self.phase_delays = dict(phase_delays or {})
        self.write_nothing = bool(write_nothing)
        self.records: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._call = 0
        self.wrong_written = False
        self.need_fix = False
        self.fixed = False
        self._current_phase: int | None = None
        self._current_delay = 0.02
        self._extra_reads_left = 0

    # ── script installation (one callable that keeps itself at the head) ─────
    def install(self, model: Any) -> None:
        def _step(body: dict[str, Any]) -> dict[str, Any]:
            # PretendModel advances a callable step's index before calling it;
            # re-registering keeps this one script answering every request.
            model.set_script([_step])
            return self._answer(body)

        model.set_script([_step])

    # ── helpers ──────────────────────────────────────────────────────────────
    def _usage(self) -> dict[str, Any]:
        # A real OpenAI-compatible provider's usage: 1000 prompt tokens of which
        # 900 were cached reads, and 40 completion tokens of which 10 were
        # thinking — so fresh 100, cached 900, answers 30, thinking 10 per call.
        # The wire's total_tokens is prompt + completion (1040), which
        # PretendModel's normaliser fills in.
        if self.spend_usage:
            return dict(self.spend_usage)
        return {
            "prompt_tokens": 1000,
            "completion_tokens": 40,
            "prompt_tokens_details": {"cached_tokens": 900},
            "completion_tokens_details": {"reasoning_tokens": 10},
        }

    def _chat(self, content: str, *, delay: float) -> dict[str, Any]:
        return {
            "kind": "chat",
            "content": content,
            "usage": self._usage(),
            "delay_s": delay,
            "chunk_size": 16000,
        }

    def _tool_read(self, path: str) -> dict[str, Any]:
        self._call += 1
        return {
            "id": f"call_s14_{self._call}",
            "name": "read_file",
            "arguments": {"path": path},
        }

    def _tool_write(self, path: str, content: str) -> dict[str, Any]:
        self._call += 1
        return {
            "id": f"call_s14_{self._call}",
            "name": "write_file",
            "arguments": {"path": path, "content": content},
        }

    def _tool_terminal(self, command: str) -> dict[str, Any]:
        self._call += 1
        return {
            "id": f"call_s14_{self._call}",
            "name": "terminal",
            "arguments": {"command": command},
        }

    def _write_actions(self, rels: tuple[str, ...]) -> list[dict[str, Any]]:
        # Hermes's write_file refuses an existing file this task has not fully
        # read: emit a read_file immediately before every write_file (in the
        # same assistant message; Hermes runs the pair in order).
        actions: list[dict[str, Any]] = []
        for rel in rels:
            actions.append(self._tool_read(f"/work/{rel}"))
            actions.append(self._tool_write(f"/work/{rel}", self.golden[rel]))
        return actions

    def _plan_for_phase(
        self, phase: int, _user_text: str
    ) -> tuple[list[dict[str, Any]], float]:
        if self.write_nothing:
            return [], 0.02
        if phase == 1 and self.fail_phase_one and not self.wrong_written:
            self.wrong_written = True
            self.need_fix = True
            wrong = (
                self.scaffold_game
                + "\n// S14 deliberately wrong copy: the stubs still throw not implemented\n"
            )
            return (
                [
                    self._tool_read("/work/src/game.ts"),
                    self._tool_write("/work/src/game.ts", wrong),
                ],
                0.02,
            )
        if phase in PHASE_WRITES:
            actions = self._write_actions(PHASE_WRITES[phase])
            if phase == 1 and self.extra_reads:
                self._extra_reads_left = self.extra_reads
            if phase == 3:
                actions.append(self._tool_terminal("ls -1 /work/src"))
            return actions, self.phase_delays.get(phase, 0.02)
        if 5 <= phase <= 13:
            command = f"printf 'phase {phase}\\n' >> /work/public/s14-phase-notes.txt"
            return (
                [self._tool_terminal(command)],
                self.phase_delays.get(phase, 0.02),
            )
        return [], 0.02

    def _record(self, record: dict[str, Any]) -> None:
        with self._lock:
            self.records.append(record)

    def _answer(self, body: dict[str, Any]) -> dict[str, Any]:
        messages = body.get("messages") if isinstance(body, dict) else []
        messages = messages if isinstance(messages, list) else []
        tools = body.get("tools") if isinstance(body, dict) else None
        tools = tools if isinstance(tools, list) else []
        last = messages[-1] if messages else {}
        role = last.get("role") if isinstance(last, dict) else None
        last_user = _last_user_text(messages)
        is_summary = (
            not tools
            or "context summarization assistant" in _system_text(messages)
            or "summarization agent creating a context checkpoint"
            in _system_text(messages)
            or "<conversation>" in last_user
            or last_user.lstrip().startswith("# Conversation")
            or last_user.lstrip().startswith("TURNS TO SUMMARIZE")
        )
        if is_summary:
            self._record(
                {
                    "kind": "summary",
                    "role": role,
                    "user": last_user[:200],
                    "actions": ["summarize"],
                }
            )
            return self._chat(
                "S14 compaction summary: the backgammon project is in /work.",
                delay=0.02,
            )
        if role == "tool":
            with self._lock:
                phase = self._current_phase
                delay = self._current_delay
                extra_action = None
                if self._extra_reads_left > 0:
                    self._extra_reads_left -= 1
                    extra_action = self._tool_read("/work/src/game.ts")
            if extra_action is not None:
                # A no-op read round: assistant tool call + tool result each add
                # a message so the session exceeds Hermes's compress minimum.
                self._record(
                    {
                        "kind": "read",
                        "role": role,
                        "phase": phase,
                        "actions": [("read_file", "/work/src/game.ts")],
                    }
                )
                return {
                    "kind": "chat",
                    "content": "",
                    "tool_calls": [extra_action],
                    "usage": self._usage(),
                    "delay_s": delay,
                    "chunk_size": 16000,
                }
            self._record(
                {
                    "kind": "done",
                    "role": role,
                    "phase": phase,
                    "actions": ["done"],
                }
            )
            return self._chat("Done.", delay=delay)
        # A new user prompt: a build step or a feedback/repair round.
        with self._lock:
            phase = _phase_from_build_prompt(last_user)
            if phase is not None:
                actions, delay = self._plan_for_phase(phase, last_user)
            elif self.need_fix:
                actions = self._write_actions(("package.json", "src/game.ts"))
                self.need_fix = False
                self.fixed = True
                delay = 0.02
            else:
                actions, delay = [], 0.02
            self._current_phase = phase
            self._current_delay = delay
        self._record(
            {
                "kind": "prompt",
                "role": role,
                "phase": phase,
                "user": last_user,
                "actions": [
                    (
                        a["name"],
                        a["arguments"].get("path") or a["arguments"].get("command"),
                    )
                    for a in actions
                ],
            }
        )
        if actions:
            return {
                "kind": "chat",
                "content": "",
                "tool_calls": actions,
                "usage": self._usage(),
                "delay_s": delay,
                "chunk_size": 16000,
            }
        return self._chat("Done.", delay=delay)


# ── operator pause protocol + CLI subprocess plumbing ────────────────────────


class _PauseOperator:
    """Plays the operator: releases hold-ui pauses by creating RELEASE_HOLD."""

    def __init__(
        self,
        cell_dir: Path,
        *,
        on_pause: Callable[[int], None] | None = None,
    ) -> None:
        self.cell_dir = cell_dir
        self.state = cell_dir / "hold-ui.json"
        self.release = cell_dir / "RELEASE_HOLD"
        self.on_pause = on_pause
        self.count = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> _PauseOperator:
        self._thread = threading.Thread(
            target=self._loop, name="s14-pause-operator", daemon=True
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        handled = False
        while not self._stop.is_set():
            exists = self.state.is_file()
            if exists and not handled:
                handled = True
                self.count += 1
                if self.on_pause is None:
                    self.release.write_text("released by the s14 test operator\n")
                else:
                    self.on_pause(self.count)
            elif not exists and handled:
                handled = False
            time.sleep(0.1)


#: Runs the CLI through one ``execv`` after resetting SIGINT to its default
#: (same PID, no extra process; ``preexec_fn`` is unsafe with threads).
_SIGINT_DEFAULT_WRAPPER = (
    "import os, signal, sys; "
    "signal.signal(signal.SIGINT, signal.SIG_DFL); "
    "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])"
)


def _cli_env(tmp: Path, compact: str | None) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "PYTHONPATH": str(REPO),
            "BENCH_IMAGE_PREFIX": IMAGE_PREFIX,
            "BENCH_COMPACT_ABOVE": "off" if compact is None else str(compact),
            "BENCH_HELPERS": "off",
            "BENCH_DOTENV": str(tmp / "no-dotenv.env"),
            "BENCH_NOTICES": str(tmp / "notices.jsonl"),
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


class _CliRun:
    """One real ``scripts/run_cumulative.py run`` subprocess in its own campaign."""

    def __init__(
        self,
        root: Path,
        campaign: str,
        *,
        card: dict[str, Any],
        compact: str | None,
        spend_limit: float | None = None,
        pause: bool = False,
        resume_checkpoint: Path | None = None,
        resume_phase: int | None = None,
        label: str = "run",
    ) -> None:
        self.root = root
        self.campaign_dir = root / campaign
        self.campaign_dir.mkdir(parents=True, exist_ok=True)
        self.card_path = self.campaign_dir / "model-card.json"
        self.card_path.write_text(json.dumps(card, indent=2) + "\n", encoding="utf-8")
        self.manifest = self.campaign_dir / "manifest.json"
        self.cell_dir = self.campaign_dir / "variantA" / "cell-0000"
        self.stdout_path = root / f"{label}.stdout.log"
        self.stderr_path = root / f"{label}.stderr.log"
        self.proc: subprocess.Popen[bytes] | None = None
        argv = [
            PYTHON,
            "-c",
            _SIGINT_DEFAULT_WRAPPER,
            str(RUN_CUMULATIVE),
            "--manifest",
            str(self.manifest),
            "--model-card",
            str(self.card_path),
            "--harness",
            "hermes",
            "--task",
            "backgammon",
            "--seed",
            "1",
        ]
        if spend_limit is not None:
            argv += ["--spend-limit", str(spend_limit)]
        argv += ["run", "--variant", "a"]
        if pause:
            argv.append("--pause-after-grade")
        if resume_checkpoint is not None:
            argv += [
                "--resume-checkpoint",
                str(resume_checkpoint),
                "--resume-phase",
                str(resume_phase),
            ]
        self.argv = argv
        self._env = _cli_env(root, compact)

    def start(self) -> _CliRun:
        with (
            open(self.stdout_path, "wb") as out,
            open(self.stderr_path, "wb") as err,
        ):
            self.proc = subprocess.Popen(
                self.argv,
                cwd=str(REPO),
                env=self._env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
            )
        return self

    def stop_signal(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)

    def stop_and_wait(self, timeout_s: float) -> int | None:
        if self.proc is None:
            return None
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)
        try:
            return self.proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return self.proc.wait(timeout=15)

    def wait(self, timeout_s: float) -> int:
        assert self.proc is not None
        return self.proc.wait(timeout=timeout_s)

    @property
    def stdout_text(self) -> str:
        return (
            self.stdout_path.read_text(encoding="utf-8", errors="replace")
            if self.stdout_path.is_file()
            else ""
        )

    @property
    def log_text(self) -> str:
        parts = []
        for path in (self.stdout_path, self.stderr_path):
            if path.is_file():
                parts.append(path.read_text(encoding="utf-8", errors="replace"))
        return "\n".join(parts)

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


def _model_card(port: int, model_id: str, *, price: dict[str, float]) -> dict[str, Any]:
    return {
        "provider": "pretend",
        "provider_name": "Pretend",
        "base_url": f"http://127.0.0.1:{port}/v1",
        "key": None,
        "model": model_id,
        "context": 262_144,
        "output": 32_000,
        "price": price,
    }


#: The bill's five DISJOINT token kinds — the fields ``cost.json``'s
#: ``phases.total`` carries and :meth:`harness.model_card.Price.cost_usd` prices.
BILL_KINDS: tuple[str, ...] = (
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
)


def _provider_usage(model: Any) -> dict[str, int]:
    """The provider's OWN count: every ANSWERED chat call's usage, summed.

    Reads :meth:`PretendModel.chat_requests` — the pretend model's own per-call
    usage objects — and reduces each to the bill's five disjoint kinds: the
    fresh prompt apart from the cached read, and the thinking apart from the
    answers (OpenAI completion tokens include reasoning). Writes are 0 because
    this script never sends a cache-write count. A request with no ``usage``
    object was aborted before the provider answered (e.g. a Stop mid-call) and
    is not a provider call anyone was billed for, so it is not counted.
    """
    totals = {kind: 0 for kind in BILL_KINDS}
    turns = 0
    for entry in model.chat_requests():
        usage = entry.get("usage")
        if not isinstance(usage, dict):
            continue
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        prompt_details = usage.get("prompt_tokens_details")
        prompt_details = prompt_details if isinstance(prompt_details, dict) else {}
        completion_details = usage.get("completion_tokens_details")
        completion_details = (
            completion_details if isinstance(completion_details, dict) else {}
        )
        cached = int(prompt_details.get("cached_tokens") or 0)
        reasoning = int(completion_details.get("reasoning_tokens") or 0)
        totals["input_tokens"] += prompt - cached
        totals["output_tokens"] += completion - reasoning
        totals["reasoning_tokens"] += reasoning
        totals["cache_read_tokens"] += cached
        turns += 1
    totals["turns"] = turns
    return totals


#: One standard provider call as the bill's five disjoint kinds see it:
#: ``_HermesScript._usage()``'s 1000 prompt (900 cached) / 40 completion
#: (10 reasoning) → fresh 100, cached 900, answers 30, thinking 10, no writes.
_UNBILLED_CALL: dict[str, int] = {
    "input_tokens": 100,
    "cache_read_tokens": 900,
    "output_tokens": 30,
    "reasoning_tokens": 10,
    "cache_write_tokens": 0,
}


def _provider_billable_usage(
    provider: dict[str, int], *, unbilled: int
) -> dict[str, int]:
    """The provider's own totals minus ``unbilled`` standard calls it answered.

    One answered provider call is legitimately never persisted by Hermes: a
    stop-time in-flight request answered after teardown. (The no-turn aux
    compaction summary IS now billed via the client's ``aux-usage.jsonl``.)
    """
    adjusted = {
        kind: provider[kind] - unbilled * _UNBILLED_CALL[kind] for kind in BILL_KINDS
    }
    adjusted["turns"] = provider["turns"] - unbilled
    return adjusted


def _bill_total(cell_dir: Path) -> dict[str, Any]:
    """One cell's ``cost.json`` total bucket (five kinds + turns + cost_usd)."""
    cost = json.loads((cell_dir / "cost.json").read_text(encoding="utf-8"))
    return cost["phases"]["total"]


def _expected_cost_usd(price: dict[str, float], counts: dict[str, int]) -> float:
    """Price five kinds with the card's OWN rates (dollars per million tokens)."""
    return (
        counts["input_tokens"] * price["in"]
        + counts["cache_read_tokens"] * price["cache_read"]
        + counts["cache_write_tokens"] * price["cache_write"]
        + (counts["output_tokens"] + counts["reasoning_tokens"]) * price["out"]
    ) / 1_000_000


def _rows(run_dir: Path) -> list[dict[str, Any]]:
    path = run_dir / "live.jsonl"
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _report(cell_dir: Path, attempt: int) -> dict[str, Any] | None:
    path = cell_dir / f"attempt-{attempt}-report.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _checkpoint(cell_dir: Path, build_phase: int) -> Path | None:
    root = cell_dir / "checkpoints"
    if not root.is_dir():
        return None
    for cp in sorted(root.glob("cp-*")):
        meta = cp / "cp.json"
        if not (meta.is_file() and (cp / "tree").is_dir()):
            continue
        try:
            payload = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if payload.get("build_phase") == build_phase:
            return cp
    return None


def _wait_until(
    what: Callable[[], Any],
    *,
    timeout_s: float,
    what_name: str,
    proc: subprocess.Popen[bytes] | None = None,
) -> Any:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        value = what()
        if value:
            return value
        if proc is not None and proc.poll() is not None:
            value = what()
            if value:
                return value
            raise AssertionError(
                f"process exited rc={proc.returncode} before {what_name}"
            )
        time.sleep(0.15)
    raise AssertionError(f"timed out after {timeout_s:.0f}s waiting for {what_name}")


def _docker(*argv: str, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *argv],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _cleanup_run_artifacts(root: Path, token: str) -> None:
    """Remove ONLY the containers/volumes/networks this test's temp dir names.

    Every name is harvested from the test's own log/json files (plus anything
    docker still lists that carries this test's unique model token). Never a
    prune, never a prefix-wide sweep: a sibling run's containers are not ours.
    """
    texts: list[str] = []
    for path in root.rglob("*"):
        if path.is_file() and path.suffix in {
            ".log",
            ".json",
            ".jsonl",
            ".txt",
            ".json2",
        }:
            try:
                texts.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    blob = "\n".join(texts)
    names: set[str] = set()
    for match in re.findall(
        r"bench-(?:cell|egress|play|grade|model-probe)[A-Za-z0-9_.-]*[A-Za-z0-9]", blob
    ):
        names.add(match)
    # run identities let us recompute names that were never printed verbatim.
    identities = set(re.findall(r"bench-cell-[A-Za-z0-9_.-]+?-([0-9a-f]{12})\b", blob))
    for identity in identities:
        with contextlib.suppress(Exception):
            from harness.egress import egress_container_name

            names.add(egress_container_name(identity))
    for name in list(names):
        if name.startswith("bench-cell-") and not name.endswith("-session-db"):
            names.add(f"{name}-session-db")
    # anything docker still lists that carries the unique model token is ours too.
    listing = _docker("ps", "-a", "--format", "{{.Names}}")
    for line in (listing.stdout or "").splitlines():
        name = line.strip()
        if name and token and token in name and name.startswith("bench-"):
            names.add(name)
    for name in sorted(names):
        if not name.startswith("bench-"):
            continue
        if name.startswith("bench-play-") and name.endswith("-net"):
            _docker("network", "rm", name)
            continue
        if name.startswith("bench-cell-") and name.endswith("-session-db"):
            _docker("volume", "rm", "-f", name)
            continue
        _docker("rm", "-f", name)
        if name.startswith("bench-play-") and name.endswith("-cand"):
            base = name[: -len("-cand")]
            _docker("network", "rm", base + "-net")
        if re.fullmatch(r"bench-cell-[A-Za-z0-9_.-]+-[0-9a-f]{12}", name):
            _docker("volume", "rm", "-f", name + "-session-db")


def _remaining_for_token(token: str) -> list[str]:
    out = _docker("ps", "-a", "--format", "{{.Names}}")
    return [
        line.strip()
        for line in (out.stdout or "").splitlines()
        if line.strip().startswith("bench-") and token in line
    ]


@pytest.fixture
def restore_results_ledger():
    """Keep the host results ledger untouched by these test runs."""
    ledger = REPO / "data" / "results-ledger.jsonl"
    existed = ledger.exists()
    before = ledger.read_bytes() if existed else b""
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            if existed:
                ledger.write_bytes(before)
            elif ledger.exists():
                ledger.unlink()


def _start_model(model_id: str) -> Any:
    from tests.conformance.shared.pretend_model import PretendModel

    model = PretendModel(models={model_id: 262_144}).start()
    model.default_delay_s = 0.02
    return model


def _write_paths(script: _HermesScript) -> set[str]:
    return {
        str(action[1])
        for record in script.records
        for action in record.get("actions", [])
        if isinstance(action, tuple) and action[0] == "write_file"
    }


def _bash_commands(script: _HermesScript) -> list[str]:
    return [
        str(action[1])
        for record in script.records
        for action in record.get("actions", [])
        if isinstance(action, tuple) and action[0] == "terminal"
    ]


def _yaml_section_value(text: str, section: str, key: str) -> str | None:
    """Read one ``section:`` / ``key: value`` scalar from Hermes's config.yaml.

    PyYAML is not a test dependency; Hermes's generated config is a flat map of
    top-level sections whose children are two-space indented (occasionally
    doubled) keys, so a minimal line walk is enough for the ``compression.enabled``
    check.
    """
    current: str | None = None
    value: str | None = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            current = line.split(":", 1)[0].strip()
            continue
        if current != section:
            continue
        stripped = line.strip()
        if stripped.startswith(f"{key}:"):
            value = stripped.split(":", 1)[1].strip()
    return value


# ── scenario 1 + 2 + 4: three phases pass, one try fails and is fixed, stop+resume


@pytest.mark.slow
@pytest.mark.serial
@REQUIRES_REAL_HERMES_RUN
@pytest.mark.timeout(5400)
def test_s14_hermes_three_phases_pass_one_try_fails_fixed_stop_resume_completes(
    tmp_path: Path, restore_results_ledger: None
) -> None:
    root = tmp_path.resolve()
    token = f"s14main{os.getpid()}"
    model = _start_model(token)
    script = _HermesScript(fail_phase_one=True, phase_delays={13: 3.0})
    script.install(model)
    card = _model_card(
        model.port,
        token,
        price={"in": 1.0, "out": 1.0, "cache_read": 0.1, "cache_write": 1.0},
    )
    run_a: _CliRun | None = None
    run_b: _CliRun | None = None
    operator: _PauseOperator | None = None
    try:
        # ── A: the whole build run, stopped mid-way after phase 12 passed ────
        run_a = _CliRun(root, "campaignA", card=card, compact=None, label="a").start()
        cell_a = run_a.cell_dir

        def _phase12_done() -> Path | None:
            report = _report(cell_a, 13)
            if not report or report.get("verdict") != "PASS":
                return None
            return _checkpoint(cell_a, STOP_BUILD_PHASE)

        cp12 = _wait_until(
            _phase12_done,
            timeout_s=3600,
            what_name="phase 12 PASS report + check-point",
            proc=run_a.proc,
        )
        run_a.stop_signal()
        run_a.wait(180)
        rows_a = _rows(cell_a)
        ends_a = [r for r in rows_a if r.get("kind") == "cell.end"]
        assert ends_a and ends_a[-1].get("terminal_reason") == "stopped", ends_a[-1:]

        # ── scenario 2: one try fails then is fixed ─────────────────────────
        first = _report(cell_a, 1)
        second = _report(cell_a, 2)
        assert first is not None and first.get("verdict") == "FAIL", first
        assert second is not None and second.get("verdict") == "PASS", second
        assert first.get("layer") is None and second.get("layer") is None
        attempt_ends_a = [r for r in rows_a if r.get("kind") == "attempt.end"]
        p1_ends = [r for r in attempt_ends_a if r.get("phase_index") == 1]
        assert [r.get("verdict") for r in p1_ends[:2]] == ["FAIL", "PASS"], p1_ends[:2]
        # the feedback round really reached the model, as a non-build prompt with
        # the phase-1 conformance line, and its next write was the golden file
        prompt_records = [r for r in script.records if r["kind"] == "prompt"]
        wrong_idx = next(
            i
            for i, r in enumerate(prompt_records)
            if r.get("phase") == 1
            and any(
                isinstance(a, tuple)
                and a[0] == "write_file"
                and str(a[1]).endswith("src/game.ts")
                for a in r["actions"]
            )
        )
        feedback_idx = next(
            (
                i
                for i, r in enumerate(prompt_records)
                if i > wrong_idx
                and r.get("phase") is None
                and "You are working on phase 1:" in str(r.get("user", ""))
            ),
            None,
        )
        assert feedback_idx is not None, (
            "the feedback prompt after the FAIL never reached the model"
        )
        fixed = prompt_records[feedback_idx]
        assert any(
            isinstance(a, tuple)
            and a[0] == "write_file"
            and a[1] == "/work/src/game.ts"
            for a in fixed["actions"]
        ), fixed
        assert "step=feedback-injection" in run_a.log_text

        # ── scenario 1: THREE PHASES PASS (real grader reports) ─────────────
        for attempt, phase_index in ((2, 1), (3, 2), (4, 3)):
            report = _report(cell_a, attempt)
            assert report is not None and report.get("verdict") == "PASS", (
                attempt,
                report,
            )
            assert report.get("layer") is None
        pass_ends = [
            r
            for r in attempt_ends_a
            if r.get("verdict") == "PASS" and r.get("phase_index") in (1, 2, 3)
        ]
        assert sorted(int(r["phase_index"]) for r in pass_ends) == [1, 2, 3]
        # each of the three phases opened and closed its own real grade
        assert [
            (r.get("phase_index"), r.get("verdict")) for r in attempt_ends_a[:4]
        ] == [(1, "FAIL"), (1, "PASS"), (2, "PASS"), (3, "PASS")]

        # ── golden bytes arrived ONLY through Hermes's real tools ────────────
        worktree = cell_a / "worktree"
        for rel in (
            "package.json",
            "src/game.ts",
            "src/ai.ts",
            "src/server.ts",
            "public/index.html",
            "public/style.css",
            "public/app.js",
        ):
            assert (worktree / rel).read_bytes() == (GOLDEN / rel).read_bytes(), rel
        assert not (worktree / "src" / "test.ts").exists(), "phase 14 has not run yet"
        writes = _write_paths(script)
        for rel in (
            "package.json",
            "src/game.ts",
            "src/ai.ts",
            "src/server.ts",
            "public/index.html",
            "public/style.css",
            "public/app.js",
        ):
            assert f"/work/{rel}" in writes, (rel, sorted(writes))
        assert _bash_commands(script), "no terminal tool call was scripted"
        assert any(
            "s14-phase-notes.txt" in command for command in _bash_commands(script)
        )
        assert (worktree / "public" / "s14-phase-notes.txt").is_file(), (
            "Hermes's terminal tool never wrote the phase marker into the worktree"
        )

        # ── scenario 4: resume from the check-point and complete ─────────────
        cp_meta = json.loads((cp12 / "cp.json").read_text(encoding="utf-8"))
        assert cp_meta.get("build_phase") == STOP_BUILD_PHASE
        cell_b_path = root / "campaignB" / "variantA" / "cell-0000"
        operator = _PauseOperator(cell_b_path)
        operator.start()
        run_b = _CliRun(
            root,
            "campaignB",
            card=card,
            compact=None,
            pause=True,
            resume_checkpoint=cp12,
            resume_phase=STOP_BUILD_PHASE,
            label="b",
        ).start()
        rc_b = run_b.wait(3600)
        operator.stop()
        assert rc_b == 0, run_b.log_text[-2500:]
        cell_b = run_b.cell_dir
        assert operator.count >= 1, "the resumed cell never paused for the operator"
        assert (cell_b / "resume.json").is_file()
        resume_marker = json.loads((cell_b / "resume.json").read_text(encoding="utf-8"))
        assert resume_marker.get("measurement") is False
        assert resume_marker.get("build_phase") == STOP_BUILD_PHASE
        rows_b = _rows(cell_b)
        ends_b = [r for r in rows_b if r.get("kind") == "cell.end"]
        assert ends_b and ends_b[-1].get("terminal_reason") == "gates_green", ends_b[
            -1:
        ]
        assert ends_b[-1].get("verdict") == "PASS"
        reports_b = [
            json.loads(
                (cell_b / f"attempt-{n}-report.json").read_text(encoding="utf-8")
            )
            for n in (1, 2, 3)
        ]
        assert [r.get("verdict") for r in reports_b] == ["PASS", "PASS", "PASS"]
        assert [r.get("layer") for r in reports_b] == [None, 3, 3]
        starts_b = [r.get("phase") for r in rows_b if r.get("kind") == "phase.start"]
        assert "initial-chunk-13" in starts_b and "initial-chunk-14" in starts_b, (
            starts_b
        )
        # the resumed cell wrote the last golden file itself, via Hermes's write_file
        assert (cell_b / "worktree" / "src" / "test.ts").read_bytes() == (
            GOLDEN / "src" / "test.ts"
        ).read_bytes()
        assert "/work/src/test.ts" in _write_paths(script)
        # ── the bill: stopped run A + resumed run B == the provider, once ────
        # Every call the pretend model answered is billed exactly once across
        # the two cells: B restores A's state.db and bills only its own delta,
        # so the pre-resume calls are neither double-counted nor dropped, every
        # kind matches the provider's own count, and cost is priced at the
        # card's cached / input / output rates.
        provider_all = _provider_usage(model)
        # Run A's phase-13 build request (scripted delay_s=3.0) was answered by
        # the PretendModel ~2 s AFTER the cell and its egress sidecar were torn
        # down, so Hermes never persisted it (no API call #27 in state.db) and
        # the offline bill cannot count it. Legitimate stop edge (NOT the aux
        # summary, which is now billed when a clean-up runs), not a bill bug:
        # compare against the provider's count minus that one unbilled standard
        # call.
        provider = _provider_billable_usage(provider_all, unbilled=1)
        bill_a = _bill_total(cell_a)
        bill_b = _bill_total(cell_b)
        for kind in BILL_KINDS:
            assert bill_a[kind] + bill_b[kind] == provider[kind], (
                kind,
                bill_a[kind],
                bill_b[kind],
                provider[kind],
            )
        assert bill_a["turns"] + bill_b["turns"] == provider["turns"], (
            bill_a["turns"],
            bill_b["turns"],
            provider["turns"],
        )
        assert bill_a["cost_usd"] is not None and bill_b["cost_usd"] is not None, (
            bill_a["cost_usd"],
            bill_b["cost_usd"],
        )
        expected_cost = _expected_cost_usd(card["price"], provider)
        assert bill_a["cost_usd"] + bill_b["cost_usd"] == pytest.approx(
            expected_cost
        ), (
            bill_a["cost_usd"],
            bill_b["cost_usd"],
            expected_cost,
        )
        # cached text is priced at its own rate, not the input rate
        assert provider["cache_read_tokens"] > 0, provider
        assert expected_cost < _expected_cost_usd(
            {**card["price"], "cache_read": card["price"]["in"]}, provider
        )
        # nothing of ours is left running
        assert _remaining_for_token(token) == []
    finally:
        if operator is not None:
            operator.stop()
        for run in (run_a, run_b):
            if run is not None:
                run.stop_and_wait(90)
        model.stop()
        _cleanup_run_artifacts(root, token)


# ── scenario 3: one context clean-up, by OpenDyno, with Hermes's auto-compact off


@pytest.mark.slow
@pytest.mark.serial
@REQUIRES_REAL_HERMES_RUN
@pytest.mark.timeout(1800)
def test_s14_hermes_one_context_cleanup_is_opendynos_compact_not_hermes(
    tmp_path: Path, restore_results_ledger: None
) -> None:
    root = tmp_path.resolve()
    token = f"s14compact{os.getpid()}"
    model = _start_model(token)
    # Hermes's forced ``session.mutate compress`` no-ops on a short session (it
    # needs >7 messages; big text alone does not help), so phase 1 makes 12
    # chained no-op read_file rounds (2 golden writes' 4 tool results + 12 tool
    # call/tool result pairs + ack ≈ 31 messages) before the phase-2 send point.
    script = _HermesScript(extra_reads=12)
    script.install(model)
    card = _model_card(
        model.port,
        token,
        price={"in": 1.0, "out": 1.0, "cache_read": 0.1, "cache_write": 1.0},
    )
    hold_second = threading.Event()
    run: _CliRun | None = None
    operator: _PauseOperator | None = None
    try:
        cell_dir = root / "campaign" / "variantA" / "cell-0000"

        def _on_pause(count: int) -> None:
            assert operator is not None
            if count == 1:
                operator.release.write_text("released by the s14 test operator\n")
            else:
                hold_second.set()

        operator = _PauseOperator(cell_dir, on_pause=_on_pause)
        operator.start()
        run = _CliRun(
            root, "campaign", card=card, compact="70", pause=True, label="compact"
        ).start()
        held = hold_second.wait(timeout=900)
        assert held, "phase 2 PASS pause never fired: " + run.log_text[-2500:]

        # while the cell is still up (held for the operator), read the REAL
        # Hermes config inside the cell container: auto-compression is disabled.
        listing = _docker("ps", "--format", "{{.Names}}")
        cell_names = [
            name.strip()
            for name in (listing.stdout or "").splitlines()
            if name.strip().startswith("bench-cell-") and token in name
        ]
        assert cell_names, f"cell container for {token} not found"
        config_proc = _docker(
            "exec", cell_names[0], "cat", "/home/worker/hermes/config.yaml"
        )
        assert config_proc.returncode == 0, config_proc.stderr
        assert (
            _yaml_section_value(config_proc.stdout, "compression", "enabled") == "false"
        ), config_proc.stdout

        rows = _rows(cell_dir)
        compactions = [r for r in rows if r.get("kind") == "compaction"]
        assert len(compactions) == 1, compactions
        row = compactions[0]
        assert row.get("who") == "opendyno", row
        assert row.get("status") == "done", row
        assert row.get("new_phase") is True, row
        assert row.get("line") == 70, row
        assert isinstance(row.get("size_before"), int) and row["size_before"] > 0, row
        # the context/run continues afterwards: phase 2 starts AFTER the compact,
        # is built by Hermes, and passes its real grade
        idx_compact = rows.index(row)
        idx_phase2 = next(
            i
            for i, r in enumerate(rows)
            if r.get("kind") == "phase.start" and r.get("phase") == "initial-chunk-2"
        )
        assert idx_compact < idx_phase2
        ends = [r for r in rows if r.get("kind") == "attempt.end"]
        assert [(r.get("phase_index"), r.get("verdict")) for r in ends] == [
            (1, "PASS"),
            (2, "PASS"),
        ], ends
        assert _report(cell_dir, 1)["verdict"] == "PASS"
        assert _report(cell_dir, 2)["verdict"] == "PASS"
        # the model was asked for a real Hermes compaction summary, and the
        # harness log records the compact as compacted (not nothing_to_compact)
        summaries = [r for r in script.records if r["kind"] == "summary"]
        assert summaries, "Hermes never asked the model for a compaction summary"
        assert "step=self-compact status=compacted" in run.log_text
        assert not [r for r in compactions if r.get("who") == "harness"]
        # ── the clean-up summary IS a billed provider call ────────────────────
        # Stop the held cell so its cost.json is written, then compare this
        # cell's whole bill with the provider's own count. The manual-compress
        # summary goes through Hermes's no-turn aux path, which fires
        # post_auxiliary_call; the client folds that usage into <=run_dir>/
        # aux-usage.jsonl and cost_from_hermes.py absorbs it (deduped against
        # state.db, which has no compression row), so the bill counts the
        # summary exactly.
        run.stop_and_wait(120)
        provider_all = _provider_usage(model)
        provider = provider_all
        bill = _bill_total(cell_dir)
        answered = [
            e for e in model.chat_requests() if isinstance(e.get("usage"), dict)
        ]
        assert len(answered) == len(model.chat_requests()), (
            "a chat request went unanswered before the bill was read"
        )
        assert len(script.records) == len(answered), (
            len(script.records),
            len(answered),
        )
        for kind in BILL_KINDS:
            assert bill[kind] == provider[kind], (kind, bill[kind], provider[kind])
        assert bill["turns"] == provider["turns"] == len(answered), (
            bill["turns"],
            provider["turns"],
            len(answered),
        )
        # the bill's turns INCLUDE the one summary call (billed via the aux
        # record): script.records -- the answered calls, summary included --
        # number exactly the billed turns
        assert bill["turns"] == len(script.records), (
            bill["turns"],
            len(script.records),
            len(summaries),
        )
    finally:
        if operator is not None:
            operator.stop()
        if run is not None:
            run.stop_and_wait(120)
        model.stop()
        _cleanup_run_artifacts(root, token)


# ── scenario 5: a spend limit ends the run with stop reason spend_limit


@pytest.mark.slow
@pytest.mark.serial
@REQUIRES_REAL_HERMES_RUN
@pytest.mark.timeout(1200)
def test_s14_hermes_spend_limit_ends_the_run(
    tmp_path: Path, restore_results_ledger: None
) -> None:
    root = tmp_path.resolve()
    token = f"s14spend{os.getpid()}"
    model = _start_model(token)
    script = _HermesScript(
        write_nothing=True,
        spend_usage={
            "prompt_tokens": 2000,
            "completion_tokens": 100,
            "prompt_tokens_details": {"cached_tokens": 1900},
            "completion_tokens_details": {"reasoning_tokens": 50},
        },
    )
    script.install(model)
    card = _model_card(
        model.port,
        token,
        price={"in": 1000.0, "out": 1000.0, "cache_read": 100.0, "cache_write": 1000.0},
    )
    run: _CliRun | None = None
    try:
        run = _CliRun(
            root,
            "campaign",
            card=card,
            compact=None,
            spend_limit=0.39,
            label="spend",
        ).start()
        rc = run.wait(600)
        assert rc == 0, run.log_text[-2500:]
        cell_dir = run.cell_dir
        rows = _rows(cell_dir)
        ends = [r for r in rows if r.get("kind") == "cell.end"]
        assert ends, rows
        assert ends[-1].get("terminal_reason") == "spend_limit", ends[-1]
        notices = [
            r
            for r in rows
            if r.get("kind") == "notice" and r.get("event") == "spend_limit"
        ]
        assert notices, rows
        assert "step=spend-limit" in run.log_text
        assert "termination_reason=spend_limit" in run.log_text
        # one model call happened; the limit stopped any further message and no grade ran
        prompt_records = [r for r in script.records if r.get("kind") != "summary"]
        assert len(prompt_records) == 1, prompt_records
        assert prompt_records[0].get("phase") == 1
        assert not list(cell_dir.glob("attempt-*-report.json"))
        cost = json.loads((cell_dir / "cost.json").read_text(encoding="utf-8"))
        assert cost.get("outcome") == "failed"
        # the bill prices the one cached-heavy call at the CARD's own rates:
        # fresh 100 * 1000 + cached 1900 * 100 + (answers 50 + thinking 50) *
        # 1000 = 390,000 / 1e6 = $0.39 (at the input rate it would be $2.10)
        provider = _provider_usage(model)
        total = cost["phases"]["total"]
        for kind in BILL_KINDS:
            assert total[kind] == provider[kind], (kind, total[kind], provider[kind])
        assert total["turns"] == provider["turns"] == 1, (
            total["turns"],
            provider["turns"],
        )
        assert provider["cache_read_tokens"] == 1900, provider
        expected_cost = _expected_cost_usd(card["price"], provider)
        assert expected_cost == pytest.approx(0.39)
        assert cost["cost_usd"] == pytest.approx(expected_cost)
        assert total["cost_usd"] == pytest.approx(expected_cost)
        assert expected_cost < _expected_cost_usd(
            {**card["price"], "cache_read": card["price"]["in"]}, provider
        ), "pricing here must tell the cached rate apart from the input rate"
        assert _remaining_for_token(token) == []
    finally:
        if run is not None:
            run.stop_and_wait(90)
        model.stop()
        _cleanup_run_artifacts(root, token)
