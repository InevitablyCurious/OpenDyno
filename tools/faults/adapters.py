"""Per-phase adapter registry: turn a catalogue row into a real grader command.

One concrete adapter exists (backend, covering the engine/ai/server phases). The
board and class phases are explicit seams: `get_adapter` raises with the part
that will fill them, so a row for an unwritten phase fails loudly instead of
being graded by the wrong command. Nothing here imports the harness or node —
this module only composes argv.
"""

import json
from abc import ABC, abstractmethod
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PHASE_PLAN = ROOT / "task/backgammon/prompts/phase-plan.json"
REPORT = "report.mjs"

BACKEND_PHASES = frozenset({"engine", "ai", "server"})


class Adapter(ABC):
    """One way of grading a catalogue row: which checks, and with what command."""

    kind: str

    @abstractmethod
    def select_checks(self, row: dict) -> list[str]:
        """The check ids this row is graded by, in grade order."""

    @abstractmethod
    def build_argv(self, row, *, target, roster, checks_file, out, port) -> list[str]:
        """The argv that grades `target` for this row into `out`."""


class BackendAdapter(Adapter):
    """Engine, AI and server phases: grade with the cumulative phase scope."""

    kind = "backend"

    def select_checks(self, row: dict) -> list[str]:
        """Phase K's grade scope: phases 1..K's checks, unioned, order-preserving.

        Mirrors `PromptPack.cumulative_checks` exactly: phases in declaration
        order, each phase's checks in declared order, a repeated id kept at its
        first position. A row already carrying a literal id list is returned as
        written.
        """
        checks = row.get("checks")
        if isinstance(checks, list):
            return list(checks)
        if not isinstance(checks, dict) or not isinstance(checks.get("phase"), int):
            raise ValueError(
                f"row {row.get('id')!r}: `checks` must be a normalized "
                '{"phase": K} or a list of ids (catalogue.validate_row does this)'
            )
        k = checks["phase"]
        phases = self._phases()
        if not 1 <= k <= len(phases):
            raise ValueError(
                f"row {row.get('id')!r}: no phase {k}; the plan has {len(phases)}"
            )
        merged: dict[str, None] = {}
        for phase in phases:
            if phase.get("index", 0) <= k:
                for check in phase.get("checks", ()):
                    merged.setdefault(check, None)
        return list(merged)

    def build_argv(self, row, *, target, roster, checks_file, out, port) -> list[str]:
        """The grader command for a backend phase (no `--layer`; `port` is unused)."""
        return [
            "node",
            REPORT,
            "--target",
            str(target),
            "--roster",
            str(roster),
            "--checks-file",
            str(checks_file),
            "--out",
            str(out),
        ]

    @staticmethod
    def _phases() -> list[dict]:
        plan = json.loads(PHASE_PLAN.read_text(encoding="utf-8"))
        phases = plan.get("phases")
        if not isinstance(phases, list) or not phases:
            raise ValueError(f"{PHASE_PLAN} has no nonempty `phases` list")
        return phases


ADAPTERS = {"backend": BackendAdapter}

PHASE_KIND = {
    "engine": "backend",
    "ai": "backend",
    "server": "backend",
}


def get_adapter(row: dict) -> Adapter:
    """The adapter for this row's phase; the board/class seams raise by design."""
    phase = row.get("phase")
    kind = PHASE_KIND.get(phase)
    if kind is not None:
        return ADAPTERS[kind]()
    if phase == "board":
        raise NotImplementedError(
            "the board phase adapter is part B of the fault-plant build and is "
            'not written yet; add BoardAdapter and map "board" to it here'
        )
    if phase == "class":
        raise NotImplementedError(
            "the class phase adapter is part C of the fault-plant build and is "
            'not written yet; add ClassAdapter and map "class" to it here'
        )
    raise ValueError(
        f"row {row.get('id')!r}: no adapter for phase {phase!r}; "
        f"expected one of {sorted(PHASE_KIND) + ['board', 'class']}"
    )
