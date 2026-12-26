"""An error the page throws while a check plays is told with what the check saw.

Run 1798245407 was told twice of a game that froze after a double was taken. The
page's own console named the line both times, and nobody passed it on.
"""

from __future__ import annotations

from harness.adapters.challenge import ChallengeRunner as R

F90 = "[F90] REQ-DOUBLE-ACCEPT-PLAYS-ON"
F67 = "[F67] REQ-FASTFORWARD-DOUBLE"
PACE = "[F62] REQ-PACING"
THREW = "[threw: TypeError: Assignment to constant variable. (app.js, line 579)]"
ERROR = "TypeError: Assignment to constant variable. (app.js, line 579)"


def _problem(check: str, message: str, threw: bool = True) -> dict[str, str]:
    tail = f"\n{THREW}" if threw else ""
    return {"check": check, "observed": f"Error: {message}{tail}\n\nExpected: true"}


FROZE = _problem(
    F90, "[seen: it was the computer's turn, with a 2 still to play] froze"
)
FROZE_FF = _problem(F67, "[aspect: frozen] [seen: it hadn't rolled] froze")


def test_the_error_is_said_after_the_line_it_belongs_to() -> None:
    message = R._build_feedback_prompt(problems=[FROZE])
    line = next(x for x in message.splitlines() if x.startswith("1) "))
    assert "with a 2 still to play" in line
    assert line.endswith(
        "My software team's monitoring shows your page throwing an error while I did "
        f"this: {ERROR}."
    )


def test_one_error_met_by_two_checks_is_said_once() -> None:
    message = R._build_feedback_prompt(problems=[FROZE, FROZE_FF])
    assert message.count(ERROR) == 1


def test_the_team_says_it_of_its_own_checks_in_its_own_words() -> None:
    problem = _problem(PACE, "[aspect: first] the roll was up 500 ms")
    assert R._threw_sentence(problem, "team") == (
        "Their monitoring shows your page throwing an error while they did this: "
        f"{ERROR}."
    )


def test_a_page_that_threw_nothing_adds_nothing() -> None:
    assert R._threw_sentence(_problem(F90, "froze", threw=False), "tester") == ""


def test_a_marker_in_the_runners_code_frame_is_not_the_pages_error() -> None:
    problem = {"check": F90, "observed": f"Error: froze\n\n> 12 | {THREW}"}
    assert R._threw_sentence(problem, "tester") == ""


def test_a_measured_line_keeps_the_error_out_of_its_measurement() -> None:
    label, _ = R._told_label(
        _problem(PACE, "[aspect: first] the roll was up 500 ms"), pass_kind="first"
    )
    assert "threw" not in label and "constant variable" not in label
