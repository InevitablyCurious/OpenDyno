"""The helpers setting ``BENCH_HELPERS``: parse, resolve, and thread.

Mirrors the compaction setting's tests: the reader accepts off, 1-8 and unlimited and
refuses anything else, process env wins over .env which wins over off, the worker config
switch keeps every other permission ban, the cell fingerprint records it only
when on, and the control-plane resolver emits the one JSON object.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from harness.adapters.challenge import build_worker_opencode_config
from harness.cumulative.run_artifacts import RunManifest
from harness.helpers_setting import (
    HELPERS_ENV,
    UNLIMITED,
    HelpersSetting,
    parse_helpers_setting,
    resolve_helpers_setting,
)

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "bench_helpers_setting.py"
LOCAL_MODEL = "local-llm-proxy/qwen3.6-35b-a3b-bench"


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location("bench_helpers_setting", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_reader(
    *, helpers: str, model: str = "", harness: str = "opencode"
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["BENCH_HELPERS"] = helpers
    env["BENCH_COMPACT_ABOVE"] = "off"
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--json",
            "--model",
            model,
            *(["--harness", harness] if harness != "opencode" else []),
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


# ── parse_helpers_setting ───────────────────────────────────────────────────


def test_parse_off_is_none() -> None:
    assert parse_helpers_setting("off") is None


@pytest.mark.parametrize("value", [str(n) for n in range(1, 9)])
def test_parse_accepts_whole_numbers_one_to_eight(value: str) -> None:
    assert parse_helpers_setting(value) == int(value)


def test_parse_unlimited_is_a_value_of_its_own() -> None:
    assert parse_helpers_setting("unlimited") == UNLIMITED


@pytest.mark.parametrize(
    "value", ["", "0", "9", "on", "%", "3.0", "+3", "true", "ten", "inf", "none"]
)
def test_parse_refuses_anything_else_naming_the_value(value: str) -> None:
    with pytest.raises(ValueError) as excinfo:
        parse_helpers_setting(value)
    assert str(excinfo.value) == (
        f"BENCH_HELPERS={value} is not allowed — 'off', a whole number 1–8, or 'unlimited'"
    )


def test_parse_refuses_a_non_string() -> None:
    with pytest.raises(ValueError):
        parse_helpers_setting(3)  # type: ignore[arg-type]


# ── resolve_helpers_setting ─────────────────────────────────────────────────


def test_resolve_default_is_off(tmp_path: Path) -> None:
    setting = resolve_helpers_setting(env={}, dotenv_path=tmp_path / "absent.env")
    assert setting == HelpersSetting(None, "default")


def test_resolve_reads_dotenv_when_env_unset(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("BENCH_HELPERS=3\n", encoding="utf-8")
    assert resolve_helpers_setting(env={}, dotenv_path=dotenv) == HelpersSetting(
        3, ".env"
    )


def test_resolve_env_wins_over_dotenv(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("BENCH_HELPERS=3\n", encoding="utf-8")
    setting = resolve_helpers_setting(env={HELPERS_ENV: "off"}, dotenv_path=dotenv)
    assert setting == HelpersSetting(None, "environment")


def test_resolve_invalid_env_raises_not_falls_back(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        resolve_helpers_setting(env={HELPERS_ENV: "9"}, dotenv_path=tmp_path / "x")


def test_resolve_invalid_dotenv_raises(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("BENCH_HELPERS=\n", encoding="utf-8")
    with pytest.raises(ValueError):
        resolve_helpers_setting(env={}, dotenv_path=dotenv)


# ── worker config switch ────────────────────────────────────────────────────


def _worker_config(**kwargs: object) -> dict[str, Any]:
    fields: dict[str, object] = {
        "model": LOCAL_MODEL,
        "reasoning_effort": None,
        "model_base_url": None,
        "gates_dir": "/grader",
        "golden_dir": "/golden",
        "session_id": "ses_lead",
    }
    fields.update(kwargs)
    return build_worker_opencode_config(**fields)  # type: ignore[arg-type]


def _rule(config: dict[str, Any], action: str, resource: str = "*") -> dict[str, Any]:
    matches = [
        rule
        for rule in config["permissions"]
        if rule["action"] == action and rule["resource"] == resource
    ]
    assert matches, f"no permission rule for {action!r}/{resource!r}"
    return matches[0]


def test_helpers_off_denies_subagent_with_no_session_header() -> None:
    config = _worker_config()
    assert _rule(config, "subagent")["effect"] == "deny"
    assert "subagent_depth" not in config
    model_block = config["providers"]["local-llm-proxy"]["models"][
        "qwen3.6-35b-a3b-bench"
    ]
    # 2.7.0 sends its own per-session x-session-id; the config carries no
    # fixed X-Session-Id header (helpers off or on).
    assert "headers" not in model_block


@pytest.mark.parametrize("helpers", [3, UNLIMITED])
def test_helpers_on_asks_subagent_with_no_depth_cap_and_no_session_header(
    helpers: int | str,
) -> None:
    config = _worker_config(helpers=helpers)
    # helpers on = subagent asks (opencode's permission queue) so the live
    # helper gate admits at most BENCH_HELPERS at once; "allow" would start
    # them all.
    assert _rule(config, "subagent")["effect"] == "ask"
    # Helpers may start helpers: no subagent_depth cap — HelperGate counts
    # helpers at every level and is the concurrency authority.
    assert "subagent_depth" not in config
    model_block = config["providers"]["local-llm-proxy"]["models"][
        "qwen3.6-35b-a3b-bench"
    ]
    assert "headers" not in model_block
    # No agent gets a model of its own: a helper uses the model its setup gives
    # it, defaulting to the lead's.
    assert "agent" not in config
    assert "agents" not in config
    # The background helpers variables must never be set while helpers are on.
    dumped = json.dumps(config)
    assert "OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS" not in dumped
    assert "OPENCODE_EXPERIMENTAL" not in dumped


def test_helpers_on_keeps_every_other_permission_ban() -> None:
    off = _worker_config()["permissions"]
    on = _worker_config(helpers=2)["permissions"]
    off_other = [rule for rule in off if rule["action"] != "subagent"]
    on_other = [rule for rule in on if rule["action"] != "subagent"]
    assert on_other == off_other
    denies = {
        (rule["action"], rule["resource"]) for rule in on if rule["effect"] == "deny"
    }
    assert {
        ("external_directory", "*"),
        ("shell", "*/grader*"),
        ("shell", "*/golden*"),
        ("shell", "*report.mjs*"),
        ("shell", "*run.mjs*"),
        ("edit", "*opencode.json"),
        ("doom_loop", "*"),
        ("question", "*"),
        ("websearch", "*"),
    } <= denies
    assert {"action": "*", "resource": "*", "effect": "allow"} in on


# ── RunManifest ─────────────────────────────────────────────────────────────


def test_manifest_defaults_helpers_to_off_and_round_trips() -> None:
    manifest = RunManifest(run_id="run-1")
    assert manifest.helpers == "off"
    assert manifest.to_dict()["helpers"] == "off"
    assert RunManifest.from_dict({}).helpers == "off"

    on = replace(manifest, helpers="3")
    decoded = RunManifest.from_dict(on.to_dict())
    assert decoded.helpers == "3"


# ── bench_helpers_setting.py control-plane resolver ─────────────────────────


def test_reader_json_reports_helpers_setting_and_statement() -> None:
    proc = _run_reader(helpers="3")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert set(data) == {
        "ok",
        "off",
        "value",
        "source",
        "harness",
        "blocked",
        "refusals",
        "warnings",
    }
    assert data["ok"] is True
    assert data["off"] is False
    assert data["value"] == 3
    assert data["source"] == "environment"
    assert data["harness"]["helpers"] == "detached"
    assert data["harness"]["helpers_at_once"] is None
    assert data["harness"]["helper_context"] == "live"
    assert data["harness"]["helper_view"] == "screen"
    assert data["blocked"] is False
    assert data["refusals"] == []
    assert data["warnings"] == []


def test_reader_json_says_unlimited_in_words() -> None:
    proc = _run_reader(helpers="unlimited")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert (data["ok"], data["off"], data["value"]) == (True, False, "unlimited")
    assert data["blocked"] is False


def test_reader_json_off_is_not_blocked() -> None:
    proc = _run_reader(helpers="off")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["ok"] is True
    assert data["off"] is True
    assert data["value"] is None
    assert data["blocked"] is False


def test_reader_json_reports_pi_helpers_statement() -> None:
    proc = _run_reader(helpers="3", harness="pi")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["harness"]["name"] == "pi"
    assert data["harness"]["helpers"] == "joined"
    assert data["harness"]["helpers_at_once"] == 3
    assert data["harness"]["helper_view"] == "none"
    assert data["harness"]["helper_kind"] == "lead-waits"
    assert data["blocked"] is False


def test_reader_json_unlimited_on_pi_is_not_blocked() -> None:
    # The default for a setup with helpers is "unlimited"; against Pi's numeric
    # cap this used to raise TypeError instead of reporting a verdict.
    proc = _run_reader(helpers="unlimited", harness="pi")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert (data["ok"], data["off"], data["value"]) == (True, False, "unlimited")
    assert data["harness"]["helpers_at_once"] == 3
    assert data["blocked"] is False
    assert [r["item"] for r in data["refusals"]] == []


def test_reader_json_invalid_setting_exits_one() -> None:
    proc = _run_reader(helpers="9")
    assert proc.returncode == 1
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data == {
        "ok": False,
        "reason": "BENCH_HELPERS=9 is not allowed — 'off', a whole number 1–8, or 'unlimited'",
    }


def test_reader_capability_fields_refuse_a_harness_with_no_helpers() -> None:
    module = _load_script()
    stmt = replace(
        module._harness_statement(""),
        helpers="none",
        helper_context="none",
        helper_view="none",
    )
    fields = module._capability_fields(stmt, pct=None, size=None, helpers=1)
    assert fields["blocked"] is True
    assert [r["item"] for r in fields["refusals"]] == ["helpers"]
    assert fields["refusals"][0]["message"] == (
        "this harness has no helpers — set BENCH_HELPERS=off to run it"
    )


# ── a setup that brings helpers ──────────────────────────────────────────────


def test_a_setup_with_helpers_has_no_limit_and_cant_do_without(tmp_path: Path) -> None:
    nothing = tmp_path / "absent.env"

    def of(env: dict[str, str]) -> HelpersSetting:
        return resolve_helpers_setting(
            env=env, dotenv_path=nothing, setup_has_helpers=True
        )

    assert of({}) == HelpersSetting(UNLIMITED, "default")
    assert of({HELPERS_ENV: "5"}) == HelpersSetting(5, "environment")
    assert of({HELPERS_ENV: "unlimited"}) == HelpersSetting(UNLIMITED, "environment")
    with pytest.raises(ValueError, match="this setup has helpers"):
        of({HELPERS_ENV: "off"})
    with pytest.raises(ValueError, match="BENCH_HELPERS=9 is not allowed"):
        of({HELPERS_ENV: "9"})


def test_the_reader_says_the_same_to_the_control_plane(tmp_path: Path) -> None:
    env = {**os.environ, "BENCH_DOTENV": str(tmp_path / "absent.env")}
    env.pop(HELPERS_ENV, None)
    argv = [sys.executable, str(SCRIPT), "--json", "--setup-has-helpers"]
    said = subprocess.run(argv, cwd=REPO, env=env, capture_output=True, text=True)
    assert json.loads(said.stdout.strip().splitlines()[-1])["value"] == UNLIMITED
    env[HELPERS_ENV] = "off"
    said = subprocess.run(argv, cwd=REPO, env=env, capture_output=True, text=True)
    answer = json.loads(said.stdout.strip().splitlines()[-1])
    assert answer["ok"] is False and "this setup has helpers" in answer["reason"]
