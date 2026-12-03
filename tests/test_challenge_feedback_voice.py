"""Feedback voice, gradient, and the gate-timeout disposition (WO-FEEDBACK-1).

These pin the three properties that decide what the benchmark actually measures:

* the model hears a PERSON, not a grader (no `[G05]`, no `conformance:`);
* a repeated failure returns NEW information, so the loop has a gradient;
* a killed gate is recorded as a killed gate, never as a model failure.

The artifacts keep the grader ids in every case — the humanising is a property
of the delivered TEXT only, and a test that let it leak into `failed_gates`
would be pinning the wrong thing.
"""

from __future__ import annotations

import json

import pytest

from harness.adapters.challenge import ChallengeRunner


def _told(checks):
    """What the runner records as told for each check (runner.py told_first_label)."""
    from harness.adapters.challenge import ChallengeRunner as _R

    return {
        c: _R._told_label({"check": c}, pass_kind="first")[0]
        for c in checks
        if not _R._is_harness_infra_check(c)
    }


# ── voice ────────────────────────────────────────────────────────────────────


def test_grader_identity_is_stripped_from_delivered_text() -> None:
    """SINGLE-SYSTEM (WO-FEEDBACK-VOICE-3): the model hears the human-written
    symptom line, never the test title. A user does not say "[G05] REQ-HIGHER-DIE"."""
    from harness.adapters.challenge import load_feedback_overrides_from_failures
    from pathlib import Path

    overrides = load_feedback_overrides_from_failures(
        Path(__file__).resolve().parents[1] / "task" / "backgammon" / "prompts"
    )
    # A covered gate resolves to its human-written override, and no grader
    # identity leaks into the delivered text.
    for check, token in (
        ("[G05] REQ-HIGHER-DIE — use higher die", "G05"),
        ("[F01] REQ-RENDER — page loads, no console errors", "F01"),
        ("[E01] REQ-DOUBLES — doubles are played as four plies", "E01"),
    ):
        text = ChallengeRunner._humanize_check(check)
        assert text == overrides[token]["first"]
        assert "[G05]" not in text and "REQ-" not in text and "F01" not in text
    # Conformance carries a phase namespace and a slashed REQ token. It resolves
    # to ITS OWN line when one exists (2026-09-05) — previously every one of the
    # ~34 checks fell through to the broad CONF override, which is how eleven
    # distinct findings were delivered as the single sentence "The game doesn't
    # seem to start up correctly at all".
    conf = ChallengeRunner._humanize_check(
        'conformance:REQ-TESTID/checker — board renders 30 data-testid "checker" elements'
    )
    assert conf == overrides["REQ-TESTID/checker"]["first"]

    # THE INVARIANT THIS TEST IS NAMED FOR, unchanged and now checked on both
    # channels: whatever resolves, no grader identity reaches the model.
    for check in (
        'conformance:REQ-TESTID/checker — board renders 30 data-testid "checker" elements',
        "conformance:REQ-STATE/state.winType — /api/state carries winType",
        "conformance:REQ-RENDER/die — the dice are shown after a roll",
        "conformance:REQ-BIND/boot — server boots and listens on :8002",
    ):
        text = ChallengeRunner._humanize_check(check)
        assert (
            "REQ-" not in text
            and "conformance:" not in text
            and "data-testid" not in text
        )

    # There is no catch-all (2026-11-24): a conformance check with no line of
    # its own raises, like a gate token — a vague line is worse than none.
    from harness.adapters.challenge import MissingFeedbackOverrideError

    with pytest.raises(MissingFeedbackOverrideError):
        ChallengeRunner._humanize_check(
            "conformance:REQ-FUTURE/something.new — a check added later"
        )


def test_humanize_hard_fails_on_an_uncovered_gate() -> None:
    """SINGLE-SYSTEM (WO-FEEDBACK-VOICE-3): there is NO title-derived fallback.
    A gate with no override RAISES `MissingFeedbackOverrideError` — a leaky
    title-derived line is worse than no line, because it answers the question
    the gate exists to ask."""
    from harness.adapters.challenge import MissingFeedbackOverrideError

    with pytest.raises(MissingFeedbackOverrideError):
        ChallengeRunner._humanize_check("[ZZ9] REQ-NOTHING — some synthetic gate")
    with pytest.raises(MissingFeedbackOverrideError):
        ChallengeRunner._humanize_check("frontend:boot")
    with pytest.raises(MissingFeedbackOverrideError):
        ChallengeRunner._humanize_check("something plain")
    with pytest.raises(MissingFeedbackOverrideError):
        ChallengeRunner._humanize_check("")


def test_a_named_aspect_without_a_line_alarms_instead_of_generalising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C21 ROOT — an aspect with no line of its own is a GRADER ALARM, never a
    told line and never the gate's general line.

    `_humanize_check` tries `<gate>.<aspect>` first, then the raw check title,
    then the bare gate token, so an aspect whose line was never written used to
    quietly resolve to the check's general line — the mechanism behind stranded
    lines. A named aspect with no line is now routed by `player_view` BEFORE
    feedback composition: the step is WITHHELD (never told, never the gate's
    general line), the operator gets a loud alarm, and the grade CONTINUES —
    every other step is still told. A DIRECT `_humanize_check` call with the
    aspect line removed is the one path that still reaches the lookup, and it
    RAISES rather than generalising (pinned by the direct-call test below).
    """
    from pathlib import Path

    from harness.adapters.challenge.stages import load_stages, player_view

    overrides = ChallengeRunner._feedback_overrides()
    check = "[F73] REQ-DIE-ORDER — the smaller number can be played first"
    aspect_key = "F73.arrived"
    assert aspect_key in overrides, "the fixture assumes F73.arrived has its own line"
    # ONE TEST, SEVERAL SITUATIONS: both problems come from the same gate's test,
    # so they share the check title and are told apart by the aspect each names.
    missing_aspect_problem = {
        "check": check,
        "observed": (
            "AssertionError: [aspect: arrived] the piece never arrived on point 10"
        ),
    }
    other_problem = {
        "check": check,
        "observed": (
            "AssertionError: [aspect: missingpiece] a piece went missing from the board"
        ),
    }
    assert "F73.missingpiece" in overrides, (
        "the fixture assumes the other aspect has a real line"
    )

    # WITH the line present: the aspect's own line is told, never the gate's
    # general one — the other side of the rule.
    told = ChallengeRunner._humanize_check(
        check, observed=missing_aspect_problem["observed"]
    )
    assert told == overrides[aspect_key]["first"]
    assert told != overrides["F73"]["first"]

    # WITHOUT it: `player_view` withholds that step as an aspect alarm, the
    # other step is still told, and the gate's general line is told to no one.
    reduced = {key: value for key, value in overrides.items() if key != aspect_key}
    monkeypatch.setattr(ChallengeRunner, "_FEEDBACK_OVERRIDES_CACHE", reduced)
    view = player_view(
        [missing_aspect_problem, other_problem],
        load_stages(Path(__file__).resolve().parents[1] / "grader" / "checks.json"),
        is_infra=lambda c: False,
        aspect_alarm=lambda p: ChallengeRunner._missing_aspect_key(
            str(p.get("check", "")), p.get("observed")
        ),
    )
    assert view.aspect_alarms == [(check, "F73.arrived")]
    # The withheld step is the one that named the missing aspect; the other step
    # of the same test is still told (the run continues), and nothing was
    # withheld to a later stage or reported unevaluated.
    assert view.visible == [other_problem]
    assert view.withheld == [] and view.unevaluated == []

    message = ChallengeRunner._build_feedback_prompt(
        problems=view.visible, repeat_complaints=set()
    )
    assert overrides["F73.missingpiece"]["first"] in message
    assert overrides["F73"]["first"] not in message, "the general line is never told"


def test_direct_humanize_of_a_named_aspect_without_its_line_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A named situation is never handed the gate's general line — even directly.

    The runtime grade path withholds the step first (`player_view` above), so a
    run never reaches `_humanize_check` with this gap. But the method itself must
    still refuse: a DIRECT caller that names `[aspect: x]` and has no
    `<gate>.x` line gets `MissingFeedbackOverrideError`, never the general line
    that describes a different situation. The no-aspect path keeps its general
    line unchanged — only the NAMED aspect is mandatory.
    """
    from harness.adapters.challenge import MissingFeedbackOverrideError

    overrides = ChallengeRunner._feedback_overrides()
    check = "[F73] REQ-DIE-ORDER — the smaller number can be played first"
    observed = "AssertionError: [aspect: arrived] the piece never arrived on point 10"
    aspect_key = "F73.arrived"
    assert aspect_key in overrides, "the fixture assumes F73.arrived has its own line"

    reduced = {key: value for key, value in overrides.items() if key != aspect_key}
    monkeypatch.setattr(ChallengeRunner, "_FEEDBACK_OVERRIDES_CACHE", reduced)

    with pytest.raises(MissingFeedbackOverrideError) as excinfo:
        ChallengeRunner._humanize_check(check, observed=observed)
    message = str(excinfo.value)
    assert "F73.arrived" in message, "the error names the missing aspect line"
    assert "arrived" in message

    # REGRESSION GUARD: with no `[aspect: …]` marker the check still resolves to
    # the gate's own general line — removing an aspect line changes nothing here.
    assert ChallengeRunner._humanize_check(check) == reduced["F73"]["first"]


def test_pass_verdict_no_longer_truncates_mid_word() -> None:
    """The old 80-char hard slice cut mid-phrase and left a dangling space —
    a tell that no human wrote the line."""
    long_gate = (
        "[G10] REQ-WINCLASS — classifies backgammon when the loser still has a checker "
        "sitting on the bar at the moment the winner bears off the final checker"
    )
    out = ChallengeRunner._build_pass_verdict(
        newly_passing=[long_gate], told=_told([long_gate])
    )
    assert "[G10]" not in out
    assert "REQ-WINCLASS" not in out
    assert not out.rstrip("…").endswith(" "), (
        "must not end on a dangling mid-word space"
    )
    assert out.startswith("That fixed it —")


# ── gradient ─────────────────────────────────────────────────────────────────


def _problems() -> list[dict[str, str]]:
    return [
        {
            "check": "[G05] REQ-HIGHER-DIE — use higher die",
            "expected": "higher die used",
            "observed": "AssertionError: expected 2 to be 4 // Object.is equality",
        },
        {
            "check": "[F58] REQ-GEOMETRY — the top piece slides away",
            "expected": "gate passes",
            "observed": "expected false to be true",
        },
    ]


def test_first_failure_is_the_players_first_report() -> None:
    """Inferring the implementation from the symptom is the thing being
    measured; handing over the assertion answers it for free. The first report
    is the player's `first` line — the surface and the wrongness, never the
    rule — under the opener that says this is their first pass. Every failure
    verdict now also opens with the excuse eliminator (the clean-browser fact),
    which precedes the opener."""
    from harness.adapters.challenge import _EXCUSE_ELIMINATOR
    from harness.adapters.challenge.constants import _CONSTRAINTS

    text = ChallengeRunner._build_feedback_prompt(
        problems=_problems(), repeat_complaints=set()
    )
    assert text.startswith(_EXCUSE_ELIMINATOR)
    assert (
        "I've checked your work thoroughly, and I want to list the issues that "
        "I've encountered while playing the game:" in text
    )
    assert (
        "after either move the other number had nowhere to go — and the game let me play the 3"
        in text
    )
    assert "it isn't the top piece that slides away" in text
    # Grader vocabulary a player would never use.
    assert "FAILING" not in text
    # And the old bullet glue, which only existed to chain bullets together.
    # The constraints block is pack text that appends its own `- ` keep-list at
    # the very end of every message; that is not player voice, so scope the
    # glue check to the body before it.
    body = text[: -len(_CONSTRAINTS)]
    assert "\n- " not in body and "also the" not in body
    assert text.endswith(_CONSTRAINTS)


def test_repeat_failure_returns_new_information() -> None:
    """THE GRADIENT. Attempt N and N+1 must not produce identical text, or a
    failed fix teaches the model nothing and it cannot tell 'closer' from 'no
    change' across the attempt ceiling.

    The new information is the same person's SECOND SIGHTING of the same fault,
    not the grader's assertion — see `test_the_graders_assertion_never_reaches_the_model`.
    """
    from harness.adapters.challenge import _EXCUSE_ELIMINATOR

    problems = _problems()
    first = ChallengeRunner._build_feedback_prompt(
        problems=problems, repeat_complaints=set()
    )
    repeat = ChallengeRunner._build_feedback_prompt(
        problems=problems,
        repeat_complaints={p["check"] for p in problems},
    )
    assert first != repeat, "a repeated failure must not return identical text"
    # The excuse eliminator is identical on both — it is a constant fact about
    # grading, not a sighting — and the repeat opener follows it.
    assert repeat.startswith(_EXCUSE_ELIMINATOR)
    assert (
        "I've checked your resolution for the problems that were given before, "
        "played the game in full again, and I'm still seeing these problems:" in repeat
    )
    assert (
        "I've checked your work thoroughly, and I want to list the issues that "
        "I've encountered while playing the game:" not in repeat
    )
    # Every listed line changed — each gate swapped to its own second sighting.
    first_items = [ln for ln in first.splitlines() if ln[:2] in ("1)", "2)")]
    repeat_items = [ln for ln in repeat.splitlines() if ln[:2] in ("1)", "2)")]
    assert len(first_items) == len(repeat_items) == 2
    assert all(a != b for a, b in zip(first_items, repeat_items))


def test_the_graders_assertion_never_reaches_the_model() -> None:
    """THE LEAK THAT WAS REMOVED (2026-09-02).

    The repeat gradient used to append one sanitised line of the grader's own
    assertion. It carried real information and it stated the RULE — the single
    thing `feedback.json` exists to withhold — so a gate could answer itself and
    the loop measured attempt count rather than capability. `observed` is now
    read by nothing in the prompt path; this pins that, including the host paths
    the old sanitiser existed to strip.
    """
    problems = [
        {
            "check": "[E08] REQ-SEQ-DEDUP — sequences are distinct by resulting board",
            "observed": (
                "AssertionError: expected 4 to be 2 // Object.is equality at "
                "/Users/x/bench/grader/backend/edge/edge-gates.test.ts:171:23"
            ),
        }
    ]
    for repeats in (set(), {problems[0]["check"]}):
        text = ChallengeRunner._build_feedback_prompt(
            problems=problems, repeat_complaints=repeats
        )
        assert "expected 4 to be 2" not in text, "the assertion reached the model"
        assert "AssertionError" not in text
        assert "Object.is equality" not in text
        assert "/Users/" not in text
        assert "edge-gates.test.ts" not in text
        assert "I'm still seeing:" not in text


def test_repeat_matching_is_keyed_on_the_raw_gate_id() -> None:
    """Humanised labels are lossy; the repeat set must match on the same strings
    `failed_gates` carries or the gradient silently never fires."""
    problems = _problems()
    # The HUMANISED label, deliberately — this must NOT be treated as a repeat.
    text = ChallengeRunner._build_feedback_prompt(
        problems=problems, repeat_complaints={"use higher die"}
    )
    # A repeat that failed to match leaves every gate on its FIRST line.
    assert (
        "after either move the other number had nowhere to go — and the game let me play the 3"
        in text
    )
    assert (
        "When I can play either number but not both, the game still lets me" not in text
    )


def test_empty_checks_never_claims_a_clean_run() -> None:
    # A FAIL with no itemised checks is no clean run and has nothing true to
    # say: no message is built (the runner raises a grader alarm first).
    with pytest.raises(ValueError, match="no told finding"):
        ChallengeRunner._build_feedback_prompt(problems=[], repeat_complaints=set())


def test_legacy_checks_kwarg_still_works() -> None:
    """Older callers pass a bare list; they must keep working unchanged. The
    label is the human-written override, not the title."""
    text = ChallengeRunner._build_feedback_prompt(
        checks=["[F34] REQ-CUBEUI — a new game shows the cube at one"]
    )
    assert (
        "1) On a new game the cube on the board reads a number other than one, or it already looks owned by one side."
        in text
    )


# ── harness-infra check names are not gates ──────────────────────────────────


def test_runner_death_check_does_not_abort_feedback_composition() -> None:
    """MEASURED CAMPAIGN CRASH (run 1788122095, 2026-08-30). The gates-13-16
    backend runner was killed externally (SIGTERM); report.mjs correctly
    recorded `backend:runner backend/gates-13-16.test.ts` alongside the real
    [F12] failure. That check name then reached `_build_feedback_prompt`,
    `_humanize_check` raised MissingFeedbackOverrideError for token '??', and
    the exception propagated out of run_cell — aborting the campaign with a
    traceback AFTER the graded attempt was already on disk, so the model never
    got its attempt-4 repair turn.

    Runner-death check names are born only when a runner dies mid-run, so the
    preflight can never pin a feedback line for them. They must be filtered
    from feedback composition — while REMAIN in `failed_gates`/`problems`,
    which the scored artifacts keep untouched.
    """
    from harness.adapters.challenge import MissingFeedbackOverrideError

    infra = "backend:runner backend/gates-13-16.test.ts"
    problems = [
        {
            "check": infra,
            "expected": "backend gates execute and pass",
            "observed": "runner killed by SIGTERM — reported 0 of 38 gate results",
        },
        {
            "check": "[F12] REQ-NEWGAME — win state + new game without reload",
            "expected": "gate passes",
            "observed": "Error: expect(locator).toHaveCount(expected) failed",
        },
    ]
    # The exact crash input must now compose, dropping ONLY the infra line.
    text = ChallengeRunner._build_feedback_prompt(
        problems=problems, repeat_complaints=set()
    )
    assert "doesn't tell me I won" in text, "the real gate keeps its voice"
    assert "gates-13-16" not in text, "the runner-death line never reaches the model"

    # All four born-on-runner-death shapes are recognised, wherever they appear.
    #
    # `conformance:runner` replaced `conformance:boot` (2026-09-05). The old name
    # rode a FABRICATED problem the conformance phase invented whenever it
    # failed unreadably, and it asserted a boot failure — a claim about the code
    # under test — while letting the attempt publish as GRADABLE. The phase now
    # reports itself unreadable, the attempt is marked ungradable like an
    # aborted backend runner, and the name says only that the runner could not
    # be read.
    for check in (
        "backend:runner backend/gates-13-16.test.ts",
        "backend:report-parse backend/gates-01-08.test.ts",
        "frontend:boot",
        "conformance:runner",
    ):
        assert ChallengeRunner._is_harness_infra_check(check), check

    # And the fabricated name is gone for good: nothing emits it, so nothing may
    # quietly treat it as infra either.
    assert not ChallengeRunner._is_harness_infra_check("conformance:boot")

    # Real gates and conformance sub-checks are NOT infra.
    assert not ChallengeRunner._is_harness_infra_check(
        "[F12] REQ-NEWGAME — win state + new game without reload"
    )
    assert not ChallengeRunner._is_harness_infra_check(
        "conformance:REQ-HINT/hint — selecting a movable checker shows one hint"
    )

    # The single-system contract over GATES is untouched: an unknown gate id
    # still hard-fails, and an infra name routed to _humanize_check directly
    # still raises (naming the wrong system) rather than resolving.
    with pytest.raises(MissingFeedbackOverrideError):
        ChallengeRunner._humanize_check("[ZZ9] REQ-NOTHING — synthetic")
    with pytest.raises(MissingFeedbackOverrideError):
        ChallengeRunner._humanize_check(infra)

    # The pass-verdict path (same _humanize_check exposure) skips infra names
    # instead of crashing, and still voices real gates.
    verdict = ChallengeRunner._build_pass_verdict(
        newly_passing=[
            infra,
            "[F12] REQ-NEWGAME — win state + new game without reload",
        ],
        told=_told([infra, "[F12] REQ-NEWGAME — win state + new game without reload"]),
    )
    assert "doesn't tell me I won" in verdict
    assert "gates-13-16" not in verdict


def test_repeat_gradient_ignores_harness_infra_checks() -> None:
    """A runner that dies two attempts in a row is a repeat HARNESS failure.
    The gradient swaps a repeated GATE to its second-sighting line; an infra
    name must neither crash repeat-set construction nor present the gate
    tooling as model-repairable work."""
    infra = "backend:runner backend/gates-13-16.test.ts"
    gate = "[F12] REQ-NEWGAME — win state + new game without reload"
    problems = [
        {
            "check": infra,
            "expected": "backend gates execute and pass",
            "observed": "killed",
        },
        {
            "check": gate,
            "expected": "gate passes",
            "observed": "expected 2, received 0",
        },
    ]
    text = ChallengeRunner._build_feedback_prompt(
        problems=problems,
        repeat_complaints={infra, gate},
    )
    assert "still doesn't show me a win message" in text, (
        "the real gate keeps its gradient and moves to its second sighting"
    )
    assert "gates-13-16" not in text, "the runner-death line never reaches the model"
    assert "killed" not in text
    # Exactly one complaint is listed: the infra name is dropped, not voiced.
    assert [ln for ln in text.splitlines() if ln[:2] == "1)"]
    assert not [ln for ln in text.splitlines() if ln[:2] == "2)"]


def test_every_failure_verdict_opens_with_how_the_player_checked() -> None:
    """Every failure verdict opens with how the player checked — on the FIRST
    report and on every repeat, and never on the pass verdict.

    NAMING AN EXCUSE PLANTS IT (run 1789564423). The opener used to name the
    excuses it meant to prevent: cache, hard refresh, stale page, leftover
    files. Together with a note that "a running server keeps the old code", the
    model told the player to restart the server and hard-refresh. The opener now
    states the fact and names nothing."""
    from harness.adapters.challenge import _EXCUSE_ELIMINATOR

    problems = _problems()
    first = ChallengeRunner._build_feedback_prompt(problems=problems)
    repeat = ChallengeRunner._build_feedback_prompt(
        problems=problems,
        repeat_complaints={p["check"] for p in problems},
    )
    for verdict in (first, repeat):
        assert verdict.startswith(_EXCUSE_ELIMINATOR)
        assert "latest code from scratch" in verdict
        assert "brand-new game" in verdict
        for planted in ("refresh", "cache", "stale", "leftover", "restart"):
            assert planted not in verdict.lower(), (
                f"the opener names an excuse: {planted}"
            )

    verdict = ChallengeRunner._build_pass_verdict(
        newly_passing=["[G05] REQ-HIGHER-DIE — use higher die"],
        told=_told(["[G05] REQ-HIGHER-DIE — use higher die"]),
    )
    assert _EXCUSE_ELIMINATOR not in verdict


# ── the honesty boundary ─────────────────────────────────────────────────────


def test_gate_timeout_is_a_named_disposition_not_a_model_failure() -> None:
    """A killed gate measured NOTHING. Recording it as an ordinary FAIL would
    attribute a harness death to the model under test.

    `GateTimeoutError` was previously raised and never caught anywhere in the
    repo, so a timed-out gate aborted the campaign and the one genuinely
    'impractical, not impossible' event was the outcome the record could not
    express.
    """
    import inspect

    src = inspect.getsource(ChallengeRunner._run_cell_impl)
    assert "except GateTimeoutError" in src, (
        "the timeout must be caught, not propagated"
    )
    assert 'termination_reason = "gate_timeout"' in src
    assert 'attempts_to_green = "GATE_TIMEOUT"' in src
    # The attempt record must NOT invent failures for gates that never ran.
    assert '"failed_gates": []' in src
    assert '"gate_results": None' in src, (
        "None (not published) ≠ [] (published and empty)"
    )


def test_user_event_sidecar_records_kind_and_verbatim_text(tmp_path) -> None:
    """The sidecar is the ONLY place the exact bytes handed to the model are
    preserved; the PROGRESS log carries a length and a fingerprint, not the
    body."""
    runner = ChallengeRunner.__new__(ChallengeRunner)
    runner._progress = lambda _msg: None

    sidecar = tmp_path / "worktree.user-events.jsonl"
    body = (
        "These are still failing — fix the implementation.\n\n- use higher die: FAILING"
    )
    runner._append_user_event(
        run_label="rl", sidecar_path=sidecar, attempt=2, text=body, kind="feedback"
    )

    record = json.loads(sidecar.read_text(encoding="utf-8").strip())
    assert record["kind"] == "feedback"
    assert record["attempt"] == 2
    assert record["text"] == body, "VERBATIM — never re-wrapped or trimmed"
    assert record["chars"] == len(body)
    assert record["text_fp"]
