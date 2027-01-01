"""Every word the model reads, loaded from the challenge's own prompts folder.

WHY THIS EXISTS. The build steps always lived in `task/<challenge>/prompts/`,
but the rest of the model-facing text did not: the standing notes, the wrapper
around every repair message and the four interruption messages were string
literals inside the adapter. So the text a challenge author has to write was
split between a folder they own and a Python module they should never have to
touch, and "what does the model actually read?" had no single answer.

All of it now lives in the folder. This module is the one reader.

FAIL LOUD, NEVER SUBSTITUTE. A missing or empty file raises. A challenge whose
notes silently resolved to "" would run, produce a number, and look exactly like
a challenge whose notes said something — the class of failure this benchmark
refuses everywhere else.

ONE NUMBER, ONE PLACE. The write-size limit appears in the notes, the build
steps and the cut-off nudge. The nudge files carry `{write_limit}` rather than
the sentence, so the limit has a single source and cannot drift between voices.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

#: Points at a challenge directory (the one holding `prompts/`, `scaffold/`,
#: `golden/`). Unset means this repo's own backgammon challenge.
TASK_DIR_ENV = "BENCH_TASK_DIR"

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_TASK_DIR = _REPO_ROOT / "task" / "backgammon"

#: The grader's id registries, relative to the repo root — the same `grader/`
#: directory `constants._GRADER_DIR` resolves from the challenge manifest. A
#: phase's `checks` are validated against them at load, so a typo in one id is a
#: load failure rather than a grade that silently tests less than it reports.
_GRADER_DIR = _REPO_ROOT / "grader"

#: The three id shapes a phase's `checks` entries may take. One parser for all
#: three lives in `_validate_checks`; adding a fourth shape means adding it here
#: AND on the grader side (`--checks`), which is why the shapes are named.
#:
#:   G12                       a bare bracket token — one unique test
#:   phase/board.spec.ts::name a roster slug — one named test in one file
#:   REQ-STATE/state.points    a conformance key from the setup checks
_BARE_TOKEN_RE = re.compile(r"^[A-Z]+[0-9]+$")
_ROSTER_SLUG_RE = re.compile(r"^[a-z][a-z-]*/.*::.*$")
_CONFORMANCE_KEY_RE = re.compile(r"^REQ-[A-Z0-9-]+/\S+$")

#: The shape of a piece (frontend build-piece) phase file: exactly
#: `pieces/NN-name.md`. The same shape `phases()` globs when building `on_disk`,
#: so the classifier and the on-disk check can never disagree about what a piece
#: is.
_PIECE_FILE_RE = re.compile(r"^pieces/[0-9][0-9]-.*\.md$")


def is_piece_file(file: str) -> bool:
    """Whether `file` names a build piece (`pieces/NN-name.md`)."""
    return bool(_PIECE_FILE_RE.match(file))


#: The machine-readable build-phase declaration, beside the chunk texts. This is
#: the single source of truth for phase order, names and grader layers; the
#: chunk filenames stay the storage keys but nothing reads order off them.
#: `chunk_plan_hash` hashes the whole prompts dir, so it covers this file too.
_PHASE_DECLARATION = "phase-plan.json"

#: The approved build-step header (owner wording, verbatim). `{K}` appears twice
#: and `{name}` once; both are filled per phase. The count `{N}` is filled from
#: the declaration, never hard-coded.
#:
#: THE SPEC SO FAR, NEVER AHEAD (operator, 2026-11-13). Phase K's message carries
#: phases 1..K only. It used to carry all seven "for reference", and the last
#: words the model read were phase 7's "Play it for real … Fix every defect you
#: find": fresh runs 1794311852 and 1794585511 both wrote the AI, the server,
#: the page and its styling during phase 1, so the phases measured nothing.
_BUILD_HEADER = (
    "This build has {N} phases. You are in phase {K}: {name}. The build spec so "
    "far follows, ending with this phase. Build only what phase {K} asks for, "
    "nothing more — not even a part you know the finished game will need; each "
    "part comes in its own phase. Earlier phases are done and must keep working."
)


class MissingPromptError(RuntimeError):
    """A prompt file the run needs is absent or empty."""


@lru_cache(maxsize=4)
def _registry_keys(name: str) -> frozenset[str]:
    """The ``checks`` keys of one grader registry, e.g. ``"checks.json"``.

    Read from the repo's ``grader/`` directory (never from the challenge dir):
    the registries describe this repo's grader, which is what a phase's
    ``checks`` ids are resolved against. Cached per name — the files are data on
    disk, not per-pack state.
    """
    path = _GRADER_DIR / name
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise MissingPromptError(
            f"{path} could not be read ({exc}). A phase's `checks` ids are "
            "validated against the grader's own registries; without them a typo "
            "would grade less than the phase says it grades."
        ) from exc
    except json.JSONDecodeError as exc:
        raise MissingPromptError(f"{path} is not valid JSON ({exc}).") from exc
    checks = raw.get("checks") if isinstance(raw, dict) else None
    if not isinstance(checks, dict):
        raise MissingPromptError(f"{path} has no `checks` object to resolve ids in.")
    return frozenset(checks)


def _validate_checks(decl_path: Path, index: Any, raw_checks: Any) -> tuple[str, ...]:
    """Validate one phase's declared ``checks`` and return them in declared order.

    Fails loudly on a malformed id: a silently dropped check is a phase graded
    by less than it declares, which is exactly the failure this loader exists to
    refuse. Slugs are shape-checked only — the grader resolves them against the
    roster and exits 2 when a slug matches no test.
    """
    where = f"{decl_path}: phase {index}"
    if not isinstance(raw_checks, list):
        raise MissingPromptError(
            f"{where} has `checks` {raw_checks!r}; expected a list of gate ids."
        )
    checks: list[str] = []
    for check in raw_checks:
        if not isinstance(check, str) or not check.strip():
            raise MissingPromptError(
                f"{where} has `checks` entry {check!r}; every id must be a "
                "non-empty string."
            )
        if check in checks:
            raise MissingPromptError(
                f"{where} lists the check {check!r} more than once."
            )
        checks.append(check)

    tokens = _registry_keys("checks.json")
    conformance = _registry_keys("layers.json")
    for check in checks:
        if _BARE_TOKEN_RE.fullmatch(check):
            if check not in tokens:
                raise MissingPromptError(
                    f"{where} names check {check!r}, which is not a check in "
                    "grader/checks.json."
                )
        elif _ROSTER_SLUG_RE.fullmatch(check):
            continue  # shape-only: the grader resolves slugs against the roster
        elif _CONFORMANCE_KEY_RE.fullmatch(check):
            if check not in conformance:
                raise MissingPromptError(
                    f"{where} names conformance check {check!r}, which is not a "
                    "check in grader/layers.json."
                )
        else:
            raise MissingPromptError(
                f"{where} has check id {check!r} in no accepted shape: a bare "
                "token (`G12`), a roster slug (`phase/file::test`), or a "
                "conformance key (`REQ-STATE/state.points`)."
            )
    return tuple(checks)


@dataclass(frozen=True)
class Phase:
    """One build phase, as declared in the prompt pack.

    ``index`` is the 1-based position K the header prints; ``name`` is what the
    header and every record label the phase with; ``layer`` is the grader layer
    (``None`` for the backend phases, 1..3 for the frontend); ``file`` is the
    chunk file within the prompts dir; ``text`` is its verbatim body;
    ``work`` is what the phase is doing, in a player's words ("putting the
    pieces on the board"), said when this phase breaks an earlier one — None
    for a phase that never follows a graded one.

    ``checks`` is the phase's OWN grader scope: the ids this phase is graded by
    on top of every earlier phase's (see ``PromptPack.cumulative_checks``). It
    is keyword-only on purpose — it sits beside ``layer`` in the declaration,
    but a positional ``Phase(index, name, layer, file, text)`` must keep meaning
    what it always meant.

    ``rollback`` is what a build piece does when it breaks an earlier one
    (``"ask"`` or ``"auto"``), ``None`` for a phase that is not a piece.

    ``only_checks`` is a phase that asks to test the product and mend what is found:
    changing nothing is a right answer there, so it is never said to have built nothing.
    """

    index: int
    name: str
    layer: int | None
    file: str
    text: str
    checks: tuple[str, ...] = field(default=(), kw_only=True)
    work: str | None = None
    rollback: str | None = field(default=None, kw_only=True)
    only_checks: bool = field(default=False, kw_only=True)

    @property
    def is_piece(self) -> bool:
        """Whether this phase is a frontend build piece (`pieces/NN-name.md`)."""
        return is_piece_file(self.file)

    @property
    def piece_ordinal(self) -> int | None:
        """The piece number from `pieces/NN-name.md` (1..9), or None."""
        if not self.is_piece:
            return None
        return int(self.file.split("/", 1)[1][:2])


def phase_label(phase: Phase, kind: str) -> dict[str, Any]:
    """The single serialization of a phase's identity onto every record.

    One phase is one thing: K, the name the author gave it, and whether the
    grader tests it as a build step (``"build"``) or a repair round
    (``"troubleshooting"``). Every record that names a phase — the live
    ``phase.start`` and ``heartbeat``, and the attempt, gate and pause records
    built on top of them — carries exactly these keys, from this function, so a
    reader never has to learn a second spelling and no two records can disagree.

    ``phase_layer`` is OMITTED, not ``None``, for a backend phase: the live
    stream drops ``None`` fields, and the cost reduction reads "absent" as
    "never zero". A key that is sometimes ``None`` and sometimes ``1`` would make
    those two cases indistinguishable on the wire.
    """
    label = {"phase_index": phase.index, "phase_name": phase.name, "phase_kind": kind}
    if phase.layer is not None:
        label["phase_layer"] = phase.layer
    return label


class PromptPack:
    """The text of one challenge, read from its prompts directory."""

    def __init__(self, prompts_dir: Path | str) -> None:
        self.dir = Path(prompts_dir).expanduser().resolve()

    def text(self, relative: str) -> str:
        """One prompt file, trailing newlines stripped. Raises when unusable."""
        path = self.dir / relative
        try:
            body = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise MissingPromptError(
                f"{path} could not be read ({exc}). Every word the model reads "
                "comes from the challenge's prompts directory; a run with a "
                "missing prompt would measure a different task than it reports."
            ) from exc
        stripped = body.rstrip("\n")
        if not stripped.strip():
            raise MissingPromptError(
                f"{path} is empty. Delete the file or write the text — an empty "
                "prompt is indistinguishable from one nobody wrote."
            )
        return stripped

    def nudge(self, relative: str) -> str:
        """An interruption message, with `{write_limit}` resolved."""
        return self.text(relative).replace(
            "{write_limit}", self.text("nudges/write-limit.md")
        )

    def chunks(self) -> list[str]:
        """The build steps, in filename order. At least one, or it raises.

        This is the generic, filename-order primitive for a challenge without a
        phase declaration (the TEMPLATE skeleton). For the backgammon challenge
        the authoritative order is `phases()`, driven by the declaration.
        """
        paths = sorted(self.dir.glob("chunk-*.md"))
        if not paths:
            raise MissingPromptError(
                f"no chunk-*.md build steps in {self.dir} — a challenge with no "
                "build steps has nothing to ask the model to do"
            )
        return [self.text(p.name) + "\n" for p in paths]

    def phases(self) -> list[Phase]:
        """The ordered build phases, from the declaration (single source of truth).

        Reads `phase-plan.json` beside the chunk texts. Fails loudly — never
        falls back to filename sort — when the declaration is missing, malformed,
        or disagrees with the chunk files on disk. A declared ``checks`` list is
        validated here too (shape, uniqueness, resolvability), never dropped.
        """
        decl_path = self.dir / _PHASE_DECLARATION
        try:
            raw = json.loads(decl_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise MissingPromptError(
                f"{decl_path} could not be read ({exc}). The build phase plan is "
                "data the challenge author owns; without it a run would order "
                "phases by filename accident."
            ) from exc
        except json.JSONDecodeError as exc:
            raise MissingPromptError(f"{decl_path} is not valid JSON ({exc}).") from exc

        entries = raw.get("phases")
        if not isinstance(entries, list) or not entries:
            raise MissingPromptError(
                f"{decl_path} must declare a non-empty `phases` list."
            )
        on_disk = {p.name for p in self.dir.glob("chunk-*.md")}
        _pieces_dir = self.dir / "pieces"
        if _pieces_dir.is_dir():
            on_disk |= {f"pieces/{p.name}" for p in _pieces_dir.glob("[0-9][0-9]-*.md")}
        declared: set[str] = set()
        phases: list[Phase] = []
        for position, entry in enumerate(entries, start=1):
            if not isinstance(entry, dict):
                raise MissingPromptError(
                    f"{decl_path}: phase {position} is not an object."
                )
            index = entry.get("index")
            name = entry.get("name")
            layer = entry.get("layer")
            file = entry.get("file")
            work = entry.get("work")
            if work is not None and (not isinstance(work, str) or not work.strip()):
                raise MissingPromptError(
                    f"{decl_path}: phase {index} has an empty `work`."
                )
            if index != position:
                raise MissingPromptError(
                    f"{decl_path}: phase at position {position} has index "
                    f"{index!r}; expected {position}."
                )
            if not isinstance(name, str) or not name.strip():
                raise MissingPromptError(
                    f"{decl_path}: phase {index} is missing a `name`."
                )
            if layer is not None and (
                not isinstance(layer, int) or not 1 <= layer <= 3
            ):
                raise MissingPromptError(
                    f"{decl_path}: phase {index} has layer {layer!r}; expected "
                    "null (graded by its checks alone) or 1..3."
                )
            if not isinstance(file, str) or not file.strip():
                raise MissingPromptError(
                    f"{decl_path}: phase {index} is missing a `file`."
                )
            rollback = entry.get("rollback")
            if rollback is not None and (
                not isinstance(rollback, str) or rollback not in ("ask", "auto")
            ):
                raise MissingPromptError(
                    f"{decl_path}: phase {index} has `rollback` "
                    f'{rollback!r}; allowed values are "ask" and "auto".'
                )
            if rollback is not None:
                if not is_piece_file(file):
                    raise MissingPromptError(
                        f"{decl_path}: phase {index} declares `rollback` on "
                        f"non-piece phase {file!r}; `rollback` is only allowed "
                        "on a piece (pieces/NN-name.md)."
                    )
            only_checks = entry.get("only_checks", False)
            if not isinstance(only_checks, bool):
                raise MissingPromptError(
                    f"{decl_path}: phase {index} has `only_checks` "
                    f"{only_checks!r}; expected true or false."
                )
            if file in declared:
                raise MissingPromptError(
                    f"{decl_path}: `file` {file!r} declared more than once."
                )
            declared.add(file)
            checks = (
                _validate_checks(decl_path, index, entry["checks"])
                if "checks" in entry
                else ()
            )
            phases.append(
                Phase(
                    index=index,
                    name=name,
                    layer=layer,
                    file=file,
                    text=self.text(file),
                    checks=checks,
                    work=work,
                    rollback=rollback,
                    only_checks=only_checks,
                )
            )

        if declared != on_disk:
            raise MissingPromptError(
                f"{decl_path} and the chunk files disagree: declared "
                f"{sorted(declared)}, on disk {sorted(on_disk)}."
            )
        return phases

    def phase(self, k: int) -> Phase:
        """One phase by its 1-based index K. Raises on an out-of-range K."""
        plan = self.phases()
        if not 1 <= k <= len(plan):
            raise MissingPromptError(f"no phase {k}; the build has {len(plan)} phases.")
        return plan[k - 1]

    def cumulative_checks(self, up_to_index: int) -> tuple[str, ...]:
        """Every check phase K is graded by: phases 1..K's own ``checks``, unioned.

        THE GRADE-K RULE, IN ONE PLACE. A phase is graded by its own checks PLUS
        every earlier phase's, so phase K's grade proves the whole product still
        does what phases 1..K asked for. Order-preserving and de-duplicated:
        phase order first, then the declared order inside each phase, with a
        repeated id kept at its first position. This is the only place the union
        is computed — callers hand the result straight to the grader's
        ``--checks``.
        """
        plan = self.phases()
        if not 1 <= up_to_index <= len(plan):
            raise MissingPromptError(
                f"no phase {up_to_index}; the build has {len(plan)} phases."
            )
        merged: dict[str, None] = {}
        for phase in plan:
            if phase.index <= up_to_index:
                for check in phase.checks:
                    merged.setdefault(check, None)
        return tuple(merged)

    def spec_through(self, k: int) -> str:
        """Phases 1..K's chunk texts in order, each under a label naming its phase."""
        self.phase(k)  # raises on an out-of-range K
        return "\n\n".join(
            f"## Phase {p.index}: {p.name}\n\n{p.text}"
            for p in self.phases()
            if p.index <= k
        )

    def phase_spec(self, k: int) -> str:
        """Phase K's OWN section, labelled exactly as ``spec_through`` labels it.

        A deliberate exception to the 12-03 "spec so far, never ahead" rule, for
        roll-backs and restores only: those messages re-hand exactly ONE phase's
        spec — the phase being rebuilt — never phases 1..K-1.
        """
        p = self.phase(k)
        return f"## Phase {p.index}: {p.name}\n\n{p.text}"

    def whole_spec(self) -> str:
        """Every phase's chunk text: the spec as the last phase sees it."""
        return self.spec_through(len(self.phases()))

    def build_step_message(self, k: int) -> str:
        """The composed build-step message for phase K: header + the spec so far."""
        p = self.phase(k)
        header = _BUILD_HEADER.format(N=len(self.phases()), K=p.index, name=p.name)
        return f"{header}\n\n{self.spec_through(k)}"


def default_task_dir() -> Path:
    """The challenge directory this process runs: `$BENCH_TASK_DIR`, else backgammon."""
    declared = (os.environ.get(TASK_DIR_ENV) or "").strip()
    return Path(declared).expanduser().resolve() if declared else _DEFAULT_TASK_DIR


def default_pack() -> PromptPack:
    return PromptPack(default_task_dir() / "prompts")
