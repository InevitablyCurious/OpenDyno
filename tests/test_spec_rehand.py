"""DECISION 3 (REVISED): A COMPACTION DOES NOT RE-HAND THE SPEC.

THE RULE (harness/adapters/challenge/runner.py, ``_run_cell_impl``). A build
step sends the phase header plus the spec so far — phases 1..K, never a later
one (``pack.build_step_message``) — because a phase is only honest if the model
holds everything it has been asked to build up to it.

A COMPACTION — the harness's own build summarize, or a live
``session.compacted`` observed during a drive — does NOT re-hand the spec. A
compacted model reads the problems in the message as its task, so the next
feedback message is the normal round's body: the told problems and nothing
else. Prepending the whole plan buried the only news in it under a wall of
spec.

A RESUMED phase is different. It opens a FRESH session with nothing in it, so
its first message still carries the phase header and the spec so far — the SAME
composer the build used (``pack.build_step_message``), so the plan has one
string and never a second paraphrase. That re-hand is pinned in
tests/test_resume_from_checkpoint.py, not here.

The "you didn't change any code" note is never sent either: it is self-evident
to the model. The unchanged-code predicate survives only to gate the regression
opener (tests/test_challenge_regression.py, tests/test_no_change_round.py).

WHAT THESE TESTS STATE, one rule each:

  (a) every build message carries the phase header and the labels of phases
      1..K and no later one, so the build-side hand-over is the plan so far;
  (b) one observed compaction during troubleshooting re-hands NOTHING: the
      next message is the ordinary complaint, and the one after it too;
  (c) that message is the complaint itself — the told problem is the body,
      never buried under a spec;
  (d) two compactions in one stretch still re-hand nothing;
  (e) the harness's OWN build compaction (``self.compact``) re-hands nothing
      either;
  (f) a BACKEND phase (``layer`` None) obeys the same rule.

No model runs: the serve drive, the gate oracle and Docker are the shared fakes
from tests/_serve_drive_fakes.py, tests/test_layered_sequence.py and
tests/test_challenge_budget_stop.py. The prompt pack is the CHALLENGE'S OWN —
nothing here scripts the plan.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from harness.adapters.challenge import ChallengeRunner, _OpencodeRunStats
from harness.prompt_pack import PromptPack
from tests._serve_drive_fakes import TASK_DIR
from tests.test_challenge_budget_stop import _stats
from tests.test_layered_sequence import (
    _L1_PROBLEM,
    _PASS,
    L1_CHECK,
    _cell_runner,
)

# The removed no-change note's exact text: asserted ABSENT, never emitted.
_NO_CHANGE_TEXT = "You didn't change any code since my last message."

# The real plan: 14 phases; phase 4 is "Board and side panel" — a piece phase
# graded by its checks with `layer: null`, the fourth graded phase.
L1_PHASE = 4


def _feedback_labels(count: int) -> list[str]:
    """The drive labels a piece-1 stretch takes.

    The attempt counter is the CELL's, not the phase's: the three backend phases
    are graded first now (each green on its first try here), so piece 1's rounds
    are ``feedback-4``, ``feedback-5``, … — one grade per phase before it.
    """
    return [f"feedback-{L1_PHASE + k}" for k in range(count)]


def _pack() -> PromptPack:
    """The challenge's own pack — the build's composer, read from disk."""
    return PromptPack(TASK_DIR / "prompts")


def _phase_names(pack: PromptPack) -> dict[int, str]:
    return {phase.index: phase.name for phase in pack.phases()}


def _all_phase_labels(pack: PromptPack) -> list[str]:
    """Every ``## Phase K: name`` label, in order (index K-1 is phase K's)."""
    return [f"## Phase {p.index}: {p.name}" for p in pack.phases()]


def _drive_layer_one(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    observed: list[int],
    fail_grades: int,
    compact: str = "off",
) -> tuple[Any, list[tuple[str, str]]]:
    """Drive the REAL plan until piece 1's grade goes green; return feedback.

    ``fail_grades`` is how many grades FAIL before one passes, so there are
    exactly that many feedback rounds. ``observed`` scripts, one entry per
    feedback drive, how many live compactions that round's drive reports —
    the only channel through which the model's compaction reaches the runner.

    ``compact`` is the runner's compaction MODE (``"off"`` /
    ``"after-build"`` / ``"every-idle"``). The one a test wants here is
    ``"after-build"``: the harness's own chunked build summarized after every
    chunk (serve.py gates on ``self.compact != "off"``), which no drive
    reports. A compaction no longer arms the spec re-hand, so this switch now
    only lets a test prove the build's own summarize re-hands nothing. Default
    ``"off"`` keeps every existing test's behaviour: no build compaction.

    Each returned entry is ``(phase, prompt)``: the phase label the drive was
    called with (``feedback-1``, ...) and the message the runner composed for
    it, which IS what the model receives over the one transport.
    """
    runner = _cell_runner(tmp_path, monkeypatch)
    runner.compact = compact

    feedback: list[tuple[str, str]] = []

    def _fake_opencode(**kwargs: Any) -> _OpencodeRunStats:
        phase = str(kwargs.get("phase") or "")
        if phase.startswith("initial-chunk-"):
            return _stats(session_id="sess-1", exit_code=0, cost_usd=0.0)
        compactions = observed[len(feedback)] if len(feedback) < len(observed) else 0
        feedback.append((phase, str(kwargs.get("prompt") or "")))
        return _stats(
            session_id="sess-1",
            exit_code=0,
            cost_usd=0.0,
            compactions_observed=compactions,
        )

    monkeypatch.setattr(runner, "_run_opencode_serve", _fake_opencode)

    grades: list[int | None] = []
    # ONLY PIECE 1'S STRETCH FAILS. The three backend phases are graded now too
    # — by the checks they declare — and they pass, so the feedback rounds under
    # test are piece 1's, which is the stretch this module is about. "P101" first
    # enters the cumulative check set at phase 4.
    piece_one_grades = 0

    def _fake_gate(**kwargs: Any) -> dict[str, Any]:
        nonlocal piece_one_grades
        grades.append(kwargs.get("layer"))
        if "P101" in (kwargs.get("checks") or ()):
            piece_one_grades += 1
            if piece_one_grades <= fail_grades:
                return {
                    "verdict": "FAIL",
                    "conformed": True,
                    "problems": [dict(_L1_PROBLEM)],
                    "failed_gates": [L1_CHECK],
                }
        return dict(_PASS)

    monkeypatch.setattr(runner, "_run_gate_report", _fake_gate)

    result = runner._run_cell_impl(
        run_label="spec-rehand",
        run_dir=tmp_path / "spec-rehand",
        task_id="backgammon",
    )
    return result, feedback


def test_every_build_message_carries_the_header_and_the_spec_so_far(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """(a) Build step K = header(K) + the labels of phases 1..K, never a later one.

    This is what makes the re-hand a one-line rule rather than a second
    composer: the build and the re-hand both go through
    ``pack.build_step_message``, so whatever the build's message carries, every
    re-hand carries too.
    """
    pack = _pack()
    names = _phase_names(pack)
    labels = _all_phase_labels(pack)
    assert sorted(names) == list(range(1, 15)), "the real plan is 14 phases"

    runner = _cell_runner(tmp_path, monkeypatch)

    builds: dict[str, str] = {}

    def _fake_opencode(**kwargs: Any) -> _OpencodeRunStats:
        phase = str(kwargs.get("phase") or "")
        if phase.startswith("initial-chunk-"):
            builds[phase] = str(kwargs.get("prompt") or "")
        return _stats(session_id="sess-1", exit_code=0, cost_usd=0.0)

    monkeypatch.setattr(runner, "_run_opencode_serve", _fake_opencode)

    def _fake_gate(**kwargs: Any) -> dict[str, Any]:
        return dict(_PASS)

    monkeypatch.setattr(runner, "_run_gate_report", _fake_gate)

    result = runner._run_cell_impl(
        run_label="build-carries-spec",
        run_dir=tmp_path / "build-carries-spec",
        task_id="backgammon",
    )

    assert result.verdict == "PASS"
    assert list(builds) == [f"initial-chunk-{k}" for k in range(1, 15)]

    for k in range(1, 15):
        message = builds[f"initial-chunk-{k}"]
        base = pack.build_step_message(k)
        phase = pack.phase(k)
        if phase.is_piece:
            if phase.index == 4:  # the FIRST piece phase opens with the whole plan
                assert message.startswith(pack.text("pieces/plan.md") + "\n\n")
            assert message.endswith("\n\n" + pack.text("pieces/commit.md"))
            assert base in message, f"piece build {k} must carry the spec so far"
        else:
            assert message == base
        header = base.split("\n\n", 1)[0]
        assert f"phase {k}: {names[k]}" in header
        for index, label in enumerate(labels, start=1):
            if index <= k:
                assert label in message, f"build step {k} must carry {label}"
            else:
                assert label not in message, f"build step {k} shows {label}"


def test_a_compaction_does_not_rehand_the_spec(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """(b) Observed once -> the next message is the ordinary complaint, no spec.

    Layer 1 fails three grades, so three feedback rounds run. The FIRST round's
    drive observed a compaction; that no longer arms anything. A compacted
    model reads the problems as its task, so every one of the three messages is
    the normal round's body: none starts with the spec, the spec's opening line
    appears in none of them, and the removed "you didn't change any code" note
    never appears either.
    """
    pack = _pack()
    spec = pack.build_step_message(L1_PHASE)
    spec_opening = spec.split("\n\n", 1)[0]

    result, feedback = _drive_layer_one(
        monkeypatch, tmp_path, observed=[1, 0, 0], fail_grades=3
    )

    assert [phase for phase, _ in feedback] == _feedback_labels(3)
    assert result.verdict == "PASS"

    first, second, third = (prompt for _, prompt in feedback)
    assert not first.startswith(spec)
    assert not second.startswith(spec)
    assert not third.startswith(spec)
    # The spec's opening header line is absent from the round after the
    # compaction — not merely not a prefix.
    assert spec_opening not in second
    # The removed no-change note is gone from the repeat rounds it used to
    # fire on.
    assert _NO_CHANGE_TEXT not in second and _NO_CHANGE_TEXT not in third


def test_the_compactions_next_message_is_the_normal_complaint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """(c) After a compaction the told problem IS the message — the complaint itself.

    The compaction adds nothing, so what the model reads is exactly the normal
    round's body: the told problem, with no spec above it. The told line is the
    one the runner records for this gate (``_told_label``), so this asserts the
    model's own message, not a paraphrase the test composed.
    """
    pack = _pack()
    spec = pack.build_step_message(L1_PHASE)
    # ROUND TWO IS A REPEAT: the same person's second sighting of the same
    # fault, said in its own REPEAT line. A part told as its general line the
    # first round is told by its specific lines after that (the operator, 2026-11-13),
    # so the repeat is the gate's own line, not the general list again.
    told = ChallengeRunner._told_label(dict(_L1_PROBLEM), pass_kind="repeat")[0]
    assert told, "the layer-1 gate resolves to a told line"

    _, feedback = _drive_layer_one(
        monkeypatch, tmp_path, observed=[1, 0, 0], fail_grades=3
    )
    message = feedback[1][1]

    assert not message.startswith(spec)
    assert told in message, "the told problem survives without a re-hand"
    assert spec.split("\n\n", 1)[0] not in message


def test_two_compactions_do_not_rehand_the_spec(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """(d) Two observed compactions -> still no re-hand.

    A drive that observed a compaction arms nothing, so a stretch whose context
    was rewritten twice receives the ordinary complaint every time. Neither
    rewrite puts the spec back in.
    """
    pack = _pack()
    spec = pack.build_step_message(L1_PHASE)

    result, feedback = _drive_layer_one(
        monkeypatch, tmp_path, observed=[1, 1, 0], fail_grades=3
    )

    assert [phase for phase, _ in feedback] == _feedback_labels(3)
    assert result.verdict == "PASS"

    first, second, third = (prompt for _, prompt in feedback)
    assert not first.startswith(spec)
    assert not second.startswith(spec)
    assert not third.startswith(spec)


def test_the_builds_own_compaction_does_not_rehand_the_spec(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """(e) The harness's OWN build compaction re-hands nothing.

    NOTHING HERE OBSERVES A LIVE COMPACTION: every feedback drive reports zero,
    and ``compact="after-build"`` makes ``serve.py`` summarize after the build
    chunk — the one compaction no drive reports. That used to arm the first
    feedback message with the spec. It no longer does: the first message the
    model reads after the build is the ordinary complaint, and the second is
    the same ordinary complaint again.
    """
    pack = _pack()
    spec = pack.build_step_message(L1_PHASE)
    # ATTEMPT ONE IS A FIRST SIGHTING, so the told line is the first-sighting
    # voice (contrast the live-compaction test, whose round two is a repeat).
    told = ChallengeRunner._told_label(
        dict(_L1_PROBLEM), pass_kind="first", among=[dict(_L1_PROBLEM)]
    )[0]
    assert told, "the layer-1 gate resolves to a told line"

    result, feedback = _drive_layer_one(
        monkeypatch, tmp_path, observed=[0, 0], fail_grades=2, compact="after-build"
    )

    assert [phase for phase, _ in feedback] == _feedback_labels(2)
    assert result.verdict == "PASS"

    first, second = (prompt for _, prompt in feedback)
    assert not first.startswith(spec)
    # The complaint is still there — without any spec above it.
    assert told in first, "the told problem survives without a re-hand"
    assert spec.split("\n\n", 1)[0] not in first
    assert _NO_CHANGE_TEXT not in first and _NO_CHANGE_TEXT not in second
    assert not second.startswith(spec)


def _drive_backend_phase(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    observed: list[int],
    fail_grades: int,
) -> tuple[Any, list[tuple[str, str]]]:
    """Drive the REAL plan until a BACKEND phase goes green; return feedback.

    The same drive as ``_drive_layer_one`` — the same serve fake, the same one
    transport — except the grade that FAILs is a BACKEND phase's (``layer`` is
    None, graded by its checks) rather than piece 1's. Phase 1 is a backend
    phase whose checks include G01, so ``fail_grades`` counts backend grades: it
    takes that many FAILs before one passes.

    The FAIL payload is the layer-1 problem. A backend phase has no ``--layer``
    flag, but the PASS/FAIL payload is the same shape, and
    tests/test_resume_from_checkpoint.py's backend-phase resume test uses this
    exact payload for a failing backend grade.
    """
    runner = _cell_runner(tmp_path, monkeypatch)

    feedback: list[tuple[str, str]] = []

    def _fake_opencode(**kwargs: Any) -> _OpencodeRunStats:
        phase = str(kwargs.get("phase") or "")
        if phase.startswith("initial-chunk-"):
            return _stats(session_id="sess-1", exit_code=0, cost_usd=0.0)
        compactions = observed[len(feedback)] if len(feedback) < len(observed) else 0
        feedback.append((phase, str(kwargs.get("prompt") or "")))
        return _stats(
            session_id="sess-1",
            exit_code=0,
            cost_usd=0.0,
            compactions_observed=compactions,
        )

    monkeypatch.setattr(runner, "_run_opencode_serve", _fake_opencode)

    backend_grades = 0

    def _fake_gate(**kwargs: Any) -> dict[str, Any]:
        nonlocal backend_grades
        if "G01" in (kwargs.get("checks") or ()):
            backend_grades += 1
            if backend_grades <= fail_grades:
                return {
                    "verdict": "FAIL",
                    "conformed": True,
                    "problems": [dict(_L1_PROBLEM)],
                    "failed_gates": [L1_CHECK],
                }
        return dict(_PASS)

    monkeypatch.setattr(runner, "_run_gate_report", _fake_gate)

    result = runner._run_cell_impl(
        run_label="spec-rehand-backend",
        run_dir=tmp_path / "spec-rehand-backend",
        task_id="backgammon",
    )
    return result, feedback


def test_a_backend_phase_compaction_does_not_rehand_the_spec(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """(f) A BACKEND phase (layer None) obeys the same rule.

    The compaction rule is not a frontend-layer rule. Phase 1 is a backend
    phase, it fails three grades, its first feedback drive observed a
    compaction, and none of its three feedback messages carries the spec —
    only the ordinary complaint body.
    """
    pack = _pack()
    spec = pack.build_step_message(1)
    spec_opening = spec.split("\n\n", 1)[0]

    result, feedback = _drive_backend_phase(
        monkeypatch, tmp_path, observed=[1, 0, 0], fail_grades=3
    )

    assert result.verdict == "PASS"
    assert len(feedback) == 3

    first, second, third = (prompt for _, prompt in feedback)
    assert not first.startswith(spec)
    assert not second.startswith(spec)
    assert not third.startswith(spec)
    assert spec_opening not in second
    assert _NO_CHANGE_TEXT not in second
