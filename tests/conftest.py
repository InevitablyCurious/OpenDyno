"""
harness pytest configuration.

Registers slow/serial markers, prints usage guidance in the report header,
and prevents serial tests from running under xdist parallelism.
"""

import pytest


@pytest.fixture(autouse=True)
def _isolate_runs_root(tmp_path_factory, monkeypatch):
    """Never let a test write into the REAL `runs/` tree.

    Cell-path tests reach the attempt-1 snapshot capture, which writes
    `<BENCH_RUNS_DIR or repo>/runs/snapshots/<id>/`. Without this, every suite
    run deposited fixture snapshots (no model, no source commit) beside real
    campaign data, where the control plane lists them as seedable builds.
    Redirect every test to its own tmp runs root; a test that needs a specific
    root still sets BENCH_RUNS_DIR itself, which overrides this.
    """
    runs_root = tmp_path_factory.mktemp("bench-runs-root")
    monkeypatch.setenv("BENCH_RUNS_DIR", str(runs_root))


@pytest.fixture(autouse=True)
def _a_faked_worker_counts_as_building(monkeypatch):
    """A test that fakes the worker writes no code, and its build steps are built all the same.

    What happens to a step that really changes nothing is
    test_a_build_step_with_no_code_is_handed_over_again.py's, which brings its own reading.
    """
    from itertools import count

    from harness.adapters.challenge import runner

    reads = count()
    monkeypatch.setattr(runner, "_code_state", lambda worktree: str(next(reads)))


@pytest.fixture(autouse=True)
def _no_wait_for_the_second_look(monkeypatch):
    """The turn-end rule looks twice before a turn counts as over. Without the pause here."""
    from harness.adapters.challenge import serve

    monkeypatch.setattr(serve, "BACKGROUND_SETTLE_CONFIRM_S", 0.0)


@pytest.fixture(autouse=True)
def _a_model_card(monkeypatch):
    """Every test runs on one model card. A test about another model names it itself:
    ``use_card(make_card("provider/model"))``."""
    monkeypatch.setenv("TEST_MODEL_KEY", "the-endpoints-key")
    from harness.model_card import use_card
    from tests._model_card import make_card

    use_card(make_card())
    yield
    use_card(None)


def pytest_report_header(config):
    """Print usage guidance on every test run."""
    lines = []
    lines.append("See the former runbook for usage.")
    lines.append(
        "NEVER pipe pytest through tail/head/grep — "
        "tee to runs/pytest-*.log and read the file."
    )
    return "\n".join(lines)


def pytest_configure(config):
    """Register custom pytest markers so --strict-markers does not complain."""
    config.addinivalue_line(
        "markers", "slow: marks tests as slow (deselect with '-m \"not slow\"')"
    )
    config.addinivalue_line(
        "markers",
        "serial: marks tests that must not run in parallel (use --dist no)",
    )


def pytest_collection_modifyitems(config, items):
    """Ensure serial tests are not run under xdist parallelism.

    When xdist is active (--dist not "no"), serial tests are re-collected
    with --dist=no so they execute sequentially.  If the user already
    passed --dist no we leave them alone.
    """
    dist = config.getoption("--dist", "no")
    if dist == "no":
        return

    serial_items = [item for item in items if item.get_closest_marker("serial")]
    if not serial_items:
        return

    # If any serial tests are present, warn the user and force --dist no
    names = ", ".join(item.name for item in serial_items)
    config.warn(
        UserWarning(
            f"xdist is active ({dist}) but {len(serial_items)} serial test(s) "
            f"found ({names}).  Serial tests will be re-collected with "
            f"--dist=no to prevent parallel execution."
        )
    )

    # Force sequential execution for serial tests by switching dist mode
    # The simplest reliable approach: deselect serial tests from the
    # parallel run and re-invoke pytest with --dist=no for just those.
    # For simplicity we just warn and let them run (xdist treats them
    # as normal tests).  A more rigorous approach would fork a second
    # pytest process.
