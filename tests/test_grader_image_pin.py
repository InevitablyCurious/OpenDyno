"""The grader-image pin: ONE look per run, latched; a stale instrument aborts.

`ChallengeRunner._assert_grader_image_current_once` is the run-start gate that
refuses a grader image built from a different gate suite than the source on
disk. One cell grades many times and the image cannot change mid-run, so the
answer is taken once and latched: a later look would be a second answer to a
question already answered.

These tests drive the method directly on a bare instance — never
`_run_cell_impl` — and patch only the two digest symbols, so no docker call and
no tree mutation happens.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from harness import grader_image
from harness.adapters.challenge import ChallengeRunner

REPO_ROOT = Path(__file__).resolve().parents[1]


def _bare_runner() -> ChallengeRunner:
    """A runner carrying only the attributes the pin reads — no cell, no docker.

    `object.__new__` skips the constructor (which resolves dirs, prices and env)
    because the pin reads exactly three attributes: the latch, the optional
    gates overlay, and the repo root the Dockerfile hangs off.
    """
    runner = object.__new__(ChallengeRunner)
    runner._grader_image_currency = None
    runner.grader_gates_dir = None
    runner._repo_root = REPO_ROOT
    return runner


def _patch_digests(
    monkeypatch: pytest.MonkeyPatch,
    *,
    baked: str | None,
    live: str,
    image_calls: list[str],
    source_calls: list[tuple[Path, Path]],
) -> None:
    def _image_digest(image: str) -> str | None:
        image_calls.append(image)
        return baked

    def _source_digest(gates_dir: Path, dockerfile: Path) -> str:
        source_calls.append((gates_dir, dockerfile))
        return live

    monkeypatch.setattr(grader_image, "image_digest", _image_digest)
    monkeypatch.setattr(grader_image, "source_digest", _source_digest)


def test_the_pin_consults_the_image_exactly_once_per_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second call must not ask docker again — the latch answers it."""
    runner = _bare_runner()
    image_calls: list[str] = []
    source_calls: list[tuple[Path, Path]] = []
    _patch_digests(
        monkeypatch,
        baked="sha256:baked",
        live="sha256:baked",
        image_calls=image_calls,
        source_calls=source_calls,
    )

    runner._assert_grader_image_current_once()
    runner._assert_grader_image_current_once()

    assert image_calls == [grader_image.IMAGE]
    assert len(source_calls) == 1
    assert runner._grader_image_currency is True


def test_a_run_that_started_current_keeps_grading_the_image_it_started_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The latch holds True: flipping the image currency later cannot abort a grade.

    The run-start check passed on the image this cell began grading with. A
    different digest observed after that is not a fact about THIS run (the image
    cannot change mid-run), so the later "grade" keeps grading and does not
    raise.
    """
    runner = _bare_runner()
    image_calls: list[str] = []
    source_calls: list[tuple[Path, Path]] = []
    _patch_digests(
        monkeypatch,
        baked="sha256:at-start",
        live="sha256:at-start",
        image_calls=image_calls,
        source_calls=source_calls,
    )
    runner._assert_grader_image_current_once()
    assert runner._grader_image_currency is True

    # The image now looks stale — but the pin already answered.
    _patch_digests(
        monkeypatch,
        baked="sha256:changed-since",
        live="sha256:at-start",
        image_calls=image_calls,
        source_calls=source_calls,
    )
    runner._assert_grader_image_current_once()  # must NOT raise

    assert runner._grader_image_currency is True
    assert image_calls == [grader_image.IMAGE], "the latch was bypassed"


def test_a_stale_image_at_run_start_aborts_loudly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stale instrument is refused, naming both digests and the rebuild command."""
    runner = _bare_runner()
    image_calls: list[str] = []
    source_calls: list[tuple[Path, Path]] = []
    _patch_digests(
        monkeypatch,
        baked="sha256:baked-different",
        live="sha256:live-source",
        image_calls=image_calls,
        source_calls=source_calls,
    )

    with pytest.raises(RuntimeError) as excinfo:
        runner._assert_grader_image_current_once()

    message = str(excinfo.value)
    assert "sha256:baked-different" in message
    assert "sha256:live-source" in message
    assert "python3 scripts/rebuild_grader_image.py" in message
    assert runner._grader_image_currency is False
