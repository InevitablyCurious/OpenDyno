"""The compaction reader's ``--json`` also reports the harness statement + verdict.

The control plane never re-implements ``BENCH_COMPACT_ABOVE`` or the capability
rule: it parses this one object and renders/refuses from it. These tests pin the
harness block and the refusal/warning wiring on the reader itself.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from harness.harness_contract import SELF_UNREPORTED, HarnessStatement
from harness.harness_versions import OPENCODE_VERSION
from tests._model_card import make_card

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "bench_compact_setting.py"
MODEL = "local-llm-proxy/model"
CONTEXT = 262_144
OUTPUT = 32_768
# opencode 2.7.0 compacts by itself at 85% of the context window.
SELF_LINE = math.ceil(CONTEXT * 0.85)


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location("bench_compact_setting", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_reader(
    *, compact: str, card: bool = True, harness: str = "opencode"
) -> dict[str, Any]:
    chosen = make_card(MODEL, context=CONTEXT, output=OUTPUT)
    env = os.environ.copy()
    env["BENCH_COMPACT_ABOVE"] = compact
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--json",
            *(["--model-card", "-"] if card else []),
            *(["--harness", harness] if harness != "opencode" else []),
        ],
        cwd=REPO,
        env=env,
        input=json.dumps(chosen.to_dict()),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_healthy_opencode_statement_is_not_blocked() -> None:
    data = _run_reader(compact="70")
    assert data["ok"] is True
    assert data["off"] is False
    assert data["pct"] == 70
    assert data["size"] == CONTEXT
    assert data["harness"] == {
        "name": "opencode",
        "version": OPENCODE_VERSION,
        "reports_size": True,
        "can_compact": True,
        "self_compaction": "reported",
        "self_compacts_at": SELF_LINE,
        "helpers": "detached",
        "helpers_at_once": None,
        "helper_context": "live",
        "helper_view": "screen",
        "helper_kind": "background",
        "helper_levels": 2,
        "allowed_models": ["local-llm-proxy/model"],
        "screen": "screen",
        "stop_one_helper": True,
        "helper_admission": "gate",
        "background_job_accounting": True,
        "session_export": "database",
        "event_stream": True,
        "usage_reporting": "reported",
    }
    assert data["blocked"] is False
    assert data["refusals"] == []
    assert data["warnings"] == []


def test_line_at_or_above_the_harness_self_line_is_refused() -> None:
    data = _run_reader(compact="88")
    assert data["blocked"] is True
    assert data["warnings"] == []
    assert [r["item"] for r in data["refusals"]] == ["self_compacts_at"]
    message = data["refusals"][0]["message"]
    assert "88% of 262144" in message
    assert f"{SELF_LINE:,}" in message


def test_rule_off_still_returns_harness_and_no_refusals() -> None:
    data = _run_reader(compact="off")
    assert data["ok"] is True
    assert data["off"] is True
    assert data["pct"] is None
    assert data["harness"]["name"] == "opencode"
    assert data["blocked"] is False
    assert data["refusals"] == []
    assert data["warnings"] == []


def test_before_a_model_is_chosen_the_harness_block_is_there_all_the_same() -> None:
    data = _run_reader(compact="off", card=False)
    assert data["ok"] is True
    assert data["size"] is None
    assert data["harness"]["name"] == "opencode"
    assert data["harness"]["self_compacts_at"] is None
    assert data["blocked"] is False


def test_pi_statement_is_joined_and_not_blocked() -> None:
    data = _run_reader(compact="off", harness="pi")
    assert data["ok"] is True
    assert data["harness"] == {
        "name": "pi",
        "version": "1.12.0",
        "reports_size": True,
        "can_compact": True,
        "self_compaction": "unreported",
        "self_compacts_at": None,
        "helpers": "joined",
        "helpers_at_once": 3,
        "helper_context": "live",
        "helper_view": "none",
        "helper_kind": "lead-waits",
        "helper_levels": 1,
        "allowed_models": ["local-llm-proxy/model"],
        "screen": "none",
        "stop_one_helper": False,
        "helper_admission": "internal",
        "background_job_accounting": False,
        "session_export": "jsonl",
        "event_stream": True,
        "usage_reporting": "partial",
    }


def test_rule_off_with_unreported_self_compaction_warns_through_the_reader() -> None:
    module = _load_script()
    stmt = HarnessStatement(
        name="opencode",
        version=OPENCODE_VERSION,
        reports_size=True,
        can_compact=True,
        self_compaction=SELF_UNREPORTED,
        self_compacts_at=None,
    )
    fields = module._capability_fields(stmt, pct=None, size=CONTEXT)
    assert fields["blocked"] is False
    assert fields["refusals"] == []
    assert [w["item"] for w in fields["warnings"]] == ["self_compactions"]
    assert (
        'the "two self-compactions before one grade" stop can\'t work'
        in fields["warnings"][0]["message"]
    )
    assert fields["harness"]["self_compaction"] == "unreported"
