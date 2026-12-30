"""Part-B golden rows: O1 (helper in a phase) and O13 (helpers on the board).

Each row returns
``{"row": "O1"|"O13", "status": "PASS"|"FAIL", "evidence": "..."}`` and is
driven against the real opencode 2.7.0 binary on a throw-away temp root
(own HOME/XDG/port/password); nothing touches the operator's home, the board
server, the control plane or a real model.

* O1 runs the local golden scenario ``part-b-o1-helper-in-phase`` (added to
  ``tests/conformance/golden/scenarios.py``, not part of the reference
  capture): the lead's first turn calls opencode's ``subagent`` tool and the
  helper's own conversation writes ``src/engine.ts`` with the real write tool.
  Every OpenDyno-authored model-facing user message (the build header; no
  feedback/nudge in a clean pass) is extracted from the capture and compared
  byte-for-byte with the existing ``phase-pass-at-once.json`` golden. The only
  new messages are opencode's own subagent result and its synthetic
  ``<background-result kind="subagent">`` user message.
* O13 drives a real serve through a helper turn, then emits the helper record
  with the real ``_emit_helper_records`` / ``_helpers_turn_metrics`` and feeds
  that record plus the lead's own session records through the real board
  reducer (``control/board/sources/timeline.mjs`` ``readCell``). The mirror leg
  is unit level (no board server): ``cellServePassword`` reads the side file
  (never the ``cell.start`` record) and ``TuiMirror`` gives the main AND a
  helper session the same cell password and a throw-away temp home that is
  removed with the capture.

Run with::

    .venv/bin/python tests/conformance/part_b/golden_rows.py
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harness.adapters.challenge.serve import (  # noqa: E402
    _emit_helper_records,
    _helpers_turn_metrics,
)
from harness.adapters.opencode_harness import OpencodeHarness  # noqa: E402
from harness.model_catalog import worker_model_registry  # noqa: E402
from harness.serve_client import ServeClient  # noqa: E402
from tests.conformance.golden import serve  # noqa: E402
from tests.conformance.golden.export import recorded_requests  # noqa: E402
from tests.conformance.golden.rig import run_capture  # noqa: E402
from tests.conformance.opencode_270.driver import OpencodeDriver  # noqa: E402
from tests.conformance.shared.pretend_model import PretendModel  # noqa: E402

GOLDEN_DIR = REPO_ROOT / "tests" / "conformance" / "golden" / "data"
HELPER_KEY_RE = re.compile(r"H\d+")
# opencode's own harness-input user messages (2.7.0 system prompt: "Background
# work is reported as harness input: user-role messages containing
# <background-result> XML"; system updates arrive the same way).
OPENCODE_INPUT_TAGS = ("<background-result", "<system-update")


def _result(row: str, status: str, evidence: str) -> dict[str, Any]:
    return {"row": row, "status": status, "evidence": evidence}


def _rmtree_force(path: Path) -> None:
    if not path.exists():
        return
    for root, _dirs, _files in os.walk(path):
        try:
            os.chmod(root, 0o755)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)


def _message_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts)
    return ""


def _user_texts(request: dict[str, Any]) -> list[str]:
    messages = request.get("messages")
    if not isinstance(messages, list):
        return []
    return [
        text
        for message in messages
        if isinstance(message, dict) and message.get("role") == "user"
        for text in [_message_text(message)]
        if text.strip()
    ]


def _assistant_tool_texts(request: dict[str, Any]) -> list[str]:
    messages = request.get("messages")
    if not isinstance(messages, list):
        return []
    return [
        _message_text(message)
        for message in messages
        if isinstance(message, dict) and message.get("role") == "tool"
    ]


def _authored_user_messages(
    requests: list[dict[str, Any]], key_by_seq: dict[Any, Any]
) -> dict[str, list[str]]:
    """moment -> ordered unique OpenDyno-authored user messages (lead only).

    A helper's own conversation carries opencode's subagent wrapper prompt
    ("You are a subagent spawned by another session. <tool prompt>"), which is
    the scripted tool call, not OpenDyno's text, so helper-conversation
    requests are skipped. On the lead conversation, opencode's synthetic
    harness-input user messages (``<background-result ...>``) are excluded.
    """
    by_moment: dict[str, list[str]] = {}
    for request in requests:
        key = key_by_seq.get(request.get("seq"))
        if isinstance(key, str) and HELPER_KEY_RE.fullmatch(key):
            continue
        moment = str(request.get("moment") or "")
        bucket = by_moment.setdefault(moment, [])
        for text in _user_texts(request):
            if text.strip().startswith(OPENCODE_INPUT_TAGS):
                continue
            if text not in bucket:
                bucket.append(text)
    return by_moment


def _helper_call(description: str, prompt: str) -> dict[str, Any]:
    """The exact ``subagent`` tool call 2.7.0's conformance driver builds.

    ``helper_tool_call`` is a method on ``OpencodeDriver`` that reads only the
    class attribute ``helper_tool_name`` ("subagent"); an instance made without
    ``__init__`` builds the call without starting a serve.
    """
    return OpencodeDriver.__new__(OpencodeDriver).helper_tool_call(description, prompt)


def _wait_until(predicate: Any, *, timeout_s: float, poll_s: float = 0.05) -> Any:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            value = predicate()
        except Exception:  # noqa: BLE001 - a transient serve read is retried
            value = None
        if value:
            return value
        time.sleep(poll_s)
    try:
        return predicate()
    except Exception:  # noqa: BLE001
        return None


# ── O1: a helper works in a phase; OpenDyno's text is unchanged ──────────────


def row_o1_helper() -> dict[str, Any]:
    row = "O1"
    failures: list[str] = []
    facts: dict[str, Any] = {}
    model = None
    try:
        model, timeline, markers, _progress = run_capture("part-b-o1-helper-in-phase")
        requests = recorded_requests(model, prompt_markers=markers)
        key_by_seq = {
            entry.get("seq"): entry.get("key") for entry in model.requests(chat=True)
        }
        golden = json.loads(
            (GOLDEN_DIR / "phase-pass-at-once.json").read_text(encoding="utf-8")
        )
        golden_requests = golden["requests"]

        golden_authored = _authored_user_messages(golden_requests, {})
        helper_authored = _authored_user_messages(requests, key_by_seq)

        golden_moments = sorted(golden_authored)
        helper_moments = sorted(helper_authored)
        if helper_moments != golden_moments:
            failures.append(
                f"moments differ: helper={helper_moments} golden={golden_moments}"
            )
        for moment in golden_moments:
            if moment not in helper_authored:
                continue
            golden_texts = golden_authored[moment]
            helper_texts = helper_authored[moment]
            if helper_texts != golden_texts:
                for i, (want, got) in enumerate(
                    zip(golden_texts, helper_texts, strict=False)
                ):
                    if want != got:
                        failures.append(
                            f"moment {moment!r} text #{i} differs: golden "
                            f"{len(want)}B sha={hashlib.sha256(want.encode()).hexdigest()[:12]} "
                            f"vs helper {len(got)}B "
                            f"sha={hashlib.sha256(got.encode()).hexdigest()[:12]}"
                        )
                if len(golden_texts) != len(helper_texts):
                    failures.append(
                        f"moment {moment!r} has {len(helper_texts)} OpenDyno "
                        f"messages, golden has {len(golden_texts)}"
                    )
        if not any(helper_authored.values()):
            failures.append("no OpenDyno-authored user message captured")

        # The helper really ran and really wrote the engine via the write tool.
        lead_key = next(
            (
                entry.get("key")
                for entry in model.requests(chat=True)
                if not (
                    isinstance(entry.get("key"), str)
                    and HELPER_KEY_RE.fullmatch(entry.get("key") or "")
                )
                and entry.get("key")
            ),
            None,
        )
        lead_requests = [
            r for r in requests if key_by_seq.get(r.get("seq")) == lead_key
        ]
        helper_requests = [
            r
            for r in requests
            if isinstance(key_by_seq.get(r.get("seq")), str)
            and HELPER_KEY_RE.fullmatch(key_by_seq.get(r.get("seq")) or "")
        ]

        # Non-OpenDyno user messages in this capture: ONLY opencode's synthetic
        # <background-result kind="subagent"> on the lead and opencode's
        # subagent wrapper prompt in the helper conversation.
        synthetic_user: list[str] = []
        other_user: list[str] = []
        for request in lead_requests:
            for text in _user_texts(request):
                stripped = text.strip()
                if stripped.startswith("<background-result"):
                    synthetic_user.append(stripped)
                elif stripped.startswith(OPENCODE_INPUT_TAGS):
                    other_user.append(stripped)
        helper_user = [
            text.strip() for request in helper_requests for text in _user_texts(request)
        ]
        background = [t for t in synthetic_user if 'kind="subagent"' in t]
        if len(background) != 1:
            failures.append(
                f'expected exactly one <background-result kind="subagent"> '
                f"on the lead, got {len(background)}"
            )
        elif (
            'state="completed"' not in background[0]
            or 'description="Engine writer"' not in background[0]
        ):
            failures.append(
                f"background-result lacks the helper's completion: {background[0][:160]}"
            )
        if not helper_user or not all(
            t.startswith("You are a subagent spawned by another session.")
            and "[H1] write engine" in t
            for t in helper_user
        ):
            failures.append(
                f"unexpected helper conversation user text: {helper_user!r}"
            )

        lead_tool_texts = [
            text for request in lead_requests for text in _assistant_tool_texts(request)
        ]
        subagent_results = [
            t
            for t in lead_tool_texts
            if "The subagent is working in the background" in t
        ]
        if not subagent_results:
            failures.append("no opencode subagent tool result message on the lead")

        helper_tool_texts = [
            text
            for request in helper_requests
            for text in _assistant_tool_texts(request)
        ]
        wrote_engine = [
            t
            for t in helper_tool_texts
            if "Created file successfully" in t and "src/engine.ts" in t
        ]
        if not wrote_engine:
            failures.append(
                f"the helper never wrote src/engine.ts via the write tool: "
                f"{helper_tool_texts!r}"
            )
        if len(helper_requests) < 2:
            failures.append(
                f"the helper conversation made {len(helper_requests)} request(s), "
                "expected the write turn plus its ok turn"
            )

        golden_digest = {
            moment: [
                {
                    "bytes": len(text),
                    "sha256": hashlib.sha256(text.encode()).hexdigest(),
                }
                for text in texts
            ]
            for moment, texts in golden_authored.items()
        }
        facts = {
            "moments": helper_moments,
            "texts": golden_digest,
            "requests": len(requests),
            "lead_requests": len(lead_requests),
            "helper_requests": len(helper_requests),
            "background_result": background[0][:200] if background else None,
            "subagent_result": subagent_results[0][:120] if subagent_results else None,
            "helper_wrote": wrote_engine[0][:120] if wrote_engine else None,
            "timeline": [e.get("event") for e in timeline],
        }
    except Exception as exc:  # noqa: BLE001 - report as FAIL, never crash
        failures.append(f"{type(exc).__name__}: {exc}")
    finally:
        if model is not None:
            try:
                model.stop()
            except Exception:  # noqa: BLE001
                pass

    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 + real ChallengeRunner via golden run_capture "
        "scenario part-b-o1-helper-in-phase; moments="
        f"{facts['moments']}; every OpenDyno-authored model-facing user message "
        "is byte-identical to phase-pass-at-once.json "
        f"(sha256={facts['texts']}, {facts['requests']} requests: "
        f"{facts['lead_requests']} lead + {facts['helper_requests']} helper "
        f"[H1]); helper ran the real write tool ({facts['helper_wrote']}); "
        f"only opencode's own new messages: {facts['subagent_result']} and "
        f"{facts['background_result']}"
    )
    return _result(row, "PASS", evidence)


# ── O13: board per-helper data + the mirror's serve-password/temp home ───────


_BOARD_PROBE_JS = """\
import { pathToFileURL } from "node:url";
const [modPath, runsRoot, runDir, benchRoot] = process.argv.slice(2);
const { readCell } = await import(pathToFileURL(modPath).href);
const out = await readCell({
  runsRoot,
  benchRoot,
  cell: { run_dir: runDir, sequence_index: 0 },
});
process.stdout.write(JSON.stringify(out));
"""

_MIRROR_PROBE_JS = """\
import assert from "node:assert/strict";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join, sep } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { pathToFileURL } from "node:url";

const [runstatePath, tuiPath, workRoot] = process.argv.slice(2);
const { cellServePassword } = await import(pathToFileURL(runstatePath).href);
const { TuiMirror } = await import(pathToFileURL(tuiPath).href);

const out = {};
// 1. cellServePassword reads the side file, never cell.start's decoy field
//    (same fixture as control/__tests__/runstate.test.mjs).
const runsRoot = join(workRoot, "runs");
const runDir = "run-A";
const dir = join(runsRoot, runDir, "variantA", "cell-0000");
mkdirSync(dir, { recursive: true });
const RECORD = "record-must-never-supply-the-password";
const SIDE = "side-file-password\\n";
writeFileSync(
  join(dir, "live.jsonl"),
  JSON.stringify({
    kind: "cell.start",
    cell_seq: 0,
    session_id: "ses_lead",
    serve_url: "http://127.0.0.1:1",
    serve_password: RECORD,
  }) + "\\n",
);
writeFileSync(join(dir, "serve-password"), SIDE);
const pw = await cellServePassword(runsRoot, runDir, 0);
assert.equal(pw, "side-file-password", "the side file (trimmed) is the only source");
assert.notEqual(pw, RECORD, "the cell.start serve_password field is ignored");
rmSync(join(dir, "serve-password"));
assert.equal(
  await cellServePassword(runsRoot, runDir, 0),
  null,
  "no side file means no password — never a fallback to cell.start",
);
out.password = { side_file: "ok", record_ignored: "ok", absent: "null" };

// 2. The mirror path is helper-agnostic: the main session AND a helper session
//    get the same cell password and a throw-away temp home that is removed.
const m = new TuiMirror({ bin: "/usr/bin/true" });
try {
  const seen = [];
  for (const [role, sessionId] of [["main", "ses_lead"], ["helper", "ses_helper"]]) {
    const res = m.pollFor("run-a", sessionId, "http://127.0.0.1:9123", pw);
    const c = m.captures.get("run-a");
    assert.ok(c, `${role}: no capture`);
    assert.equal(res.session_id, sessionId);
    assert.equal(c.sessionId, sessionId);
    assert.deepEqual(
      [c.env.OPENCODE_PASSWORD, c.env.OPENCODE_SERVER_PASSWORD],
      [pw, pw],
      `${role}: the cell's own password is in the child env only`,
    );
    assert.ok(c.env.HOME.startsWith(join(tmpdir(), "opendyno-mirror-")), c.env.HOME);
    assert.notEqual(c.env.HOME, homedir());
    for (const name of [
      "XDG_CONFIG_HOME",
      "XDG_DATA_HOME",
      "XDG_CACHE_HOME",
      "XDG_STATE_HOME",
      "OPENCODE_CONFIG_DIR",
    ]) {
      assert.ok(c.env[name].startsWith(c.env.HOME + sep), `${name} is under the mirror home`);
    }
    assert.ok(readFileSync(join(c.env.OPENCODE_CONFIG_DIR, "opencode.json"), "utf8").trim());
    assert.ok(!c.command.includes(pw), "the password is not on the command line");
    assert.ok(c.command.includes(`--session '${sessionId}'`), "the mirror attaches the requested session");
    for (let i = 0; i < 100 && !c.exited; i += 1) await sleep(20);
    assert.ok(c.exited, "the harmless stand-in ends at once");
    assert.equal(existsSync(c.env.HOME), false, "the throw-away home goes with the capture");
    seen.push(`${role}=${sessionId}`);
  }
  out.mirror = { sessions: seen, home: "temp opendyno-mirror-* (removed after capture)" };
} finally {
  m.shutdown();
}
process.stdout.write(JSON.stringify(out));
"""


def _node_json(
    script: Path, args: list[str], *, timeout_s: float = 60.0
) -> dict[str, Any]:
    proc = subprocess.run(
        ["node", str(script), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"node {script.name} exited {proc.returncode}: "
            f"{(proc.stderr or proc.stdout).strip()[:800]}"
        )
    return json.loads(proc.stdout)


class _LiveSink:
    """A tiny stand-in for the live stream: collects every emit(kind, **fields)."""

    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def emit(self, kind: str, **fields: Any) -> None:
        self.records.append({"kind": kind, **fields})


def _helper_facts(helper: Any) -> dict[str, Any]:
    return {
        "id": helper.id,
        "round": helper.round,
        "parent": helper.parent,
        "name": helper.name,
        "kind": helper.kind,
        "state": helper.state,
        "started": helper.started,
        "ended": helper.ended,
        "used": helper.used,
        "size": helper.size,
        "error": helper.error,
        "level": helper.level,
        "model": helper.model,
    }


def row_o13_helper() -> dict[str, Any]:
    row = "O13"
    failures: list[str] = []
    facts: dict[str, Any] = {}
    model = PretendModel().start()
    root = Path(tempfile.mkdtemp(prefix="part-b-o13-"))
    srv: serve.OpencodeServeProcess | None = None
    saved_env = {
        name: os.environ.get(name)
        for name in ("BENCH_CONTROL_PROXY_URL", "BENCH_PROXY_PURPOSE")
    }
    try:
        # model_limits() reads the proxy's declared window from the pretend
        # model's GET /models (same as run_capture: context 262144).
        os.environ["BENCH_CONTROL_PROXY_URL"] = model.base_url
        os.environ["BENCH_PROXY_PURPOSE"] = "pretend"
        if hasattr(worker_model_registry, "cache_clear"):
            worker_model_registry.cache_clear()
        srv = serve.OpencodeServeProcess(root, model.base_url)
        serve_url = srv.start()
        client = ServeClient(
            serve_url, timeout=30.0, poll_interval=0.05, password=srv.password
        )
        harness = OpencodeHarness(client, model=serve.MODEL, version="2.7.0")
        sid = client.create_session(title="part-b-o13")
        target = srv.workdir / "helper-wrote.txt"
        helper_steps = [
            {
                "kind": "chat",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_o13_write_1",
                        "name": "write",
                        "arguments": {
                            "path": str(target),
                            "content": "written by the scripted helper\n",
                        },
                    }
                ],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 30},
                "delay_s": 0.3,
            },
            {
                "kind": "chat",
                "repeat": True,
                "content": "ok",
                "usage": {"prompt_tokens": 1000, "completion_tokens": 10},
                "delay_s": 0.3,
            },
        ]
        lead_steps = [
            {
                "kind": "chat",
                "content": "",
                "tool_calls": [_helper_call("Engine writer", "[H1] write engine")],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 20},
                "delay_s": 0.3,
            },
            {
                "kind": "chat",
                "repeat": True,
                "content": "ok",
                "usage": {"prompt_tokens": 1000, "completion_tokens": 10},
                "delay_s": 0.3,
            },
        ]
        model.set_scripts({None: lead_steps, "H1": helper_steps})
        client.send_prompt(sid, "Delegate the phase-1 engine work to a helper.")

        def _family_done() -> Any:
            hreq = [r for r in model.requests(chat=True) if r.get("key") == "H1"]
            lreq = [r for r in model.requests(chat=True) if r.get("key") == sid]
            if len(hreq) < 2 or len(lreq) < 3:
                return None
            helpers = harness.helpers(sid)
            if not helpers or any(h.state != "finished" for h in helpers):
                return None
            if client.session_busy(sid):
                return None
            ids = [h.id for h in helpers]
            if client.family_busy(sid, helper_ids=ids):
                return None
            return helpers

        helpers = _wait_until(_family_done, timeout_s=60.0)
        if not helpers:
            raise AssertionError(
                f"family never settled: state={harness.state(sid)!r} "
                f"helpers={harness.helpers(sid)!r} "
                f"requests={[(r.get('seq'), r.get('key')) for r in model.requests(chat=True)]}"
            )
        # Let the lead's final "ok" answer finish too, then confirm quiet.
        time.sleep(0.3)
        helpers_after = _wait_until(_family_done, timeout_s=10.0)
        if helpers_after:
            helpers = helpers_after
        if len(helpers) != 1:
            failures.append(f"expected one helper, got {len(helpers)}")
        helper = helpers[0]
        helper_ids = [helper.id]
        totals, per_helper = _helpers_turn_metrics(client, helper_ids)
        sink = _LiveSink()
        lead_waiting = _emit_helper_records(
            sink,
            harness,
            sid,
            serve_client=client,
            cell_seq=0,
            tokens_by_helper=per_helper,
        )
        recs = [r for r in sink.records if r.get("kind") == "helper"]
        if len(recs) != 1:
            raise AssertionError(f"expected one emitted helper record, got {len(recs)}")
        rec = recs[0]

        required = (
            "helper_id",
            "session_id",
            "round",
            "parent_id",
            "name",
            "agent",
            "model",
            "level",
            "state",
            "started_at",
            "ended_at",
            "used",
            "size",
            "tokens",
            "error",
            "lead_waiting",
        )
        missing = [name for name in required if name not in rec]
        if missing:
            failures.append(f"helper record missing field(s): {missing}")
        checks = [
            (
                rec.get("session_id") == sid,
                f"helper record session_id={rec.get('session_id')!r} is not the lead",
            ),
            (
                rec.get("helper_id") == helper.id and helper.id != sid,
                f"helper_id={rec.get('helper_id')!r} is not the helper's own id",
            ),
            (rec.get("name") == "Engine writer", f"name={rec.get('name')!r}"),
            (rec.get("agent") == "general", f"agent={rec.get('agent')!r}"),
            (rec.get("model") == serve.MODEL, f"model={rec.get('model')!r}"),
            (rec.get("state") == "finished", f"state={rec.get('state')!r}"),
            (rec.get("level") == 1, f"level={rec.get('level')!r}"),
            (rec.get("round") == 1, f"round={rec.get('round')!r}"),
            (rec.get("parent_id") is None, f"parent_id={rec.get('parent_id')!r}"),
            (rec.get("error") is None, f"error={rec.get('error')!r}"),
            (
                isinstance(rec.get("used"), int) and rec["used"] > 0,
                f"used={rec.get('used')!r}",
            ),
            (rec.get("size") == serve.CONTEXT_WINDOW, f"size={rec.get('size')!r}"),
            (
                rec.get("started_at") is not None and rec.get("ended_at") is not None,
                f"started_at={rec.get('started_at')!r} ended_at={rec.get('ended_at')!r}",
            ),
            (
                rec.get("lead_waiting") is False and lead_waiting is False,
                f"lead_waiting={rec.get('lead_waiting')!r}",
            ),
        ]
        for ok, message in checks:
            if not ok:
                failures.append(message)
        tokens = rec.get("tokens")
        token_keys = (
            "input",
            "output",
            "reasoning",
            "cache_read",
            "cache_write",
            "turns",
        )
        if not isinstance(tokens, dict):
            failures.append(f"tokens={tokens!r} is not a dict")
        else:
            missing_tok = [k for k in token_keys if k not in tokens]
            if missing_tok:
                failures.append(f"tokens missing {missing_tok}: {tokens!r}")
            if not all(isinstance(tokens.get(k), int) for k in token_keys):
                failures.append(f"tokens not all ints: {tokens!r}")
            else:
                five = sum(
                    tokens[k]
                    for k in (
                        "input",
                        "output",
                        "reasoning",
                        "cache_read",
                        "cache_write",
                    )
                )
                if tokens["input"] <= 0 or tokens["output"] <= 0 or tokens["turns"] < 2:
                    failures.append(f"helper tokens look empty: {tokens!r}")
                if per_helper.get(helper.id) != tokens:
                    failures.append(
                        f"per_helper[{helper.id}]={per_helper.get(helper.id)!r} != record tokens"
                    )
                if (
                    totals is None
                    or totals.get("turns") != tokens["turns"]
                    or totals.get("total_tokens") != five
                ):
                    failures.append(
                        f"flat aggregate {totals!r} does not match helper tokens {tokens!r}"
                    )

        # The lead's own record/data is present beside the helper's.
        lead_state = harness.state(sid)
        lead_ctx = harness.context(sid)
        lead_metrics = client.metrics(sid)
        lead_checks = [
            (lead_state == "idle", f"lead state={lead_state!r}"),
            (
                isinstance(lead_ctx.used, int) and lead_ctx.used > 0,
                f"lead used={lead_ctx.used!r}",
            ),
            (lead_ctx.size == serve.CONTEXT_WINDOW, f"lead size={lead_ctx.size!r}"),
            (
                isinstance(lead_metrics.get("turns"), int)
                and lead_metrics["turns"] >= 3,
                f"lead metrics turns={lead_metrics.get('turns')!r}",
            ),
            (
                isinstance(lead_metrics.get("input_tokens"), int)
                and lead_metrics["input_tokens"] > 0,
                f"lead input tokens={lead_metrics.get('input_tokens')!r}",
            ),
            (
                rec.get("session_id") == sid,
                "the lead's session id is on the helper line",
            ),
        ]
        for ok, message in lead_checks:
            if not ok:
                failures.append(message)

        # ── board data path: the real reducer on the real helper record + lead ─
        runs_root = root / "board-runs"
        run_dir = "1700000000/local/model"
        cell = runs_root / run_dir / "variantA" / "cell-0000"
        cell.mkdir(parents=True)
        t0 = int(rec.get("started_at") or int(time.time() * 1000)) - 10_000
        live_rows = [
            {"kind": "run.start", "ts": t0},
            {
                "kind": "cell.start",
                "ts": t0,
                "cell_seq": 0,
                "session_id": sid,
                "serve_url": serve_url,
            },
            {
                "kind": "phase.start",
                "ts": t0 + 1000,
                "cell_seq": 0,
                "session_id": sid,
                "phase_index": 1,
                "phase_name": "Backend 1 — engine",
                "phase_kind": "build",
                "phase_total": 14,
                "context_window": serve.CONTEXT_WINDOW,
            },
            {**rec, "ts": t0 + 2000},
        ]
        (cell / "live.jsonl").write_text(
            "\n".join(json.dumps(r) for r in live_rows) + "\n", encoding="utf-8"
        )
        events_rows = [
            {"type": "session.step.started", "at": t0 + 500, "session_id": sid},
            {
                "type": "session.step.ended",
                "at": t0 + 1500,
                "session_id": sid,
                "context": {"sent": lead_ctx.used, "used": lead_ctx.used},
            },
            # A helper's step is NOT the lead's session; the board keeps it out
            # of run.sessions (strays), so it must not show in main's context.
            {"type": "session.step.started", "at": t0 + 600, "session_id": helper.id},
            {
                "type": "session.step.ended",
                "at": t0 + 1600,
                "session_id": helper.id,
                "context": {"sent": 100, "used": 200},
            },
        ]
        events_path = runs_root / run_dir / "agent-events.jsonl"
        events_path.write_text(
            "\n".join(json.dumps(r) for r in events_rows) + "\n", encoding="utf-8"
        )
        (cell / "fingerprint.json").write_text(
            json.dumps({"values": {"compaction": "70% of 262144"}}) + "\n",
            encoding="utf-8",
        )
        board_probe = root / "board_probe.mjs"
        board_probe.write_text(_BOARD_PROBE_JS, encoding="utf-8")
        board = _node_json(
            board_probe,
            [
                str(REPO_ROOT / "control" / "board" / "sources" / "timeline.mjs"),
                str(runs_root),
                run_dir,
                str(REPO_ROOT),
            ],
        )
        if not board.get("ok"):
            raise AssertionError(f"readCell failed: {board!r}")
        timeline = board["patch"]["timeline"]
        board_helpers = timeline.get("helpers") or []
        if len(board_helpers) != 1:
            failures.append(f"board helpers={len(board_helpers)} expected 1")
        elif isinstance(tokens, dict):
            bh = board_helpers[0]
            expected_pct = round(1000 * rec["used"] / rec["size"]) / 10
            board_checks = [
                (bh.get("id") == helper.id, f"board helper id={bh.get('id')!r}"),
                (bh.get("by") is None, f"board helper by={bh.get('by')!r}"),
                (
                    bh.get("name") == "Engine writer",
                    f"board helper name={bh.get('name')!r}",
                ),
                (bh.get("kind") == "general", f"board helper kind={bh.get('kind')!r}"),
                (
                    bh.get("model") == serve.MODEL,
                    f"board helper model={bh.get('model')!r}",
                ),
                (bh.get("level") == 1, f"board helper level={bh.get('level')!r}"),
                (
                    bh.get("state") == "finished",
                    f"board helper state={bh.get('state')!r}",
                ),
                (
                    bh.get("used") == rec["used"],
                    f"board helper used={bh.get('used')!r}",
                ),
                (
                    bh.get("size") == rec["size"],
                    f"board helper size={bh.get('size')!r}",
                ),
                (
                    bh.get("tokens") == tokens,
                    f"board helper tokens={bh.get('tokens')!r}",
                ),
                (bh.get("why") is None, f"board helper why={bh.get('why')!r}"),
                (
                    bh.get("now") == expected_pct and bh.get("most") == expected_pct,
                    f"board helper now/most={bh.get('now')!r}/{bh.get('most')!r} expected {expected_pct}",
                ),
                (
                    bool(bh.get("spans"))
                    and all(
                        isinstance(s.get("from"), (int, float))
                        and isinstance(s.get("to"), (int, float))
                        for s in bh.get("spans") or []
                    ),
                    f"board helper spans={bh.get('spans')!r}",
                ),
            ]
            for ok, message in board_checks:
                if not ok:
                    failures.append(message)

        expected_pct = round(1000 * lead_ctx.used / serve.CONTEXT_WINDOW) / 10
        ctx_pcts = [
            p[1]
            for p in timeline.get("context") or []
            if isinstance(p, list) and len(p) == 2
        ]
        main_checks = [
            (
                timeline.get("phases") == [{"n": 1, "name": "Backend 1 — engine"}],
                f"board phases={timeline.get('phases')!r}",
            ),
            (
                isinstance(timeline.get("open"), dict)
                and timeline["open"].get("phase") == 1
                and timeline["open"].get("kind") == "build",
                f"board open={timeline.get('open')!r}",
            ),
            (
                timeline.get("window") == serve.CONTEXT_WINDOW,
                f"board window={timeline.get('window')!r}",
            ),
            (
                bool(ctx_pcts) and set(ctx_pcts) == {expected_pct},
                f"board main context pcts={ctx_pcts!r} expected only the lead's {expected_pct}",
            ),
        ]
        for ok, message in main_checks:
            if not ok:
                failures.append(message)

        # ── mirror leg (unit level: no board server, no opencode TUI) ───────
        mirror_root = root / "mirror"
        mirror_root.mkdir(parents=True)
        mirror_probe = root / "mirror_probe.mjs"
        mirror_probe.write_text(_MIRROR_PROBE_JS, encoding="utf-8")
        mirror_out = _node_json(
            mirror_probe,
            [
                str(REPO_ROOT / "control" / "runstate.mjs"),
                str(REPO_ROOT / "control" / "tui.mjs"),
                str(mirror_root),
            ],
        )

        facts = {
            "lead_session": sid,
            "helper": _helper_facts(helper),
            "helper_record": rec,
            "totals": totals,
            "lead": {
                "state": lead_state,
                "used": lead_ctx.used,
                "size": lead_ctx.size,
                "metrics": {
                    k: lead_metrics.get(k)
                    for k in (
                        "turns",
                        "input_tokens",
                        "output_tokens",
                        "reasoning_tokens",
                        "cache_read_tokens",
                        "cache_write_tokens",
                        "cost_usd",
                    )
                },
            },
            "board_helper": board_helpers[0] if board_helpers else None,
            "board_main": {
                "phases": timeline.get("phases"),
                "open": timeline.get("open"),
                "window": timeline.get("window"),
                "context": timeline.get("context"),
                "lead_waiting": timeline.get("lead_waiting"),
            },
            "mirror": mirror_out,
        }
    except Exception as exc:  # noqa: BLE001 - report as FAIL, never crash
        failures.append(f"{type(exc).__name__}: {exc}")
    finally:
        if srv is not None:
            try:
                srv.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            model.stop()
        except Exception:  # noqa: BLE001
            pass
        for name, old in saved_env.items():
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old
        if hasattr(worker_model_registry, "cache_clear"):
            worker_model_registry.cache_clear()
        _rmtree_force(root)

    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")

    rec = facts["helper_record"]
    bh = facts["board_helper"]
    board_main = facts["board_main"]
    evidence = (
        "real 2.7.0 serve + real OpencodeHarness/ServeClient + real "
        "_helpers_turn_metrics/_emit_helper_records + real board reducer "
        "(readCell). Helper record: "
        f"kind=helper session_id={rec['session_id']} (lead) helper_id={rec['helper_id']} "
        f"round={rec['round']} parent_id={rec['parent_id']} name={rec['name']!r} "
        f"agent={rec['agent']!r} model={rec['model']!r} level={rec['level']} "
        f"state={rec['state']!r} used={rec['used']} size={rec['size']} "
        f"tokens={json.dumps(rec['tokens'], sort_keys=True)} error={rec['error']!r} "
        f"lead_waiting={rec['lead_waiting']}; flat helper aggregate turns="
        f"{facts['totals']['turns']} total_tokens={facts['totals']['total_tokens']}; "
        f"lead record/data present: session_id={facts['lead_session']} state="
        f"{facts['lead']['state']!r} used={facts['lead']['used']} size="
        f"{facts['lead']['size']} metrics={json.dumps(facts['lead']['metrics'], sort_keys=True)}. "
        "Board reducer on the real helper record: helper="
        f"{json.dumps({k: bh[k] for k in ('id', 'by', 'name', 'kind', 'model', 'level', 'state', 'now', 'most', 'why', 'used', 'size', 'tokens')}, sort_keys=True)}; "
        f"main phases={json.dumps(board_main['phases'])} open phase="
        f"{(board_main['open'] or {}).get('phase')} kind={(board_main['open'] or {}).get('kind')} "
        f"window={board_main['window']} context={json.dumps(board_main['context'])} "
        f"lead_waiting={board_main['lead_waiting']}. Mirror (unit level, no "
        f"board server; path is helper-agnostic): cellServePassword "
        f"side-file/record-ignored/absent={facts['mirror']['password']}; "
        f"TuiMirror captures={facts['mirror']['mirror']['sessions']} each with "
        f"{facts['mirror']['mirror']['home']} and the cell's side-file password, "
        "nothing left in the person's home. Existing coverage: "
        "control/__tests__/runstate.test.mjs (cellServePassword), "
        "control/tui.test.mjs (mirror password + throw-away home)."
    )
    return _result(row, "PASS", evidence)


# ── entry point ──────────────────────────────────────────────────────────────


def main() -> int:
    results = [row_o1_helper(), row_o13_helper()]
    failed = 0
    for result in results:
        line = f"{result['row']} {result['status']}: {result['evidence']}"
        print(line, flush=True)
        if result["status"] != "PASS":
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
