"""The phase sets are a partition, and each grade is the recomputed union.

WHY. `PromptPack.cumulative_checks(K)` is the single source of the "grade K"
gate-id set handed to the grader's `--checks`. Two properties keep that honest
and nothing else asserts them:

  1. PARTITION — a phase's `checks` are its OWN new ids. If an id leaked into two
     phases, the grade would double-count it, and the phase that owns it would
     no longer be the phase that adds it.
  2. CUMULATIVE — grade K is exactly the union of phases 1..K, recomputed from
     the plan. Pinning the 25/33/72 totals as a hand-written id list would let
     the plan drift under a green test; unioning the plan cannot.

Both are recomputed from `phase-plan.json` via the pack — never a literal list of
ids. The construction is the same `default_pack()` used everywhere else.
"""

from __future__ import annotations

from harness.prompt_pack import PromptPack, default_pack

PACK: PromptPack = default_pack()


def test_every_check_id_belongs_to_exactly_one_phase() -> None:
    """No id appears in more than one phase's own `checks`."""
    owner: dict[str, int] = {}
    for phase in PACK.phases():
        for check in phase.checks:
            if check in owner:
                raise AssertionError(
                    f"check id {check!r} is listed in both phase "
                    f"{owner[check]} and phase {phase.index}; a phase's "
                    "`checks` are its own new ids only"
                )
            owner[check] = phase.index


def test_grade_k_is_the_union_of_phases_one_through_k() -> None:
    """`cumulative_checks(K)` equals the recomputed union of phases 1..K."""
    phases = PACK.phases()
    for k in range(1, len(phases) + 1):
        expected: set[str] = set()
        for phase in phases:
            if phase.index <= k:
                expected |= set(phase.checks)
        got = set(PACK.cumulative_checks(k))
        assert got == expected, (
            f"grade {k} is not the union of phases 1..{k}: "
            f"missing={sorted(expected - got)} extra={sorted(got - expected)}"
        )
        # Redundant sanity: the tuple carries no duplicate of the union.
        assert len(PACK.cumulative_checks(k)) == len(expected)


def test_cumulative_checks_is_order_preserving_and_deduplicated() -> None:
    """The union is ordered: phase order first, then declared order inside a phase."""
    phases = PACK.phases()
    for k in range(1, len(phases) + 1):
        expected: list[str] = []
        seen: set[str] = set()
        for phase in phases:
            if phase.index <= k:
                for check in phase.checks:
                    if check not in seen:
                        seen.add(check)
                        expected.append(check)
        assert list(PACK.cumulative_checks(k)) == expected, (
            f"grade {k} is not the first-occurrence order of the union"
        )
