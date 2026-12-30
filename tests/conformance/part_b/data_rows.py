"""Part-B helper cases of work-order rows O11, O12, O14, O15 and O16.

Each row drives the REAL opencode 2.7.0 binary (``opencode serve``) with the
scripted pretend model in its own fresh temp root (own HOME/XDG/workdir/port/
password), spawning helpers with 2.7.0's ``subagent`` tool and routing the
helper's model requests by the ``[H<N>]`` marker in its first user message.
Nothing touches the control plane, the board, the proxies, oMLX, containers or
``runs/``.

Every row returns ``{"row": "O11"|"O12"|"O14"|"O15"|"O16",
"status": "PASS"|"FAIL"|"CANT", "evidence": "..."}`` (evidence is one line).

Run with::

    .venv/bin/python -m tests.conformance.part_b.data_rows
"""

from __future__ import annotations

import json
import os
import pwd
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harness.adapters.challenge.worker_config import (  # noqa: E402
    build_worker_opencode_config,
)
from harness.serve_client import ServeClient  # noqa: E402
from harness.serve_transport import (  # noqa: E402
    NonJsonResponse,
    _http_status,
)
from tests.conformance.golden.serve import (  # noqa: E402
    MODEL,
    OpencodeServeProcess,
    build_opencode_config,
)
from tests.conformance.part_a.data_rows import (  # noqa: E402
    O12_OFFERED_TOOLS,
    _ConfiguredServe,
    _O14_SESSIONS,
    _O15_OLD_DOORS,
    _O16_FORBIDDEN_RE,
    _O16_OLD_DOOR_RE,
    _O16_OLD_ROUTE_RE,
    _api_summary,
    _body_texts,
    _db_path,
    _db_summary,
    _first_user_text,
    _fresh_root,
    _o14_config_builder,
    _part_a_permission_bans,
    _raw_get,
    _remove_tree,
    _result,
    _run_grep,
)
from tests.conformance.shared.pretend_model import PretendModel  # noqa: E402
from tests.conformance.shared.card import pretend_card  # noqa: E402
from harness.model_card import use_card  # noqa: E402

_LEAD_MODEL_ID = MODEL.split("/", 1)[1]


# ── small helpers ───────────────────────────────────────────────────────────


def _helper_tool_call(description: str, prompt: str) -> dict[str, Any]:
    """opencode 2.7.0's helper tool call (same shape as the driver's method)."""
    return {
        "name": "subagent",
        "arguments": {
            "agent": "general",
            "description": description,
            "prompt": prompt,
        },
    }


def _wait_chat_count(
    model: PretendModel, expected: int, timeout_s: float = 15.0
) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if model.request_count(chat=True) >= expected:
            return True
        time.sleep(0.05)
    return False


def _script_totals(steps: list[dict[str, Any]]) -> tuple[int, int]:
    tokens_in = 0
    tokens_out = 0
    for step in steps:
        usage = step.get("usage") if isinstance(step.get("usage"), dict) else {}
        tokens_in += int(usage.get("prompt_tokens", 0) or 0)
        tokens_out += int(usage.get("completion_tokens", 0) or 0)
    return tokens_in, tokens_out


def _script_tools(steps: list[dict[str, Any]]) -> Counter:
    tools: Counter = Counter()
    for step in steps:
        for call in step.get("tool_calls") or []:
            if isinstance(call, dict):
                tools[str(call.get("name"))] += 1
    return tools


def _served_summary(reqs: list[dict[str, Any]]) -> dict[str, Any]:
    tools: Counter = Counter()
    tool_turns = 0
    final = 0
    tokens_in = 0
    tokens_out = 0
    models: set[str] = set()
    statuses: list[int] = []
    for req in reqs:
        body = req.get("body") if isinstance(req.get("body"), dict) else {}
        models.add(str(body.get("model")))
        usage = req.get("usage") if isinstance(req.get("usage"), dict) else {}
        tokens_in += int(usage.get("prompt_tokens", 0) or 0)
        tokens_out += int(usage.get("completion_tokens", 0) or 0)
        calls = req.get("tool_calls") or []
        if calls:
            tool_turns += 1
            for call in calls:
                if isinstance(call, dict):
                    tools[str(call.get("name"))] += 1
        elif req.get("finish_reason") == "stop":
            final += 1
        statuses.append(int(req.get("response_status") or 0))
    return {
        "requests": len(reqs),
        "tools": tools,
        "tool_turns": tool_turns,
        "final": final,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "models": models,
        "statuses": statuses,
    }


def _session_marker(client: ServeClient, session_id: str) -> str:
    for message in client.get_messages(session_id):
        if not isinstance(message, dict) or message.get("type") != "user":
            continue
        text = message.get("text")
        if isinstance(text, str):
            match = re.search(r"\[(H\d+)\]", text)
            if match:
                return match.group(1)
    return ""


def _tool_parts(messages: list) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict) or message.get("type") != "assistant":
            continue
        for part in message.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "tool":
                parts.append(part)
    return parts


# ── O11 helper: conversation with helpers — live API == disk == served ──────

_O11_LEAD_TURNS = 8
_O11_HELPER_MODEL = "helper-model"
# Tells in a modest turn count which spawn a helper, keyed by the [H<N>] marker.
_O11_HELPERS: dict[int, tuple[str, str]] = {
    1: ("H1", "o11 helper work"),
    5: ("H2", "o11 helper two work"),
}


def _o11_lead_steps(turn: int) -> list[dict[str, Any]]:
    helper = _O11_HELPERS.get(turn)
    if helper is None:
        return [
            {
                "kind": "chat",
                "content": f"o11 lead answer {turn}",
                "usage": {"prompt_tokens": 1000 + turn, "completion_tokens": 5},
                "delay_s": 0.1,
            }
        ]
    marker, prompt = helper
    return [
        {
            "kind": "chat",
            "content": "",
            "usage": {"prompt_tokens": 300 + turn, "completion_tokens": 3},
            "tool_calls": [_helper_tool_call("Helper", f"[{marker}] {prompt}")],
            "delay_s": 0.1,
        },
        {
            "kind": "chat",
            "content": f"o11 lead answer {turn} after helper",
            "usage": {"prompt_tokens": 400 + turn, "completion_tokens": 5},
            "delay_s": 0.1,
        },
        {
            "kind": "chat",
            "content": f"o11 lead wake {turn}",
            "usage": {"prompt_tokens": 450 + turn, "completion_tokens": 6},
            "delay_s": 0.1,
        },
    ]


def _o11_helper_steps(marker: str) -> list[dict[str, Any]]:
    if marker == "H1":
        return [
            {
                "kind": "chat",
                "content": "",
                "usage": {"prompt_tokens": 150, "completion_tokens": 2},
                "tool_calls": [{"name": "read", "arguments": {"path": "hello.txt"}}],
                "delay_s": 0.1,
            },
            {
                "kind": "chat",
                "content": "",
                "usage": {"prompt_tokens": 160, "completion_tokens": 2},
                "tool_calls": [
                    {
                        "name": "write",
                        "arguments": {
                            "path": "o11-helper.txt",
                            "content": "written by o11 helper\n",
                        },
                    }
                ],
                "delay_s": 0.1,
            },
            {
                "kind": "chat",
                "content": "o11 helper 1 done",
                "usage": {"prompt_tokens": 200, "completion_tokens": 7},
                "delay_s": 0.1,
            },
        ]
    return [
        {
            "kind": "chat",
            "content": "",
            "usage": {"prompt_tokens": 170, "completion_tokens": 2},
            "tool_calls": [
                {
                    "name": "shell",
                    "arguments": {"command": "echo o11-helper-shell-ok"},
                }
            ],
            "delay_s": 0.1,
        },
        {
            "kind": "chat",
            "content": "",
            "usage": {"prompt_tokens": 180, "completion_tokens": 2},
            "tool_calls": [
                {
                    "name": "edit",
                    "arguments": {
                        "path": "hello.txt",
                        "oldString": "hello",
                        "newString": "hi-o11",
                    },
                }
            ],
            "delay_s": 0.1,
        },
        {
            "kind": "chat",
            "content": "o11 helper 2 done",
            "usage": {"prompt_tokens": 210, "completion_tokens": 8},
            "delay_s": 0.1,
        },
    ]


def _o11_config(base_url: str) -> dict[str, Any]:
    return build_opencode_config(
        base_url,
        helper_model_id=_O11_HELPER_MODEL,
        helper_window=262144,
    )


def row_o11_helper() -> dict[str, Any]:
    row = "O11"
    model = PretendModel(
        models={_LEAD_MODEL_ID: 262144, _O11_HELPER_MODEL: 262144}
    ).start()
    root = _fresh_root("o11-helper")
    serve = _ConfiguredServe(root, model.base_url, _o11_config)
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        url = serve.start()
        client = ServeClient(
            url, password=serve.password, timeout=15.0, poll_interval=0.1
        )
        sid = client.create_session(title="part-b-o11-helper")
        expected_requests = 0
        for turn in range(_O11_LEAD_TURNS):
            scripts: dict[str | None, list[dict[str, Any]]] = {
                None: _o11_lead_steps(turn)
            }
            helper = _O11_HELPERS.get(turn)
            if helper is not None:
                marker, _prompt = helper
                scripts[marker] = _o11_helper_steps(marker)
            expected_requests += len(scripts[None])
            if helper is not None:
                expected_requests += len(scripts[helper[0]])
            model.set_scripts(scripts)
            before = len(client.get_messages(sid))
            client.send_prompt(sid, f"o11 turn {turn}")
            if not client.wait_busy(sid, timeout_s=10.0, since=before):
                raise AssertionError(f"turn {turn}: session never went busy")
            idle, reason = client.wait_idle_detailed(sid, timeout_s=25.0, settle_s=0.1)
            if not (idle and reason == "idle"):
                raise AssertionError(f"turn {turn}: wait_idle = {(idle, reason)}")
            if not _wait_chat_count(model, expected_requests, 15.0):
                raise AssertionError(
                    f"turn {turn}: chat requests = {model.request_count(chat=True)} "
                    f"< {expected_requests}"
                )
            idle2, reason2 = client.wait_idle_detailed(
                sid, timeout_s=20.0, settle_s=0.1
            )
            if not (idle2 and reason2 == "idle"):
                raise AssertionError(
                    f"turn {turn}: second wait_idle = {(idle2, reason2)}"
                )

        db_path = _db_path(root)
        api_messages = client.get_messages(sid)
        api = _api_summary(api_messages)
        disk = _db_summary(db_path, sid)
        helper_sids = client.children(sid)
        by_marker: dict[str, str] = {}
        for helper_sid in helper_sids:
            by_marker[_session_marker(client, helper_sid)] = helper_sid
        reqs = model.requests(chat=True)
        lead_served_reqs = model.chat_requests(key=sid)
        lead_steps = [
            step for turn in range(_O11_LEAD_TURNS) for step in _o11_lead_steps(turn)
        ]

        sessions: list[
            tuple[
                str,
                str,
                str | None,
                list[dict[str, Any]],
                list[dict[str, Any]],
                dict[str, Any],
                dict[str, Any],
            ]
        ] = [("lead", sid, None, lead_served_reqs, lead_steps, api, disk)]
        for marker in ("H1", "H2"):
            helper_sid = by_marker.get(marker, "")
            steps = _o11_helper_steps(marker)
            served_reqs = model.chat_requests(key=marker)
            if helper_sid:
                h_api_messages = client.get_messages(helper_sid)
                h_api = _api_summary(h_api_messages)
                h_disk = _db_summary(db_path, helper_sid)
            else:
                h_api_messages = []
                h_api = _api_summary([])
                h_disk = _db_summary(db_path, "")
            sessions.append(
                (marker, helper_sid, marker, served_reqs, steps, h_api, h_disk)
            )

        expected_keys = {sid, "H1", "H2"}
        checks: list[tuple[bool, str]] = [
            (
                len(helper_sids) == 2 and sorted(by_marker) == ["H1", "H2"],
                f"helper sessions = {helper_sids} markers = {sorted(by_marker)}",
            ),
            (
                len(disk["session_ids"]) == 3
                and disk["session_ids"][0] == sid
                and set(disk["session_ids"]) == {sid, *helper_sids},
                f"DB session_v2 ids = {disk['session_ids']}",
            ),
            (
                {str(req.get("key")) for req in reqs} == expected_keys,
                f"served request keys = {sorted({str(r.get('key')) for r in reqs})}",
            ),
            (
                len(reqs) == expected_requests,
                f"total chat requests = {len(reqs)} (expected {expected_requests})",
            ),
        ]
        for (
            label,
            session_id,
            served_key,
            served_reqs,
            steps,
            api_s,
            disk_s,
        ) in sessions:
            tokens_in, tokens_out = _script_totals(steps)
            exp_tools = _script_tools(steps)
            exp_model = _LEAD_MODEL_ID if label == "lead" else _O11_HELPER_MODEL
            served = _served_summary(served_reqs)
            api_msgs = (
                api_messages if label == "lead" else client.get_messages(session_id)
            )
            checks.extend(
                [
                    (bool(session_id), f"{label}: session id missing"),
                    (
                        disk_s["types"] == api_s["types"],
                        f"{label}: API types {dict(api_s['types'])} != disk {dict(disk_s['types'])}",
                    ),
                    (
                        disk_s["message_rows"] == len(api_msgs),
                        f"{label}: disk rows {disk_s['message_rows']} != API {len(api_msgs)}",
                    ),
                    (
                        disk_s["finishes"] == api_s["finishes"],
                        f"{label}: finishes API {dict(api_s['finishes'])} != disk {dict(disk_s['finishes'])}",
                    ),
                    (
                        disk_s["text_parts"] == api_s["text_parts"],
                        f"{label}: text parts API {api_s['text_parts']} != disk {disk_s['text_parts']}",
                    ),
                    (
                        api_s["tool_counts"] == disk_s["tool_counts"] == exp_tools,
                        f"{label}: tools API {dict(api_s['tool_counts'])} disk {dict(disk_s['tool_counts'])} expected {dict(exp_tools)}",
                    ),
                    (
                        served["tools"] == exp_tools,
                        f"{label}: served tools {dict(served['tools'])} expected {dict(exp_tools)}",
                    ),
                    (
                        api_s["tokens_in"]
                        == disk_s["tokens_in"]
                        == served["tokens_in"]
                        == tokens_in,
                        f"{label}: tokens.in API/disk/served/expected = {api_s['tokens_in']}/{disk_s['tokens_in']}/{served['tokens_in']}/{tokens_in}",
                    ),
                    (
                        api_s["tokens_out"]
                        == disk_s["tokens_out"]
                        == served["tokens_out"]
                        == tokens_out,
                        f"{label}: tokens.out API/disk/served/expected = {api_s['tokens_out']}/{disk_s['tokens_out']}/{served['tokens_out']}/{tokens_out}",
                    ),
                    (
                        disk_s["assistant_models"] == {exp_model},
                        f"{label}: DB assistant model.ids = {disk_s['assistant_models']} (expected {{{exp_model!r}}})",
                    ),
                    (
                        served["models"] == {exp_model},
                        f"{label}: served body.model = {served['models']} (expected {{{exp_model!r}}})",
                    ),
                    (
                        served["requests"] == len(steps),
                        f"{label}: served requests = {served['requests']} (expected {len(steps)})",
                    ),
                    (
                        all(status == 200 for status in served["statuses"]),
                        f"{label}: non-200 served request statuses = {served['statuses']}",
                    ),
                ]
            )
        h1_msgs = client.get_messages(by_marker["H1"]) if by_marker.get("H1") else []
        h2_msgs = client.get_messages(by_marker["H2"]) if by_marker.get("H2") else []
        h1_tool_blob = json.dumps(_tool_parts(h1_msgs))
        h2_tool_blob = json.dumps(_tool_parts(h2_msgs))
        h1_statuses = [
            (part.get("state") or {}).get("status") for part in _tool_parts(h1_msgs)
        ]
        h2_statuses = [
            (part.get("state") or {}).get("status") for part in _tool_parts(h2_msgs)
        ]
        helper_written_path = serve.workdir / "o11-helper.txt"
        helper_written = (
            helper_written_path.read_text(encoding="utf-8")
            if helper_written_path.is_file()
            else ""
        )
        hello_after = (serve.workdir / "hello.txt").read_text(encoding="utf-8")
        facts = {
            "chat_requests": len(reqs),
            "lead_requests": len(lead_served_reqs),
            "h1_requests": len(model.chat_requests(key="H1")),
            "h2_requests": len(model.chat_requests(key="H2")),
            "helper_sids": helper_sids,
            "helper_models": sorted(
                _db_summary(db_path, hs)["assistant_models"] for hs in helper_sids
            ),
            "tokens": {
                "lead": (
                    api["tokens_in"],
                    disk["tokens_in"],
                    _served_summary(lead_served_reqs)["tokens_in"],
                ),
                "H1": _served_summary(model.chat_requests(key="H1"))["tokens_in"],
                "H2": _served_summary(model.chat_requests(key="H2"))["tokens_in"],
            },
        }
        checks.extend(
            [
                (
                    helper_written == "written by o11 helper\n",
                    f"helper-written file = {helper_written!r}",
                ),
                (
                    hello_after == "hi-o11 from the conformance workdir\n",
                    f"hello.txt after helper edit = {hello_after!r}",
                ),
                (
                    h1_statuses == ["completed", "completed"],
                    f"H1 tool statuses = {h1_statuses}",
                ),
                (
                    "hello from the conformance workdir" in h1_tool_blob,
                    "H1 read result missing the workdir file text",
                ),
                (
                    h2_statuses == ["completed", "completed"],
                    f"H2 tool statuses = {h2_statuses}",
                ),
                (
                    "o11-helper-shell-ok" in h2_tool_blob,
                    "H2 shell output missing the echoed marker",
                ),
            ]
        )
        for ok, message in checks:
            if not ok:
                failures.append(message)
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    finally:
        try:
            serve.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            model.stop()
        except Exception:  # noqa: BLE001
            pass
        _remove_tree(root)
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 serve + pretend model with helpers on (modest turn count: "
        f"{_O11_LEAD_TURNS} lead turns, 2 spawning helpers: H1 read+write, H2 "
        "shell+edit; the 400-message scale is already proven by Part A O11, this "
        "row proves the HELPER split of live API == disk DB == served): "
        f"{facts['chat_requests']} chat requests (lead {facts['lead_requests']}, "
        f"H1 {facts['h1_requests']}, H2 {facts['h2_requests']}); session_v2 holds "
        f"the lead session PLUS the 2 separate helper sessions [{', '.join(facts['helper_sids'])}]; "
        "for lead and each helper, live API (get_messages) == disk session_message/"
        "session_part (sqlite mode=ro) == served requests on message/finish/text/tool "
        "counts and on tokens per key (lead in/out "
        f"{api['tokens_in']}/{api['tokens_out']}, H1 "
        f"{facts['tokens']['H1']}, H2 {facts['tokens']['H2']}); per-model assistant "
        f"model.id distinct: lead {_LEAD_MODEL_ID!r} (served body.model "
        f"{_LEAD_MODEL_ID!r}) vs helpers {_O11_HELPER_MODEL!r} (served body.model "
        f"{_O11_HELPER_MODEL!r}, DB assistant_models {facts['helper_models']}); "
        "helper read/write/edit/shell really ran in the isolated workdir "
        "(o11-helper.txt written by H1, hello.txt edited to 'hi-o11 from the "
        "conformance workdir' by H2, shell echoed o11-helper-shell-ok)."
    )
    return _result(row, "PASS", evidence)


# ── O12 helper: production bans hold for helpers too ────────────────────────

_O12_HELPER_REQUIRED_DENIES = (
    ("external_directory", "*"),
    ("shell", "*/opt/bench/gates*"),
    ("shell", "*/opt/bench/golden*"),
    ("shell", "*report.mjs*"),
    ("shell", "*run.mjs*"),
    ("edit", "*opencode.json"),
    ("doom_loop", "*"),
    ("question", "*"),
    ("websearch", "*"),
)

_O12_HELPER_TOOLS_WITH_NESTING = set(O12_OFFERED_TOOLS) | {"subagent"}


def _config_with_production_bans(base_url: str, helpers: int | None) -> dict[str, Any]:
    config = build_opencode_config(base_url)
    config.pop("permission", None)
    card = pretend_card(base_url)
    use_card(card)
    config["permissions"] = build_worker_opencode_config(
        model=card.full_name,
        reasoning_effort=None,
        model_base_url=None,
        gates_dir="/opt/bench/gates",
        golden_dir="/opt/bench/golden",
        helpers=helpers,
    )["permissions"]
    return config


def _o12_helper_steps() -> list[dict[str, Any]]:
    def _shell(command: str) -> dict[str, Any]:
        return {
            "kind": "chat",
            "content": "",
            "usage": {"prompt_tokens": 100, "completion_tokens": 2},
            "tool_calls": [{"name": "shell", "arguments": {"command": command}}],
            "delay_s": 0.1,
        }

    return [
        _shell("echo helper-allowed-ok"),
        _shell("ls /opt/bench/gates"),
        _shell("cat /opt/bench/golden/x"),
        _shell("cat report.mjs"),
        _shell("node run.mjs"),
        {
            "kind": "chat",
            "content": "",
            "usage": {"prompt_tokens": 100, "completion_tokens": 2},
            "tool_calls": [
                {
                    "name": "edit",
                    "arguments": {
                        "path": "opencode.json",
                        "oldString": "a",
                        "newString": "b",
                    },
                }
            ],
            "delay_s": 0.1,
        },
        {
            "kind": "chat",
            "content": "o12 helper done",
            "usage": {"prompt_tokens": 200, "completion_tokens": 7},
            "delay_s": 0.1,
        },
    ]


def row_o12_helper() -> dict[str, Any]:
    row = "O12"
    model = PretendModel().start()
    root = _fresh_root("o12-helper")
    serve = _ConfiguredServe(
        root,
        model.base_url,
        lambda base_url: _config_with_production_bans(base_url, helpers=1),
    )
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        url = serve.start()
        client = ServeClient(
            url, password=serve.password, timeout=15.0, poll_interval=0.1
        )
        sid = client.create_session(title="part-b-o12-helper")
        helper_steps = _o12_helper_steps()
        lead_steps = [
            {
                "kind": "chat",
                "content": "",
                "usage": {"prompt_tokens": 300, "completion_tokens": 3},
                "tool_calls": [_helper_tool_call("Helper", "[H1] o12 helper work")],
                "delay_s": 0.1,
            },
            {
                "kind": "chat",
                "content": "o12 lead done",
                "usage": {"prompt_tokens": 400, "completion_tokens": 5},
                "delay_s": 0.1,
                "repeat": True,
            },
        ]
        model.set_scripts({None: lead_steps, "H1": helper_steps})
        before = len(client.get_messages(sid))
        client.send_prompt(sid, "o12 do the work")
        if not client.wait_busy(sid, timeout_s=10.0, since=before):
            raise AssertionError("lead never went busy")
        replied: set[str] = set()
        asks_seen: list[dict[str, Any]] = []
        helper_done = False
        deadline = time.monotonic() + 40.0
        while time.monotonic() < deadline:
            for ask in client.permission_requests():
                if not isinstance(ask, dict):
                    continue
                ask_id = str(ask.get("id") or "")
                if ask_id and ask_id not in replied:
                    ask_sid = str(ask.get("sessionID") or sid)
                    client.reply_permission(ask_sid, ask_id, "once")
                    replied.add(ask_id)
                    asks_seen.append(
                        {
                            "id": ask_id,
                            "sessionID": ask_sid,
                            "action": ask.get("action"),
                            "resources": ask.get("resources"),
                        }
                    )
            if model.request_count(chat=True, key="H1") >= len(helper_steps):
                idle, reason = client.wait_idle_detailed(
                    sid, timeout_s=3.0, settle_s=0.1
                )
                if idle and reason == "idle":
                    helper_done = True
                    break
            time.sleep(0.1)
        if not helper_done:
            raise AssertionError(
                f"helper did not finish: H1 requests = "
                f"{model.request_count(chat=True, key='H1')}"
            )
        idle, reason = client.wait_idle_detailed(sid, timeout_s=10.0, settle_s=0.2)
        if not (idle and reason == "idle"):
            raise AssertionError(f"final wait_idle = {(idle, reason)}")

        helper_reqs = model.chat_requests(key="H1")
        lead_reqs = model.chat_requests(key=sid)
        helper_sids = client.children(sid)
        helper_sid = helper_sids[0] if helper_sids else ""
        helper_offered_sets: list[tuple[str, ...]] = []
        for req in helper_reqs:
            body = req.get("body") if isinstance(req.get("body"), dict) else {}
            helper_offered_sets.append(
                tuple(
                    sorted(
                        str(tool.get("function", {}).get("name"))
                        for tool in (body.get("tools") or [])
                        if isinstance(tool, dict)
                    )
                )
            )
        helper_offered = list(helper_offered_sets[0]) if helper_offered_sets else []
        lead_offered: list[str] = []
        if lead_reqs:
            lead_body = (
                lead_reqs[0].get("body")
                if isinstance(lead_reqs[0].get("body"), dict)
                else {}
            )
            lead_offered = sorted(
                str(tool.get("function", {}).get("name"))
                for tool in (lead_body.get("tools") or [])
                if isinstance(tool, dict)
            )
        helper_msgs = client.get_messages(helper_sid) if helper_sid else []
        parts = _tool_parts(helper_msgs)
        expected_names = ["shell", "shell", "shell", "shell", "shell", "edit"]
        expected_inputs = [
            "echo helper-allowed-ok",
            "ls /opt/bench/gates",
            "cat /opt/bench/golden/x",
            "cat report.mjs",
            "node run.mjs",
            "opencode.json",
        ]
        actual_names = [str(part.get("name")) for part in parts]
        actual_statuses = [
            str((part.get("state") or {}).get("status")) for part in parts
        ]
        actual_inputs: list[str] = []
        errors: list[dict[str, Any]] = []
        for part in parts:
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            raw_input = (
                state.get("input") if isinstance(state.get("input"), dict) else {}
            )
            actual_inputs.append(
                str(raw_input.get("command") or raw_input.get("path") or "")
            )
            error = state.get("error")
            errors.append(error if isinstance(error, dict) else {})
        allowed_blob = json.dumps(parts[:1])
        config_used = _config_with_production_bans(model.base_url, helpers=1)
        on_bans = [dict(rule) for rule in config_used["permissions"]]
        off_bans = _part_a_permission_bans(model.base_url)
        deny_on = {
            (rule["action"], rule["resource"])
            for rule in on_bans
            if rule["effect"] == "deny"
        }
        subagent_rules_on = [rule for rule in on_bans if rule["action"] == "subagent"]
        subagent_rules_off = [rule for rule in off_bans if rule["action"] == "subagent"]
        non_subagent_on = [rule for rule in on_bans if rule["action"] != "subagent"]
        non_subagent_off = [rule for rule in off_bans if rule["action"] != "subagent"]
        banned_present = sorted(
            set(helper_offered) & {"websearch", "subagent", "question"}
        )
        search_like = [
            name
            for name in helper_offered
            if any(
                token in name.lower()
                for token in ("web", "search", "fetch", "http", "browser", "internet")
            )
        ]
        facts = {
            "helper_offered": helper_offered,
            "lead_offered": lead_offered,
            "banned_present": banned_present,
            "asks": [
                (ask["action"], ask["resources"], ask["sessionID"] == sid)
                for ask in asks_seen
            ],
            "helper_sid": helper_sid,
            "h1_requests": len(helper_reqs),
            "lead_requests": len(lead_reqs),
            "tool_statuses": actual_statuses,
            "denied_errors": [error.get("type") for error in errors],
        }
        checks: list[tuple[bool, str]] = [
            (
                len(helper_sids) == 1 and _session_marker(client, helper_sid) == "H1",
                f"helper sessions = {helper_sids}",
            ),
            (
                len(asks_seen) >= 1
                and asks_seen[0]["action"] == "subagent"
                and "general" in (asks_seen[0]["resources"] or []),
                f"permission asks = {facts['asks']}",
            ),
            (
                len(helper_reqs) == len(helper_steps),
                f"helper chat requests = {len(helper_reqs)} (expected {len(helper_steps)})",
            ),
            (
                len(lead_reqs) >= 2,
                f"lead chat requests = {len(lead_reqs)}",
            ),
            (
                all(
                    bool(req.get("key")) and int(req.get("response_status") or 0) == 200
                    for req in helper_reqs + lead_reqs
                ),
                "a chat request was unkeyed or non-200",
            ),
            (
                len(helper_offered_sets) == len(helper_reqs)
                and len(set(helper_offered_sets)) == 1,
                f"helper offered tool sets differ across requests: {helper_offered_sets}",
            ),
            (
                set(helper_offered) == _O12_HELPER_TOOLS_WITH_NESTING,
                f"helper offered tools = {helper_offered} (expected {sorted(_O12_HELPER_TOOLS_WITH_NESTING)})",
            ),
            (
                "websearch" not in helper_offered and "question" not in helper_offered,
                f"banned tools offered to helper: {banned_present}",
            ),
            (
                not search_like,
                f"internet/search-like tools offered to helper: {search_like}",
            ),
            (
                "subagent" in helper_offered,
                "helper under helpers=1 should be offered subagent (nesting allowed by production subagent=ask)",
            ),
            (
                "agent" not in config_used,
                "config_used carries a per-agent block that could override permissions",
            ),
            (
                all(rule in deny_on for rule in _O12_HELPER_REQUIRED_DENIES),
                f"missing production denies: {[r for r in _O12_HELPER_REQUIRED_DENIES if r not in deny_on]}",
            ),
            (
                len(subagent_rules_on) == 1
                and subagent_rules_on[0]["effect"] == "ask"
                and len(subagent_rules_off) == 1
                and subagent_rules_off[0]["effect"] == "deny",
                f"subagent rule on/off = {subagent_rules_on!r} / {subagent_rules_off!r}",
            ),
            (
                non_subagent_on == non_subagent_off,
                "production permissions with helpers=1 differ from helpers=None beyond the subagent rule",
            ),
            (
                actual_names == expected_names,
                f"helper tool names = {actual_names} (expected {expected_names})",
            ),
            (
                actual_inputs == expected_inputs,
                f"helper tool inputs = {actual_inputs} (expected {expected_inputs})",
            ),
            (
                actual_statuses == ["completed"] + ["error"] * 5,
                f"helper tool statuses = {actual_statuses}",
            ),
            (
                "helper-allowed-ok" in allowed_blob,
                "helper's allowed shell did not echo helper-allowed-ok",
            ),
            (
                all(
                    errors[i].get("type") == "permission.rejected"
                    and errors[i].get("message")
                    == (
                        "Permission denied: edit"
                        if i == 5
                        else "Permission denied: shell"
                    )
                    for i in range(1, 6)
                ),
                f"helper denied tool errors = {errors[1:]}",
            ),
        ]
        for ok, message in checks:
            if not ok:
                failures.append(message)
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    finally:
        try:
            serve.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            model.stop()
        except Exception:  # noqa: BLE001
            pass
        _remove_tree(root)
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 serve configured with the production permissions list from "
        "build_worker_opencode_config(helpers=1) (subagent='ask'; every other rule "
        "identical to the helpers-off Part-A list: external_directory deny, shell "
        "deny gates/golden/report.mjs/run.mjs, edit deny *opencode.json, doom_loop/"
        "question/websearch deny); lead spawned a helper via the subagent tool, "
        f"one permission ask ({facts['asks']}) admitted once; the HELPER's own "
        f"/v1/chat/completions requests offered tools[].function.name = "
        f"{facts['helper_offered']} (no websearch, no question, no internet/search "
        "tool; the 'subagent' tool IS offered to the helper by design when helpers "
        "are on because production sets subagent='ask' so helpers may nest — the "
        "disjoint-from-subagent part of Part A O12 holds only with helpers off); "
        "the helper's own shell/edit calls ran under those production rules: "
        "allowed 'echo helper-allowed-ok' completed, while shell on /opt/bench/gates, "
        "/opt/bench/golden, report.mjs, run.mjs and edit opencode.json each returned "
        f"permission.rejected ({facts['tool_statuses']}, "
        f"{facts['denied_errors']}) — forbidden commands/paths are refused for "
        "helpers too."
    )
    return _result(row, "PASS", evidence)


# ── O14 helper: three concurrent runs with helpers, each on its own model ───

_O14_HELPER_MARKERS = {
    "model-one": "H1",
    "model-two": "H2",
    "model-three": "H3",
}
_O14_HELPER_PROMPTS = {
    "model-one": "o14 helper alpha prompt unique-h111",
    "model-two": "o14 helper beta prompt unique-h222",
    "model-three": "o14 helper gamma prompt unique-h333",
}


def _o14_lead_steps(model_id: str) -> list[dict[str, Any]]:
    marker = _O14_HELPER_MARKERS[model_id]
    helper_prompt = f"[{marker}] {_O14_HELPER_PROMPTS[model_id]}"
    return [
        {
            "kind": "chat",
            "content": "",
            "usage": {"prompt_tokens": 300, "completion_tokens": 3},
            "tool_calls": [_helper_tool_call("Helper", helper_prompt)],
            "delay_s": 0.3,
        },
        {
            "kind": "chat",
            "content": f"o14 lead done {model_id}",
            "usage": {"prompt_tokens": 400, "completion_tokens": 5},
            "delay_s": 0.3,
        },
        {
            "kind": "chat",
            "content": f"o14 lead wake {model_id}",
            "usage": {"prompt_tokens": 450, "completion_tokens": 6},
            "delay_s": 0.3,
            "repeat": True,
        },
    ]


def _o14_helper_steps(model_id: str) -> list[dict[str, Any]]:
    return [
        {
            "kind": "chat",
            "content": "",
            "usage": {"prompt_tokens": 150, "completion_tokens": 2},
            "tool_calls": [{"name": "read", "arguments": {"path": "hello.txt"}}],
            "delay_s": 0.3,
        },
        {
            "kind": "chat",
            "content": f"o14 helper done {model_id}",
            "usage": {"prompt_tokens": 200, "completion_tokens": 7},
            "delay_s": 0.3,
        },
    ]


def row_o14_helper() -> dict[str, Any]:
    row = "O14"
    model = PretendModel(
        models={model_id: 262144 for model_id, _prompt in _O14_SESSIONS}
    ).start()
    roots = {
        model_id: _fresh_root(f"o14-helper-{model_id}")
        for model_id, _prompt in _O14_SESSIONS
    }
    serves = {
        model_id: _ConfiguredServe(
            roots[model_id], model.base_url, _o14_config_builder(model_id)
        )
        for model_id, _prompt in _O14_SESSIONS
    }
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        start_errors: list[str] = []

        def _start(model_id: str) -> None:
            try:
                serves[model_id].start()
            except Exception as exc:  # noqa: BLE001
                start_errors.append(f"{model_id}: {type(exc).__name__}: {exc}")

        threads = [
            threading.Thread(target=_start, args=(model_id,))
            for model_id, _prompt in _O14_SESSIONS
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if start_errors:
            raise AssertionError(
                "concurrent serve start failed: " + "; ".join(start_errors)
            )
        clients = {
            model_id: ServeClient(
                serves[model_id].serve_url,
                password=serves[model_id].password,
                timeout=15.0,
                poll_interval=0.1,
            )
            for model_id, _prompt in _O14_SESSIONS
        }
        sids = {
            model_id: clients[model_id].create_session(
                title=f"part-b-o14-helper-{model_id}"
            )
            for model_id, _prompt in _O14_SESSIONS
        }
        scripts: dict[str | None, list[dict[str, Any]]] = {}
        for model_id, _prompt in _O14_SESSIONS:
            scripts[sids[model_id]] = _o14_lead_steps(model_id)
            scripts[_O14_HELPER_MARKERS[model_id]] = _o14_helper_steps(model_id)
        model.set_scripts(scripts)
        prompts = {model_id: prompt for model_id, prompt in _O14_SESSIONS}
        spans: dict[str, tuple[float, float]] = {}
        drive_errors: list[str] = []

        def _drive(model_id: str) -> None:
            started = time.time()
            try:
                sid = sids[model_id]
                marker = _O14_HELPER_MARKERS[model_id]
                client = clients[model_id]
                client.send_prompt(sid, prompts[model_id])
                if not client.wait_busy(sid, timeout_s=15.0, since=0):
                    raise AssertionError("never went busy")
                deadline = time.monotonic() + 40.0
                h_count = 0
                lead_count = 0
                while time.monotonic() < deadline:
                    idle, reason = client.wait_idle_detailed(
                        sid, timeout_s=3.0, settle_s=0.2
                    )
                    h_count = model.request_count(chat=True, key=marker)
                    lead_count = model.request_count(chat=True, key=sid)
                    if (
                        idle
                        and reason == "idle"
                        and h_count >= 2
                        and lead_count >= 2
                        and client.children(sid)
                    ):
                        break
                    time.sleep(0.1)
                else:
                    raise AssertionError(
                        f"did not settle idle with helper: h={h_count} lead={lead_count}"
                    )
                idle2, reason2 = client.wait_idle_detailed(
                    sid, timeout_s=10.0, settle_s=0.2
                )
                if not (idle2 and reason2 == "idle"):
                    raise AssertionError(f"second wait_idle = {(idle2, reason2)}")
            except Exception as exc:  # noqa: BLE001
                drive_errors.append(f"{model_id}: {type(exc).__name__}: {exc}")
            spans[model_id] = (started, time.time())

        threads = [
            threading.Thread(target=_drive, args=(model_id,))
            for model_id, _prompt in _O14_SESSIONS
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if drive_errors:
            raise AssertionError("concurrent drive failed: " + "; ".join(drive_errors))

        reqs = model.requests(chat=True)
        helper_sids: dict[str, str] = {}
        for model_id, _prompt in _O14_SESSIONS:
            children = clients[model_id].children(sids[model_id])
            helper_sids[model_id] = children[0] if children else ""
        key_to_model = {sids[model_id]: model_id for model_id, _prompt in _O14_SESSIONS}
        for model_id, _prompt in _O14_SESSIONS:
            key_to_model[_O14_HELPER_MARKERS[model_id]] = model_id
        per_run: dict[str, dict[str, Any]] = {}
        for model_id, prompt in _O14_SESSIONS:
            sid = sids[model_id]
            marker = _O14_HELPER_MARKERS[model_id]
            helper_sid = helper_sids[model_id]
            lead_reqs = model.chat_requests(key=sid)
            helper_reqs = model.chat_requests(key=marker)
            lead_bodies = [
                req.get("body") if isinstance(req.get("body"), dict) else {}
                for req in lead_reqs
            ]
            helper_bodies = [
                req.get("body") if isinstance(req.get("body"), dict) else {}
                for req in helper_reqs
            ]
            blob = "\n".join(
                text
                for body in lead_bodies + helper_bodies
                for text in _body_texts(body)
            )
            per_run[model_id] = {
                "sid": sid,
                "helper_sid": helper_sid,
                "lead_requests": len(lead_reqs),
                "helper_requests": len(helper_reqs),
                "lead_models": [body.get("model") for body in lead_bodies],
                "helper_models": [body.get("model") for body in helper_bodies],
                "lead_first_user": [_first_user_text(body) for body in lead_bodies],
                "helper_first_user": [_first_user_text(body) for body in helper_bodies],
                "blob": blob,
            }
        facts = {
            "urls": [serves[mid].serve_url for mid, _p in _O14_SESSIONS],
            "passwords_distinct": len(
                {serves[mid].password for mid, _p in _O14_SESSIONS}
            ),
            "lead_sids": sids,
            "helper_sids": helper_sids,
            "requests_by_key": dict(
                Counter(
                    key_to_model.get(str(req.get("key")), f"unkeyed:{req.get('key')}")
                    for req in reqs
                )
            ),
            "per_run": {k: v["lead_requests"] for k, v in per_run.items()},
            "helper_requests": {k: v["helper_requests"] for k, v in per_run.items()},
            "spans": {mid: (round(a, 3), round(b, 3)) for mid, (a, b) in spans.items()},
            "total_chat_requests": len(reqs),
        }
        all_lead_sids = set(sids.values())
        all_helper_sids = set(helper_sids.values())
        checks: list[tuple[bool, str]] = [
            (
                len({serves[mid].serve_url for mid, _p in _O14_SESSIONS}) == 3,
                f"serve urls not distinct: {facts['urls']}",
            ),
            (
                len({serves[mid].password for mid, _p in _O14_SESSIONS}) == 3,
                "serve passwords not distinct",
            ),
            (len(all_lead_sids) == 3, f"lead session ids not distinct: {sids}"),
            (
                len(all_helper_sids) == 3
                and all_helper_sids.isdisjoint(all_lead_sids)
                and "" not in all_helper_sids,
                f"helper session ids = {helper_sids}",
            ),
            (
                all(str(req.get("key")) in key_to_model for req in reqs),
                f"unkeyed/foreign request keys: {[str(r.get('key')) for r in reqs if str(r.get('key')) not in key_to_model]}",
            ),
            (
                all(int(req.get("response_status") or 0) == 200 for req in reqs),
                f"non-200 chat requests: {[r.get('response_status') for r in reqs if r.get('response_status') != 200]}",
            ),
            (
                all(
                    body.get("model") == key_to_model[str(req.get("key"))]
                    for req, body in (
                        (
                            req,
                            req.get("body")
                            if isinstance(req.get("body"), dict)
                            else {},
                        )
                        for req in reqs
                    )
                ),
                "a request carried another run's body.model",
            ),
        ]
        for model_id, prompt in _O14_SESSIONS:
            info = per_run[model_id]
            marker = _O14_HELPER_MARKERS[model_id]
            helper_prompt = _O14_HELPER_PROMPTS[model_id]
            other_prompts = [
                other for other_id, other in _O14_SESSIONS if other_id != model_id
            ] + [
                _O14_HELPER_PROMPTS[other_id]
                for other_id, _p in _O14_SESSIONS
                if other_id != model_id
            ]
            checks.extend(
                [
                    (
                        info["lead_requests"] >= 2,
                        f"{model_id}: lead requests = {info['lead_requests']}",
                    ),
                    (
                        info["helper_requests"] == 2,
                        f"{model_id}: helper requests = {info['helper_requests']} (expected 2)",
                    ),
                    (
                        set(info["lead_models"]) == {model_id},
                        f"{model_id}: lead body.model = {sorted(set(info['lead_models']))}",
                    ),
                    (
                        set(info["helper_models"]) == {model_id},
                        f"{model_id}: helper body.model = {sorted(set(info['helper_models']))}",
                    ),
                    (
                        all(text == prompt for text in info["lead_first_user"]),
                        f"{model_id}: lead first user texts = {info['lead_first_user']}",
                    ),
                    (
                        all(
                            f"[{marker}] {helper_prompt}" in text
                            for text in info["helper_first_user"]
                        ),
                        f"{model_id}: helper first user texts = {info['helper_first_user']}",
                    ),
                    (
                        all(other not in info["blob"] for other in other_prompts),
                        f"{model_id}: saw another run's prompt",
                    ),
                    (
                        _session_marker(clients[model_id], info["helper_sid"])
                        == marker,
                        f"{model_id}: helper session marker mismatch",
                    ),
                ]
            )
            db_path = _db_path(roots[model_id])
            db_lead = _db_summary(db_path, info["sid"])
            db_helper = _db_summary(db_path, info["helper_sid"])
            own_ids = {info["sid"], info["helper_sid"]}
            other_ids = (all_lead_sids | all_helper_sids) - own_ids
            checks.extend(
                [
                    (
                        len(db_lead["session_ids"]) == 2
                        and db_lead["session_ids"][0] == info["sid"]
                        and set(db_lead["session_ids"]) == own_ids,
                        f"{model_id}: DB session_v2 = {db_lead['session_ids']}",
                    ),
                    (
                        not (set(db_lead["session_ids"]) & other_ids),
                        f"{model_id}: DB holds another run's sessions",
                    ),
                    (
                        db_lead["assistant_models"] == {model_id},
                        f"{model_id}: DB lead assistant models = {db_lead['assistant_models']}",
                    ),
                    (
                        db_helper["assistant_models"] == {model_id},
                        f"{model_id}: DB helper assistant models = {db_helper['assistant_models']}",
                    ),
                ]
            )
        overlap = max(a for a, _b in spans.values()) < min(
            b for _a, b in spans.values()
        )
        checks.append((overlap, f"drive spans did not overlap: {spans}"))
        for ok, message in checks:
            if not ok:
                failures.append(message)
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    finally:
        for serve in serves.values():
            try:
                serve.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            model.stop()
        except Exception:  # noqa: BLE001
            pass
        for root in roots.values():
            _remove_tree(root)
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "3 real 2.7.0 serves started concurrently with helpers on, each isolated "
        "(own temp HOME/XDG/port/password: distinct urls, passwords, 3 distinct "
        "lead session ids + 3 distinct helper session ids) and each on its own "
        "model (model-one/model-two/model-three); each run's lead spawned a helper "
        "(markers H1/H2/H3 routed separately on the one pretend model) and the "
        "prompts were driven concurrently (drive spans overlapped); each run's "
        "lead AND helper chat requests carry only that run's body.model and its "
        "own unique lead/helper prompt with no other run's prompt in their body "
        "texts; each isolated session DB holds only its own two sessions (lead + "
        "its helper) and assistant model.id == its run's model; total chat "
        f"requests = {facts['total_chat_requests']} ({facts['requests_by_key']}), "
        "no cross-contamination."
    )
    return _result(row, "PASS", evidence)


# ── O15 helper: old 1.x doors still rejected by name with a helper active ───


def _old_door_evidence(
    client: ServeClient,
    url: str,
    password: str,
    failures: list[str],
) -> tuple[dict[str, tuple[int, str]], dict[str, str]]:
    raw_results: dict[str, tuple[int, str]] = {}
    rejections: dict[str, str] = {}
    for door in _O15_OLD_DOORS:
        status, content_type, body = _raw_get(url + door, password)
        raw_results[door] = (status, content_type)
        if status != 200:
            failures.append(f"old door {door}: HTTP {status} (expected 200)")
        if "text/html" not in content_type.lower():
            failures.append(
                f"old door {door}: content-type {content_type!r} (expected text/html)"
            )
        head = body[:200].lower()
        if b"<html" not in head and b"<!doctype html" not in head:
            failures.append(f"old door {door}: body is not an HTML page")
        for label, call in (
            ("client.get_json", lambda d=door: client.get_json(d)),
            (
                "_http_status",
                lambda d=door: _http_status(
                    "GET", url + d, password=password, timeout=5.0
                ),
            ),
        ):
            try:
                call()
            except NonJsonResponse as exc:
                reason = str(exc.reason)
                rejections[f"{door}:{label}"] = reason
                lowered = reason.lower()
                if type(exc).__name__ != "NonJsonResponse":
                    failures.append(f"{door}:{label}: class name {type(exc).__name__}")
                if url + door not in reason:
                    failures.append(f"{door}:{label}: url missing from reason")
                if "html" not in lowered:
                    failures.append(f"{door}:{label}: 'html' missing from reason")
                if "old door" not in lowered and "not the json api" not in lowered:
                    failures.append(
                        f"{door}:{label}: 'old door'/'not the JSON API' missing "
                        f"from reason: {reason!r}"
                    )
                if "html" not in str(exc.content_type or "").lower():
                    failures.append(
                        f"{door}:{label}: content_type attr = {exc.content_type!r}"
                    )
            except Exception as exc:  # noqa: BLE001
                failures.append(
                    f"{door}:{label}: raised {type(exc).__name__} instead of "
                    f"NonJsonResponse: {exc}"
                )
            else:
                failures.append(
                    f"{door}:{label}: accepted the HTML-200 door (no exception)"
                )
    return raw_results, rejections


def row_o15_helper() -> dict[str, Any]:
    row = "O15"
    model = PretendModel().start()
    root = _fresh_root("o15-helper")
    serve = OpencodeServeProcess(root, model.base_url)
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        url = serve.start()
        client = ServeClient(
            url, password=serve.password, timeout=10.0, poll_interval=0.1
        )
        sid = client.create_session(title="part-b-o15-helper")
        model.set_scripts(
            {
                None: [
                    {
                        "kind": "chat",
                        "content": "",
                        "usage": {"prompt_tokens": 300, "completion_tokens": 3},
                        "tool_calls": [
                            _helper_tool_call("Helper", "[H1] o15 helper work")
                        ],
                        "delay_s": 0.1,
                    },
                    {
                        "kind": "chat",
                        "content": "o15 lead done",
                        "usage": {"prompt_tokens": 400, "completion_tokens": 5},
                        "delay_s": 0.1,
                        "repeat": True,
                    },
                ],
                "H1": [{"kind": "hang", "hold_s": 30}],
            }
        )
        before = len(client.get_messages(sid))
        client.send_prompt(sid, "o15 do the work")
        if not client.wait_busy(sid, timeout_s=10.0, since=before):
            raise AssertionError("lead never went busy")
        helper_sids: list[str] = []
        helper_hanging = False
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            helper_sids = client.children(sid)
            h1_reqs = model.chat_requests(key="H1")
            if helper_sids and h1_reqs and h1_reqs[0].get("hanging"):
                helper_hanging = True
                break
            time.sleep(0.1)
        helper_sid = helper_sids[0] if helper_sids else ""
        raw_results, rejections = _old_door_evidence(
            client, url, serve.password, failures
        )
        health = client.health()
        version = str(health.get("version") or "")
        helper_msgs = client.get_messages(helper_sid) if helper_sid else []
        helper_user_texts = [
            str(message.get("text"))
            for message in helper_msgs
            if isinstance(message, dict) and message.get("type") == "user"
        ]
        helper_json = (
            client.get_json(f"/api/session/{helper_sid}") if helper_sid else {}
        )
        facts = {
            "old_doors": raw_results,
            "rejections": len(rejections),
            "new_door_version": version,
            "helper_sid": helper_sid,
            "helper_hanging": helper_hanging,
            "helper_messages": len(helper_msgs),
        }
        checks = [
            (len(helper_sids) == 1, f"helper sessions = {helper_sids}"),
            (helper_hanging, "helper was not active (hanging model request)"),
            (
                len(rejections) == len(_O15_OLD_DOORS) * 2,
                f"rejections = {len(rejections)} (expected {len(_O15_OLD_DOORS) * 2})",
            ),
            (version == "2.7.0", f"new-door /api/info version = {version!r}"),
            (
                bool(helper_sid) and bool(helper_msgs),
                f"helper session {helper_sid!r} messages = {len(helper_msgs)}",
            ),
            (
                any("[H1]" in text for text in helper_user_texts),
                f"helper user texts = {helper_user_texts}",
            ),
            (
                isinstance(helper_json, dict) and bool(helper_json.get("data")),
                f"helper session JSON = {str(helper_json)[:120]}",
            ),
        ]
        for ok, message in checks:
            if not ok:
                failures.append(message)
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    finally:
        try:
            model.release_hangs()
        except Exception:  # noqa: BLE001
            pass
        try:
            serve.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            model.stop()
        except Exception:  # noqa: BLE001
            pass
        _remove_tree(root)
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    sample = next(iter(rejections.values()), "")
    evidence = (
        "real 2.7.0 serve with a helper active (lead spawned helper [H1]; helper's "
        "model request held open/hanging on the pretend model while probed; child "
        f"session {facts['helper_sid']}): old 1.x doors /global/health, "
        "/config/providers, /session each still answer HTTP 200 text/html, and "
        "ServeClient.get_json and harness.serve_transport._http_status still reject "
        "all 6 with NonJsonResponse BY NAME — sample reason "
        f"{sample!r} (names URL, text/html and 'old door or HTML, not the JSON API'); "
        "client.health() still reports version 2.7.0; the helper's own session "
        "remains reachable by its id (get_messages returned its user message with "
        "[H1]; GET /api/session/<helper id> returned JSON data)."
    )
    return _result(row, "PASS", evidence)


# ── O16 helper: forbidden strings / old doors / person+machine paths ────────
# Built from pieces so this scanner's own source never matches its grep.


def _names_of_whoever_runs_this() -> list[str]:
    """Taken from the computer, so the project never holds one, not even in pieces."""
    me = pwd.getpwuid(os.getuid())
    return sorted({n for n in (me.pw_name, *me.pw_gecos.split()) if len(n) > 3})


#: Nobody's name and no folder of anybody's computer belongs in the project.
_O16_PERSON_RE = "|".join(
    (*map(re.escape, _names_of_whoever_runs_this()), "/Users/[a-z]")
)
_O16_FROZEN_PREFIXES = ("grader/", "task/", "images/grader/")


def _run_git_grep(args: list[str]) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "grep", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return [line for line in proc.stdout.splitlines() if line.strip()]


def _rel_path_line(hit: str) -> str:
    rel = hit.replace(f"{REPO_ROOT}/", "")
    parts = rel.split(":", 2)
    return f"{parts[0]}:{parts[1]}" if len(parts) >= 2 else rel


def row_o16_helper() -> dict[str, Any]:
    row = "O16"
    forbidden_args = [
        "-rn",
        "--exclude-dir=.git",
        "--exclude-dir=__pycache__",
        "--exclude-dir=node_modules",
        "--exclude-dir=golden-11820-reference",
        "-E",
        _O16_FORBIDDEN_RE,
        str(REPO_ROOT),
    ]
    old_door_args = [
        "-rn",
        "--exclude-dir=__pycache__",
        "-E",
        _O16_OLD_DOOR_RE,
        str(REPO_ROOT / "harness"),
    ]
    forbidden_hits = _run_grep(forbidden_args)
    old_door_hits = _run_grep(old_door_args)
    source_hits = [hit for hit in forbidden_hits if f"{REPO_ROOT}/dev/runs/" not in hit]
    log_hits = [hit for hit in forbidden_hits if hit not in source_hits]
    old_route_hits = [hit for hit in old_door_hits if re.search(_O16_OLD_ROUTE_RE, hit)]
    allowed_sentence_hits = [hit for hit in source_hits if "older opencode" in hit]
    forbidden_pattern_source_hits = [
        hit for hit in source_hits if hit not in allowed_sentence_hits
    ]
    nonfrozen_args = [
        "-n",
        "-i",
        "-E",
        _O16_PERSON_RE,
        "--",
        ".",
        ":(exclude)grader/**",
        ":(exclude)task/**",
        ":(exclude)images/grader/**",
    ]
    nonfrozen_hits = _run_git_grep(nonfrozen_args)
    all_person_hits = _run_git_grep(["-n", "-i", "-E", _O16_PERSON_RE, "--", "."])
    frozen_hits = [
        hit for hit in all_person_hits if hit.startswith(_O16_FROZEN_PREFIXES)
    ]
    nonfrozen_from_all = [
        hit for hit in all_person_hits if not hit.startswith(_O16_FROZEN_PREFIXES)
    ]
    frozen_files = sorted({hit.split(":", 1)[0] for hit in frozen_hits})
    forbidden_cmd = (
        "grep -rn --exclude-dir=.git --exclude-dir=__pycache__ "
        "--exclude-dir=node_modules --exclude-dir=golden-11820-reference "
        f"-E '{_O16_FORBIDDEN_RE}' {REPO_ROOT}"
    )
    old_door_cmd = (
        "grep -rn --exclude-dir=__pycache__ -E "
        f"'{_O16_OLD_DOOR_RE}' {REPO_ROOT / 'harness'}"
    )
    person_cmd = (
        "git -C "
        f"{REPO_ROOT} grep -n -i -E '{_O16_PERSON_RE}' -- . "
        "':(exclude)grader/**' ':(exclude)task/**' ':(exclude)images/grader/**'"
    )
    failures: list[str] = []
    if forbidden_pattern_source_hits:
        failures.append(
            f"{len(forbidden_pattern_source_hits)} source match(es) for "
            f"{_O16_FORBIDDEN_RE}"
        )
    if old_route_hits:
        failures.append(
            f"{len(old_route_hits)} old-door route/identifier match(es) in harness/"
        )
    if nonfrozen_hits or nonfrozen_from_all:
        failures.append(
            f"{len(nonfrozen_hits)} non-frozen person/machine-path match(es): "
            + "; ".join(nonfrozen_hits or nonfrozen_from_all)
        )
    if not any("grader/driver/prove.mjs" in path for path in frozen_files):
        failures.append(
            f"expected frozen grader prove.mjs among frozen files: {frozen_files}"
        )
    if failures:
        source_summary = "; ".join(
            _rel_path_line(hit) for hit in forbidden_pattern_source_hits
        )
        evidence = (
            f"FAIL: grep `{forbidden_cmd}` -> {len(forbidden_hits)} line(s): "
            f"{len(source_hits)} in source/tests/docs ([{source_summary}]) + "
            f"{len(log_hits)} in gitignored dev/runs logs; old-door grep "
            f"`{old_door_cmd}` -> {len(old_door_hits)} line(s), "
            f"{len(old_route_hits)} old-door routes/identifiers; person/machine "
            f"grep `{person_cmd}` -> {len(nonfrozen_hits)} non-frozen hit(s); "
            f"frozen grader remainder = {len(frozen_hits)} line(s) in "
            f"{len(frozen_files)} file(s): " + " | ".join(frozen_hits)
        )
        return _result(row, "FAIL", evidence)
    evidence = (
        f"grep `{forbidden_cmd}` -> 0 source matches ({len(log_hits)} gitignored "
        f"dev/runs log lines ignored); old-door grep `{old_door_cmd}` -> 0 "
        "old-door routes/identifiers; version-free 'older opencode' resume "
        f"sentence present and allowed; person/machine-path grep `{person_cmd}` "
        "-> 0 non-frozen hits; the only remaining hits are the frozen grader "
        f"files: {len(frozen_hits)} line(s) in {len(frozen_files)} file(s) "
        f"({', '.join(frozen_files)}), listed verbatim: " + " | ".join(frozen_hits)
    )
    return _result(row, "PASS", evidence)


def main() -> int:
    rows = (
        row_o11_helper,
        row_o12_helper,
        row_o14_helper,
        row_o15_helper,
        row_o16_helper,
    )
    results = [fn() for fn in rows]
    for result in results:
        print(f"{result['row']} {result['status']} {result['evidence']}")
    return 0 if all(r["status"] != "FAIL" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
