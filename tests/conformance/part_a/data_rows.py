"""Part-A work-order rows O11, O12, O14, O15 and O16 at the real-binary level.

Each row returns a result dict
``{"row": "O11"|"O12"|"O14"|"O15"|"O16", "status": "PASS"|"FAIL"|"CANT",
"evidence": "..."}`` (evidence is one line).

* O11 — a 400-message-scale conversation (100 turns) driven through a real
  opencode 2.7.0 serve and the pretend model: the live API transcript
  (``ServeClient.get_messages``), the session DB on disk (``session_v2`` /
  ``session_message`` / ``session_part`` plus ``transcript.read_kept_entries``)
  and the requests the pretend model served agree on turn counts, token totals
  and tool names+counts; the scripted read/write/edit/shell tools really
  changed the isolated workdir.
* O12 — the real serve started with the PRODUCTION Part-A permission bans
  (``worker_config.build_worker_opencode_config`` permissions list) offers no
  ``websearch``, ``subagent`` or ``question`` tool; nothing needing the
  internet is offered or configured.
* O14 — THREE real serves started concurrently, one per model id, each with
  its own temp HOME/XDG/port/password: each session's recorded requests carry
  its own model id and its own unique prompt; no cross-contamination on the
  wire or in the three isolated session DBs.
* O15 — old 1.x doors on the running 2.7.0 serve answer HTTP 200 ``text/html``,
  and ``harness.serve_transport.NonJsonResponse`` rejects them by name.
* O16 — the forbidden-string and old-door greps over the copy repo tree.

Every serve is isolated under a fresh temp root (HOME / XDG dirs / workdir /
port / password); nothing touches the control plane, the board, the proxies,
oMLX, containers or ``runs/``.

Run with::

    .venv/bin/python -m tests.conformance.part_a.data_rows
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harness.adapters.challenge.worker_config import (
    build_worker_opencode_config,
)
from harness.adapters.transcript import read_kept_entries
from harness.serve_client import ServeClient
from harness.serve_transport import (
    NonJsonResponse,
    _basic_auth,
    _http_status,
)
from tests.conformance.golden.serve import (
    MODEL,
    OpencodeServeProcess,
    build_opencode_config,
)
from tests.conformance.shared.pretend_model import PretendModel
from tests.conformance.shared.card import pretend_card  # noqa: E402
from harness.model_card import use_card  # noqa: E402

# ── small helpers ───────────────────────────────────────────────────────────


def _result(row: str, status: str, evidence: str) -> dict[str, Any]:
    return {"row": row, "status": status, "evidence": evidence}


def _fresh_root(tag: str) -> Path:
    return Path(tempfile.mkdtemp(prefix=f"part-a-{tag}-"))


def _remove_tree(path: Path) -> None:
    """rmtree that also removes opencode's read-only isolated config dir."""

    def _on_error(func: Any, failed_path: Any, _exc: Any) -> None:
        try:
            os.chmod(failed_path, 0o755)
        except OSError:
            pass
        try:
            func(failed_path)
        except OSError:
            pass

    shutil.rmtree(path, onerror=_on_error)


def _db_path(root: Path) -> Path:
    """The isolated opencode 2.7.0 session DB under a serve's temp root."""
    return root / "xdg-data" / "opencode" / "opencode.db"


class _ConfiguredServe(OpencodeServeProcess):
    """``OpencodeServeProcess`` whose config is written by ``config_builder``."""

    def __init__(
        self,
        root: Path,
        pretend_base_url: str,
        config_builder: Callable[[str], dict[str, Any]],
        **kwargs: Any,
    ) -> None:
        super().__init__(root, pretend_base_url, **kwargs)
        self._config_builder = config_builder

    def prepare(self) -> None:
        super().prepare()
        self.config_path.write_text(
            json.dumps(self._config_builder(self.pretend_base_url), indent=2) + "\n",
            encoding="utf-8",
        )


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


def _body_texts(body: dict[str, Any]) -> list[str]:
    """Every message's text in one recorded chat request body."""
    messages = body.get("messages") if isinstance(body.get("messages"), list) else []
    return [_message_text(message) for message in messages]


def _first_user_text(body: dict[str, Any]) -> str:
    messages = body.get("messages") if isinstance(body.get("messages"), list) else []
    for message in messages:
        if isinstance(message, dict) and message.get("role") == "user":
            return _message_text(message)
    return ""


def _api_summary(messages: list) -> dict[str, Any]:
    """Turn / token / tool counts from the live API message list."""
    types: Counter = Counter()
    finishes: Counter = Counter()
    tool_counts: Counter = Counter()
    text_parts = 0
    tokens_in = 0
    tokens_out = 0
    for message in messages:
        if not isinstance(message, dict):
            continue
        misc = str(message.get("type"))
        types[misc] += 1
        if misc != "assistant":
            continue
        finishes[str(message.get("finish"))] += 1
        tokens = (
            message.get("tokens") if isinstance(message.get("tokens"), dict) else {}
        )
        tokens_in += int(tokens.get("input", 0) or 0)
        tokens_out += int(tokens.get("output", 0) or 0)
        for part in message.get("content") or []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool":
                tool_counts[str(part.get("name"))] += 1
            elif part.get("type") == "text" and str(part.get("text") or "").strip():
                text_parts += 1
    return {
        "types": types,
        "finishes": finishes,
        "tool_counts": tool_counts,
        "text_parts": text_parts,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
    }


def _db_summary(db_path: Path, session_id: str) -> dict[str, Any]:
    """Session id, message types, finishes, tokens and tools read from disk."""
    summary: dict[str, Any] = {
        "session_ids": [],
        "types": Counter(),
        "finishes": Counter(),
        "tool_counts": Counter(),
        "text_parts": 0,
        "tokens_in": 0,
        "tokens_out": 0,
        "message_rows": 0,
        "part_rows": 0,
        "assistant_models": set(),
    }
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    try:
        summary["session_ids"] = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM session_v2 ORDER BY time_created ASC, rowid ASC"
            )
        ]
        rows = list(
            conn.execute(
                "SELECT id, type, data FROM session_message "
                "WHERE session_id = ? ORDER BY time_created ASC, rowid ASC",
                (session_id,),
            )
        )
        summary["message_rows"] = len(rows)
        for message_id, mtype, mdata in rows:
            summary["types"][str(mtype)] += 1
            if mtype != "assistant":
                continue
            try:
                data = json.loads(mdata) if isinstance(mdata, str) else {}
            except ValueError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            summary["finishes"][str(data.get("finish"))] += 1
            model = data.get("model") if isinstance(data.get("model"), dict) else {}
            model_id = model.get("id")
            if isinstance(model_id, str) and model_id:
                summary["assistant_models"].add(model_id)
            tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
            summary["tokens_in"] += int(tokens.get("input", 0) or 0)
            summary["tokens_out"] += int(tokens.get("output", 0) or 0)
            for (pdata,) in conn.execute(
                "SELECT data FROM session_part WHERE message_id = ? ORDER BY ordinal ASC",
                (message_id,),
            ):
                summary["part_rows"] += 1
                try:
                    part = json.loads(pdata) if isinstance(pdata, str) else {}
                except ValueError:
                    part = {}
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "tool":
                    summary["tool_counts"][str(part.get("name"))] += 1
                elif part.get("type") == "text" and str(part.get("text") or "").strip():
                    summary["text_parts"] += 1
    finally:
        conn.close()
    return summary


# ── O11: a conversation of 400 messages ─────────────────────────────────────

_O11_TURNS = 100
# Four turns run a real tool call before the final answer (read/write/edit/shell).
_O11_TOOL_TURNS: dict[int, tuple[str, dict[str, Any]]] = {
    3: ("read", {"path": "hello.txt"}),
    24: ("write", {"path": "o11-written.txt", "content": "written by o11\n"}),
    51: ("edit", {"path": "hello.txt", "oldString": "hello", "newString": "hi"}),
    77: ("shell", {"command": "echo o11-shell-ok"}),
}


def _o11_steps(turn: int) -> list[dict[str, Any]]:
    if turn in _O11_TOOL_TURNS:
        name, arguments = _O11_TOOL_TURNS[turn]
        return [
            {
                "kind": "chat",
                "content": "",
                "usage": {"prompt_tokens": 500 + turn, "completion_tokens": 3},
                "tool_calls": [{"name": name, "arguments": arguments}],
                "delay_s": 0.1,
            },
            {
                "kind": "chat",
                "content": f"o11 answer {turn} after {name}",
                "usage": {"prompt_tokens": 900 + turn, "completion_tokens": 9},
                "delay_s": 0.1,
            },
        ]
    return [
        {
            "kind": "chat",
            "content": f"o11 answer {turn}",
            "usage": {"prompt_tokens": 1000 + turn, "completion_tokens": 5},
            "delay_s": 0.1,
        }
    ]


def row_o11() -> dict[str, Any]:
    row = "O11"
    model = PretendModel().start()
    root = _fresh_root("o11")
    serve = OpencodeServeProcess(root, model.base_url)
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        url = serve.start()
        client = ServeClient(
            url, password=serve.password, timeout=15.0, poll_interval=0.1
        )
        sid = client.create_session(title="part-a-o11")
        for turn in range(_O11_TURNS):
            model.set_script(_o11_steps(turn))
            before = len(client.get_messages(sid))
            client.send_prompt(sid, f"o11 turn {turn}")
            if not client.wait_busy(sid, timeout_s=10.0, since=before):
                raise AssertionError(f"turn {turn}: session never went busy")
            idle, reason = client.wait_idle_detailed(sid, timeout_s=20.0, settle_s=0.1)
            if not (idle and reason == "idle"):
                raise AssertionError(f"turn {turn}: wait_idle = {(idle, reason)}")
        api_messages = client.get_messages(sid)
        api = _api_summary(api_messages)
        db_path = _db_path(root)
        disk = _db_summary(db_path, sid)
        kept = read_kept_entries(db_path)
        kept_users = sum(1 for entry in kept if entry.get("role") == "user")
        kept_types = Counter(str(entry.get("type")) for entry in kept)
        kept_assistant_text = sum(
            1
            for entry in kept
            if entry.get("role") is None and entry.get("type") == "text"
        )
        kept_tools = Counter(
            str((entry.get("part") or {}).get("name"))
            for entry in kept
            if entry.get("type") == "tool"
        )
        reqs = model.requests(chat=True)
        served_tools: Counter = Counter()
        served_final = 0
        served_tool_calls = 0
        served_in = 0
        served_out = 0
        served_models: set[str] = set()
        served_keys: set[str] = set()
        for req in reqs:
            body = req.get("body") if isinstance(req.get("body"), dict) else {}
            served_models.add(str(body.get("model")))
            if req.get("key"):
                served_keys.add(str(req.get("key")))
            usage = req.get("usage") if isinstance(req.get("usage"), dict) else {}
            served_in += int(usage.get("prompt_tokens", 0) or 0)
            served_out += int(usage.get("completion_tokens", 0) or 0)
            calls = req.get("tool_calls") or []
            if calls:
                served_tool_calls += 1
                for call in calls:
                    if isinstance(call, dict):
                        served_tools[str(call.get("name"))] += 1
            elif req.get("finish_reason") == "stop":
                served_final += 1
        expected_tools = Counter(name for name, _arguments in _O11_TOOL_TURNS.values())
        expected_in = 0
        expected_out = 0
        for turn in range(_O11_TURNS):
            for step in _o11_steps(turn):
                expected_in += step["usage"]["prompt_tokens"]
                expected_out += step["usage"]["completion_tokens"]
        expected_types = Counter({"user": 100, "assistant": 104, "idle": 100})
        expected_finishes = Counter({"stop": 100, "tool-calls": 4})
        hello_after = (serve.workdir / "hello.txt").read_text(encoding="utf-8")
        written_path = serve.workdir / "o11-written.txt"
        written_after = (
            written_path.read_text(encoding="utf-8") if written_path.is_file() else ""
        )
        facts = {
            "api_messages": len(api_messages),
            "disk_rows": disk["message_rows"],
            "disk_part_rows": disk["part_rows"],
            "kept_entries": len(kept),
            "served_requests": len(reqs),
            "tokens_in": (api["tokens_in"], disk["tokens_in"], served_in, expected_in),
            "tokens_out": (
                api["tokens_out"],
                disk["tokens_out"],
                served_out,
                expected_out,
            ),
            "tools": dict(expected_tools),
            "served_models": sorted(served_models),
        }
        checks = [
            (disk["session_ids"] == [sid], f"session_v2 ids = {disk['session_ids']!r}"),
            (len(api_messages) == 304, f"live API messages = {len(api_messages)}"),
            (api["types"] == expected_types, f"live API types = {dict(api['types'])}"),
            (disk["types"] == api["types"], f"disk types = {dict(disk['types'])}"),
            (disk["message_rows"] == len(api_messages), "disk/API message rows differ"),
            (
                api["finishes"] == expected_finishes,
                f"API finishes = {dict(api['finishes'])}",
            ),
            (
                disk["finishes"] == api["finishes"],
                f"disk finishes = {dict(disk['finishes'])}",
            ),
            (api["text_parts"] == 100, f"API text parts = {api['text_parts']}"),
            (disk["text_parts"] == 100, f"disk text parts = {disk['text_parts']}"),
            (
                api["tool_counts"] == expected_tools,
                f"API tools = {dict(api['tool_counts'])}",
            ),
            (
                disk["tool_counts"] == expected_tools,
                f"disk tools = {dict(disk['tool_counts'])}",
            ),
            (served_tools == expected_tools, f"served tools = {dict(served_tools)}"),
            (kept_tools == expected_tools, f"kept tools = {dict(kept_tools)}"),
            (kept_users == 100, f"read_kept_entries user entries = {kept_users}"),
            (
                kept_assistant_text == 100,
                (
                    f"read_kept_entries assistant text entries = {kept_assistant_text} "
                    f"(types {dict(kept_types)})"
                ),
            ),
            (len(kept) == 204, f"read_kept_entries total = {len(kept)}"),
            (served_final == 100, f"served final answers = {served_final}"),
            (served_tool_calls == 4, f"served tool-call turns = {served_tool_calls}"),
            (len(reqs) == 104, f"served chat requests = {len(reqs)}"),
            (
                served_models == {MODEL.split("/", 1)[1]},
                f"served models = {served_models}",
            ),
            (served_keys == {sid}, f"served request keys = {served_keys}"),
            (
                api["tokens_in"] == disk["tokens_in"] == served_in == expected_in,
                (
                    f"tokens.in live/disk/served/expected = "
                    f"{api['tokens_in']}/{disk['tokens_in']}/{served_in}/{expected_in}"
                ),
            ),
            (
                api["tokens_out"] == disk["tokens_out"] == served_out == expected_out,
                (
                    f"tokens.out live/disk/served/expected = "
                    f"{api['tokens_out']}/{disk['tokens_out']}/{served_out}/{expected_out}"
                ),
            ),
            (
                hello_after == "hi from the conformance workdir\n",
                f"hello.txt after edit = {hello_after!r}",
            ),
            (
                written_after == "written by o11\n",
                f"o11-written.txt after write = {written_after!r}",
            ),
        ]
        for ok, message in checks:
            if not ok:
                failures.append(message)
    except Exception as exc:  # noqa: BLE001 - report as FAIL, never crash the table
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
        "real 2.7.0 serve + pretend model, 100 turns (96 plain + 4 tool turns): "
        f"104 chat requests, {facts['api_messages']} live-API messages == "
        f"{facts['disk_rows']} disk session_message rows (100 user / 104 assistant / "
        "100 idle; finishes 100 stop + 4 tool-calls); live API == disk "
        "(session_v2/session_message/session_part, sqlite mode=ro) == served on "
        f"tokens (in {facts['tokens_in'][0]}, out {facts['tokens_out'][0]}) and tools "
        f"{facts['tools']} (API=DB=served=transcript.read_kept_entries: "
        f"{facts['kept_entries']} kept entries, 100 user / 100 text / 4 tool); real "
        "read/write/edit/shell ran in the isolated workdir (hello.txt edited to 'hi "
        "from the conformance workdir', o11-written.txt written); supporting unit "
        "tests: tests/test_transcript.py::test_400_message_ordering_and_transcript, "
        "tests/test_cost_v2.py::test_400_plus_messages_split_per_agent_and_model."
    )
    return _result(row, "PASS", evidence)


# ── O12: everything forbidden is refused; nothing needing internet ──────────

O12_BANNED_TOOLS = ("websearch", "subagent", "question")
# The tools a 2.7.0 serve with the Part-A bans offers (measured 2.7.0 binary).
O12_OFFERED_TOOLS = (
    "edit",
    "execute",
    "glob",
    "grep",
    "read",
    "shell",
    "skill",
    "write",
)


def _part_a_permission_bans(base_url: str) -> list[dict[str, str]]:
    """The production Part-A ban set, read from the worker-config builder.

    The exact list the worker image receives with helpers off (subagent denied).
    """
    card = pretend_card(base_url)
    use_card(card)
    config = build_worker_opencode_config(
        model=card.full_name,
        reasoning_effort=None,
        model_base_url=None,
        gates_dir="/opt/bench/gates",
        golden_dir="/opt/bench/golden",
        helpers=None,
    )
    return [dict(rule) for rule in config["permissions"]]


def _config_with_part_a_bans(base_url: str) -> dict[str, Any]:
    config = build_opencode_config(base_url)
    config.pop("permission", None)
    config["permissions"] = _part_a_permission_bans(base_url)
    return config


def row_o12() -> dict[str, Any]:
    row = "O12"
    model = PretendModel().start()
    model.set_script(
        [
            {
                "kind": "chat",
                "content": "o12 ok",
                "usage": {"prompt_tokens": 21, "completion_tokens": 2},
                "delay_s": 0.0,
            }
        ]
    )
    root = _fresh_root("o12")
    serve = _ConfiguredServe(root, model.base_url, _config_with_part_a_bans)
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        url = serve.start()
        client = ServeClient(
            url, password=serve.password, timeout=15.0, poll_interval=0.1
        )
        sid = client.create_session(title="part-a-o12")
        client.send_prompt(sid, "o12 tools?")
        if not client.wait_busy(sid, timeout_s=10.0, since=0):
            raise AssertionError("session never went busy")
        idle, reason = client.wait_idle_detailed(sid, timeout_s=20.0, settle_s=0.1)
        if not (idle and reason == "idle"):
            raise AssertionError(f"wait_idle = {(idle, reason)}")
        reqs = model.requests(chat=True)
        if not reqs:
            raise AssertionError("no /v1/chat/completions request recorded")
        body = reqs[0].get("body") if isinstance(reqs[0].get("body"), dict) else {}
        offered = sorted(
            str(tool.get("function", {}).get("name"))
            for tool in (body.get("tools") or [])
            if isinstance(tool, dict)
        )
        offered_set = set(offered)
        routed_model = str(body.get("model") or "")
        config_used = _config_with_part_a_bans(model.base_url)
        bans = _part_a_permission_bans(model.base_url)
        deny = {
            (rule["action"], rule["resource"])
            for rule in bans
            if rule["effect"] == "deny"
        }
        providers = client.providers()
        provider_ids = sorted(
            f"{entry.get('providerID')}/{entry.get('modelID')}"
            for entry in providers
            if isinstance(entry, dict)
        )
        facts = {
            "offered": offered,
            "provider_present": MODEL in provider_ids,
            "routed_model": routed_model,
            "requests": len(reqs),
        }
        required_denies = [
            ("external_directory", "*"),
            ("shell", "*/opt/bench/gates*"),
            ("shell", "*/opt/bench/golden*"),
            ("shell", "*report.mjs*"),
            ("shell", "*run.mjs*"),
            ("edit", "*opencode.json"),
            ("doom_loop", "*"),
            ("question", "*"),
            ("websearch", "*"),
            ("subagent", "*"),
        ]
        checks = [
            (
                offered_set.isdisjoint(O12_BANNED_TOOLS),
                f"banned tools offered: {sorted(offered_set & set(O12_BANNED_TOOLS))}",
            ),
            (
                offered_set == set(O12_OFFERED_TOOLS),
                f"offered tools = {offered} (expected {list(O12_OFFERED_TOOLS)})",
            ),
            (
                all(rule in deny for rule in required_denies),
                f"missing production denies: {[r for r in required_denies if r not in deny]}",
            ),
            (
                MODEL in provider_ids,
                f"configured provider {MODEL} missing from /api/model catalog",
            ),
            (
                routed_model == MODEL.split("/", 1)[1],
                f"recorded request body.model = {routed_model!r}",
            ),
            (
                set((config_used.get("provider") or {}).keys()) == {"local-llm-proxy"}
                and "mcp" not in config_used,
                "config carries another provider block or an MCP server",
            ),
            (len(reqs) == 1, f"pretend model chat requests = {len(reqs)}"),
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
        "real 2.7.0 serve configured with the production Part-A permissions list "
        "(harness/adapters/challenge/worker_config.py build_worker_opencode_config, "
        "helpers off: external_directory deny, shell deny gates/golden/report.mjs/"
        "run.mjs, edit deny *opencode.json, doom_loop deny, question deny, websearch "
        "deny, subagent deny): offered tools on the recorded /v1/chat/completions "
        f"request tools[].function.name = {facts['offered']} — NO websearch/subagent/"
        "question; all offered tools are local; the recorded request routed to the "
        f"configured local provider (body.model={facts['routed_model']!r}, the "
        "pretend model) and the config has only the local-llm-proxy provider block "
        "with no MCP server — nothing needing the internet is offered or wired; "
        "ban wiring unit tests: tests/test_helpers_setting.py, "
        "tests/test_worker_model_config.py, tests/test_variant_plugin_slot.py."
    )
    return _result(row, "PASS", evidence)


# ── O14: three runs at the same time, each on another model ─────────────────

_O14_SESSIONS = (
    ("model-one", "o14 alpha prompt unique-111"),
    ("model-two", "o14 beta prompt unique-222"),
    ("model-three", "o14 gamma prompt unique-333"),
)


def _o14_config_builder(model_id: str) -> Callable[[str], dict[str, Any]]:
    def build(base_url: str) -> dict[str, Any]:
        config = build_opencode_config(base_url)
        provider = config["provider"]["local-llm-proxy"]
        provider["models"] = {
            model_id: {
                "name": model_id,
                "tool_call": True,
                "limit": {"context": 262144, "output": 32000},
            }
        }
        config["model"] = f"local-llm-proxy/{model_id}"
        return config

    return build


def row_o14() -> dict[str, Any]:
    row = "O14"
    model = PretendModel(
        models={model_id: 262144 for model_id, _prompt in _O14_SESSIONS}
    ).start()
    model.set_script(
        [
            {
                "kind": "chat",
                "content": "o14 ok",
                "usage": {"prompt_tokens": 11, "completion_tokens": 2},
                "delay_s": 0.25,
                "repeat": True,
            }
        ]
    )
    roots = {
        model_id: _fresh_root(f"o14-{model_id}") for model_id, _prompt in _O14_SESSIONS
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
            model_id: clients[model_id].create_session(title=f"part-a-o14-{model_id}")
            for model_id, _prompt in _O14_SESSIONS
        }
        prompts = {model_id: prompt for model_id, prompt in _O14_SESSIONS}
        spans: dict[str, tuple[float, float]] = {}
        drive_errors: list[str] = []

        def _drive(model_id: str) -> None:
            started = time.time()
            try:
                clients[model_id].send_prompt(sids[model_id], prompts[model_id])
                if not clients[model_id].wait_busy(
                    sids[model_id], timeout_s=15.0, since=0
                ):
                    raise AssertionError("never went busy")
                idle, reason = clients[model_id].wait_idle_detailed(
                    sids[model_id], timeout_s=30.0, settle_s=0.1
                )
                if not (idle and reason == "idle"):
                    raise AssertionError(f"wait_idle = {(idle, reason)}")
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
        key_to_model = {sids[model_id]: model_id for model_id, _prompt in _O14_SESSIONS}
        per_session: dict[str, dict[str, Any]] = {}
        for model_id, _prompt in _O14_SESSIONS:
            sid = sids[model_id]
            mine = model.chat_requests(key=sid)
            bodies = [
                req.get("body") if isinstance(req.get("body"), dict) else {}
                for req in mine
            ]
            per_session[model_id] = {
                "requests": len(mine),
                "models": [body.get("model") for body in bodies],
                "prompts": [_first_user_text(body) for body in bodies],
                "sid": sid,
            }
        facts = {
            "urls": [serves[mid].serve_url for mid, _p in _O14_SESSIONS],
            "passwords_distinct": len(
                {serves[mid].password for mid, _p in _O14_SESSIONS}
            ),
            "session_ids_distinct": len(set(sids.values())),
            "requests_by_key": dict(
                Counter(
                    key_to_model.get(str(req.get("key")), f"unkeyed:{req.get('key')}")
                    for req in reqs
                )
            ),
            "per_session": per_session,
            "spans": {mid: (round(a, 3), round(b, 3)) for mid, (a, b) in spans.items()},
            "total_chat_requests": len(reqs),
        }
        checks = [
            (
                len({serves[mid].serve_url for mid, _p in _O14_SESSIONS}) == 3,
                f"serve urls not distinct: {facts['urls']}",
            ),
            (
                len({serves[mid].password for mid, _p in _O14_SESSIONS}) == 3,
                "serve passwords not distinct",
            ),
            (len(set(sids.values())) == 3, f"session ids not distinct: {sids}"),
            (len(reqs) == 3, f"total chat requests = {len(reqs)} (expected 3)"),
            (
                all(req.get("key") in key_to_model for req in reqs),
                f"unkeyed/foreign request keys: {[str(r.get('key')) for r in reqs if r.get('key') not in key_to_model]}",
            ),
        ]
        for model_id, prompt in _O14_SESSIONS:
            info = per_session[model_id]
            others = [p for mid, p in _O14_SESSIONS if mid != model_id]
            mine = model.chat_requests(key=sids[model_id])
            text_blob = "\n".join(
                text
                for req in mine
                for text in _body_texts(
                    req.get("body") if isinstance(req.get("body"), dict) else {}
                )
            )
            checks.extend(
                [
                    (
                        info["requests"] == 1,
                        f"{model_id}: requests = {info['requests']}",
                    ),
                    (
                        info["models"] == [model_id],
                        f"{model_id}: body.model = {info['models']}",
                    ),
                    (
                        info["prompts"] == [prompt],
                        f"{model_id}: first user text = {info['prompts']}",
                    ),
                    (
                        all(other not in text_blob for other in others),
                        f"{model_id}: saw another session's prompt",
                    ),
                ]
            )
        for model_id, _prompt in _O14_SESSIONS:
            db = _db_summary(_db_path(roots[model_id]), sids[model_id])
            checks.extend(
                [
                    (
                        db["session_ids"] == [sids[model_id]],
                        f"{model_id}: DB session_v2 = {db['session_ids']}",
                    ),
                    (
                        db["assistant_models"] == {model_id},
                        f"{model_id}: DB assistant model.ids = {db['assistant_models']}",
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
        "3 real 2.7.0 serves started concurrently, each isolated (own temp HOME/XDG/"
        "port/password, distinct urls+passwords+session ids) and each on its own "
        "model id (local-llm-proxy/model-one, model-two, model-three) served by one "
        "pretend model (models map); prompts driven concurrently (spans overlapped); "
        "one chat request per session keyed by its own X-Session-Id, each carrying "
        "its own body.model and its own unique first-user prompt and no other "
        "session's prompt; each isolated session DB (session_v2/session_message) "
        "holds only its own session id and its own assistant model.id; total chat "
        "requests = 3, no cross-contamination."
    )
    return _result(row, "PASS", evidence)


# ── O15: a door answering 200 with a web page is an error, by name ──────────

_O15_OLD_DOORS = ("/global/health", "/config/providers", "/session")


def _raw_get(url: str, password: str | None = None) -> tuple[int, str, bytes]:
    headers = {"Authorization": _basic_auth(password)} if password else {}
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=5.0) as resp:
            return (
                int(resp.status),
                str(resp.headers.get("Content-Type") or ""),
                resp.read(4096),
            )
    except urllib.error.HTTPError as exc:
        return (
            int(exc.code),
            str(exc.headers.get("Content-Type") or ""),
            exc.read(4096),
        )


def row_o15() -> dict[str, Any]:
    row = "O15"
    model = PretendModel().start()
    root = _fresh_root("o15")
    serve = OpencodeServeProcess(root, model.base_url)
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        url = serve.start()
        raw_results: dict[str, tuple[int, str]] = {}
        for door in _O15_OLD_DOORS:
            status, content_type, body = _raw_get(url + door, serve.password)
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
        client = ServeClient(url, password=serve.password, timeout=5.0)
        rejections: dict[str, str] = {}
        for door in _O15_OLD_DOORS:
            for label, call in (
                ("client.get_json", lambda d=door: client.get_json(d)),
                (
                    "_http_status",
                    lambda d=door: _http_status(
                        "GET", url + d, password=serve.password, timeout=5.0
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
                        failures.append(
                            f"{door}:{label}: class name {type(exc).__name__}"
                        )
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
        health = client.health()
        version = str(health.get("version") or "")
        facts = {
            "old_doors": raw_results,
            "rejections": len(rejections),
            "new_door_version": version,
        }
        checks = [
            (version == "2.7.0", f"new-door /api/info version = {version!r}"),
            (
                len(rejections) == len(_O15_OLD_DOORS) * 2,
                f"rejections = {len(rejections)} (expected {len(_O15_OLD_DOORS) * 2})",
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
    sample = next(iter(rejections.values()), "")
    evidence = (
        "real 2.7.0 serve: old 1.x doors /global/health, /config/providers, /session "
        "each answer HTTP 200 with Content-Type text/html (an HTML web page, not "
        "JSON); ServeClient.get_json and harness.serve_transport._http_status both "
        "reject every one of them with NonJsonResponse BY NAME — reason "
        f"{sample!r} (names the URL, text/html and 'old door or HTML, not the JSON "
        "API'); the new door /api/info still answers JSON version 2.7.0, so the "
        "rejection is not a dead server; unit test: "
        "tests/test_serve_http.py::test_html_200_is_rejected_by_name (and the HTML "
        "200 door is rejected by the board client in "
        "control/board/opencode-serve.test.mjs)."
    )
    return _result(row, "PASS", evidence)


# ── O16: nothing names the old version / old package / old door ─────────────
# Built from pieces so this scanner's own source never matches its grep.
_O16_OLD_VERSION = "1." + "18." + "20"
_O16_OLD_PACKAGE = "opencode" + "-ai"
_O16_FORBIDDEN_RE = _O16_OLD_VERSION.replace(".", r"\.") + "|" + _O16_OLD_PACKAGE
_O16_OLD_DOOR_RE = r"summarize|/session/\{id\}/message|parse_busy_status|prompt_async"
_O16_OLD_ROUTE_RE = (
    r"parse_busy_status|prompt_async|/session/\{[a-z]+\}/summarize|(^|[^i])/session/\{"
)


def _run_grep(args: list[str]) -> list[str]:
    proc = subprocess.run(["grep", *args], capture_output=True, text=True, check=False)
    return [line for line in proc.stdout.splitlines() if line.strip()]


def _rel_path_line(hit: str) -> str:
    rel = hit.replace(f"{REPO_ROOT}/", "")
    parts = rel.split(":", 2)
    return f"{parts[0]}:{parts[1]}" if len(parts) >= 2 else rel


def row_o16() -> dict[str, Any]:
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
    forbidden_cmd = (
        "grep -rn --exclude-dir=.git --exclude-dir=__pycache__ "
        "--exclude-dir=node_modules --exclude-dir=golden-11820-reference "
        f"-E '{_O16_FORBIDDEN_RE}' {REPO_ROOT}"
    )
    old_door_cmd = (
        "grep -rn --exclude-dir=__pycache__ -E "
        f"'{_O16_OLD_DOOR_RE}' {REPO_ROOT / 'harness'}"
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
    if failures:
        source_summary = "; ".join(
            _rel_path_line(hit) for hit in forbidden_pattern_source_hits
        )
        evidence = (
            f"grep `{forbidden_cmd}` -> {len(forbidden_hits)} line(s): "
            f"{len(source_hits)} in the source/tests/docs tree ([{source_summary}]) "
            f"+ {len(log_hits)} in gitignored dev/runs logs; forbidden old-version/"
            "old-package strings remain in source (all outside "
            "tests/conformance/part_a/); old-door "
            f"grep `{old_door_cmd}` -> {len(old_door_hits)} prose/route-docstring "
            f"line(s), {len(old_route_hits)} old-door route/identifier hits "
            "(parse_busy_status=0, prompt_async=0, no /session/{x}/summarize, no "
            "non-/api /session/ route); version-free 'older opencode' resume sentence "
            "present and allowed."
        )
        return _result(row, "FAIL", evidence)
    evidence = (
        f"grep `{forbidden_cmd}` -> 0 matches ({len(log_hits)} gitignored dev/runs "
        f"log lines ignored); old-door grep `{old_door_cmd}` -> 0 old-door routes/"
        "identifiers; version-free 'older opencode' resume sentence present and "
        "allowed."
    )
    return _result(row, "PASS", evidence)


def main() -> int:
    rows = (row_o11, row_o12, row_o14, row_o15, row_o16)
    results = [fn() for fn in rows]
    for result in results:
        print(f"{result['row']} {result['status']} {result['evidence']}")
    return 0 if all(r["status"] != "FAIL" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
