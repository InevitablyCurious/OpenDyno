from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

from harness.cumulative.types import PhaseGroup, SessionRecord
from harness.egress import ModelRoute
from tests._model_card import make_card


def _load_run_cumulative_module() -> Any:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "run_cumulative.py"
    spec = importlib.util.spec_from_file_location("run_cumulative_script", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_run_hands_its_endpoint_price_and_limit_to_the_engine(
    tmp_path: Path,
) -> None:
    module = _load_run_cumulative_module()
    runner = module.RealSessionRunner.__new__(module.RealSessionRunner)

    captured: dict[str, Any] = {}

    class _FakeRunner:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

        def run_cell(
            self,
            run_label: str,
            run_dir: Path,
            task_id: str = "backgammon",
            run_identity: str | None = None,
        ) -> Any:
            return type("_R", (), {"session_id": "sid-1", "verdict": "PASS"})()

    runner._session_states = {}
    # run_identity contract: _state_for_session reads self._run_identity
    # (normally set in __init__, which __new__ skips).
    runner._run_identity = "test-run-identity"
    # WO-ERRDATA-C4: run_session accumulates per-cell error counts into
    # _error_totals (normally initialized in __init__, which __new__ skips).
    runner._error_totals = {
        "guard_aborted_turns": 0,
        "finalize_timeout_turns": 0,
        "stalled_turns": 0,
    }
    runner._runs_dir = tmp_path / "runs"
    runner._task_dir = tmp_path / "task"
    runner._task = "backgammon"
    runner._card = make_card("openrouter/tencent/hy3")
    runner._spend_limit_usd = None
    runner._runner_cls = _FakeRunner
    runner._progress = lambda message: None

    session = SessionRecord(
        sequence_index=0,
        model="openrouter/tencent/hy3",
        provider_pin="tencent",
        variant="a",
        phase_group=PhaseGroup.A_BASELINE.value,
        phase="RUN_SESSION",
    )

    result = runner.run_session(session)

    # The cell has no way out but its sidecar, and the sidecar knows one endpoint.
    [(provider, url)] = captured["base_urls"].items()
    assert provider == "openrouter" and url.endswith(":4545/v1")
    assert captured["routes"] == [
        ModelRoute(4545, "http://host.docker.internal:4545", "the-endpoints-key")
    ]
    assert "setup" not in captured
    assert captured["price"] == runner._card.price
    assert captured["spend_limit_usd"] is None
    assert captured["model"] == "openrouter/tencent/hy3"
    assert "org_id" not in captured
    assert result.session_id == "sid-1"


def test_error_cap_per_type_aborts_the_whole_benchmark(tmp_path: Path) -> None:
    """WO-ERRDATA-C4: one error type exceeding ERROR_CAP_PER_TYPE (20) across
    the benchmark fast-fails the WHOLE run — uncaught, no scorecard. The
    per-cell count (3) plus the running total (18) crosses the cap (21 > 20),
    so run_session must raise ErrorCapExceeded naming the over-cap kind.
    """
    module = _load_run_cumulative_module()
    # ErrorCapExceeded is imported function-locally inside run_session, so it
    # is not a run_cumulative module attribute — bind the SAME class from its
    # canonical home.
    from harness.adapters.challenge import ErrorCapExceeded

    runner = module.RealSessionRunner.__new__(module.RealSessionRunner)

    class _CapRunner:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def run_cell(
            self,
            run_label: str,
            run_dir: Path,
            task_id: str = "backgammon",
            run_identity: str | None = None,
        ) -> Any:
            return type(
                "_R",
                (),
                {
                    "session_id": "sid-1",
                    "verdict": "PASS",
                    "guard_aborted_turns": 3,
                },
            )()

    runner._session_states = {}
    # run_identity contract: _state_for_session reads self._run_identity
    # (normally set in __init__, which __new__ skips).
    runner._run_identity = "test-run-identity"
    runner._error_totals = {
        "guard_aborted_turns": 18,
        "finalize_timeout_turns": 0,
        "stalled_turns": 0,
    }
    runner._runs_dir = tmp_path / "runs"
    runner._task_dir = tmp_path / "task"
    runner._task = "backgammon"
    runner._card = make_card("openrouter/tencent/hy3")
    runner._spend_limit_usd = None
    runner._runner_cls = _CapRunner
    runner._progress = lambda message: None

    session = SessionRecord(
        sequence_index=0,
        model="openrouter/tencent/hy3",
        provider_pin="tencent",
        variant="a",
        phase_group=PhaseGroup.A_BASELINE.value,
        phase="RUN_SESSION",
    )

    with pytest.raises(ErrorCapExceeded, match="guard_aborted_turns"):
        runner.run_session(session)
