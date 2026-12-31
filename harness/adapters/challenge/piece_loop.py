"""The build-piece loop: commit every turn, mark the good ones, roll back.

A piece is one small thing a player can see (``pieces/NN-name.md``), built and
graded on its own. After each turn there is a commit. A piece that passes is
marked: a tag, a snapshot of its files and a line in the good ledger. A piece
that breaks an earlier one is rolled back to the last mark and built again. When
a piece grade comes back unmeasured, the operator is asked and the model is
told nothing; releasing the pause grades again — never void, only stopping the
run ends it.

THE SNAPSHOT IS THE TRUTH; THE HISTORY IS NOT. The repository belongs to the
model, who may rewrite or delete it. Whenever it can't be used, the good commits
are laid again from our own snapshots (:mod:`.piece_git`).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness.context_budget import CONTEXT_EXHAUSTED
from harness.prompt_pack import Phase, PromptPack, phase_label
from harness.serve_client import INSTRUMENT_FAULT, WORKER_DIED

from .constants import _HARNESS_LIMIT_REASONS
from .messages import ROLLBACK_WORK, naming_rules_for, restore_message
from .models import _OpencodeRunStats
from .piece_git import (
    GOOD_SNAPSHOTS_DIR,
    capture_good_snapshot,
    git_commit_all,
    git_dirty,
    git_head,
    git_is_ancestor,
    git_lay_good_commits,
    git_reset_hard,
    git_tag_force,
    git_tag_points_at,
    mend_git,
    read_good_ledger,
    restore_worktree_from_snapshot,
    write_good_ledger,
)
from .spend import SPEND_LIMIT
from .telemetry import _snapshot_state_hash

if TYPE_CHECKING:
    from harness.adapters.docker_worker import DockerCell

#: The harness's own commit message for work the model left uncommitted.
PIECE_COMMIT_MESSAGE = "piece work"


def _good_tag(ordinal: int) -> str:
    """The mark after piece ``ordinal``; 0 is the code the first piece starts from."""
    return f"good-{ordinal}" if ordinal else "good-base"


class PieceLoopMixin:
    # ── THE GOOD LEDGER ──────────────────────────────────────────────────────

    def _good_entries(self, run_dir: Path) -> list[dict[str, Any]]:
        """The good builds so far, oldest first."""
        ledger = read_good_ledger(run_dir) or {}
        return [entry for entry in ledger.get("good") or [] if isinstance(entry, dict)]

    def _last_good(self, run_dir: Path, phase: Phase) -> dict[str, Any] | None:
        """The good build this piece started from."""
        tag = _good_tag((phase.piece_ordinal or 1) - 1)
        return next((e for e in self._good_entries(run_dir) if e["tag"] == tag), None)

    def _mark_good(
        self, *, run_dir: Path, worktree: Path, ordinal: int, state_hash: str | None
    ) -> dict[str, Any]:
        """Tag this commit good, keep a snapshot of its files, write both down."""
        tag = _good_tag(ordinal)
        git_tag_force(worktree, tag)
        # A resumed piece may be marked twice.
        shutil.rmtree(run_dir / GOOD_SNAPSHOTS_DIR / tag, ignore_errors=True)
        entry = {
            "ordinal": ordinal,
            "tag": tag,
            "commit": git_head(worktree),
            "state_hash": state_hash,
            "snapshot": (
                capture_good_snapshot(run_dir, worktree, state_hash, tag) or {}
            ).get("snapshot"),
        }
        earlier = [e for e in self._good_entries(run_dir) if e["ordinal"] < ordinal]
        write_good_ledger(run_dir, {"good": [*earlier, entry]})
        if entry["snapshot"] is None:
            self._progress(f"PROGRESS step=piece-good tag={tag} status=no-snapshot")
        return entry

    def _lay_good_history(self, *, run_dir: Path, worktree: Path) -> None:
        """Put the good builds back as commits, and the code as it is on top."""
        entries = [e for e in self._good_entries(run_dir) if e.get("snapshot")]
        laid = git_lay_good_commits(
            worktree, [(e["tag"], run_dir / e["snapshot"] / "tree") for e in entries]
        )
        for entry in entries:
            entry["commit"] = git_tag_points_at(worktree, entry["tag"])
        write_good_ledger(run_dir, {"good": entries})
        git_commit_all(worktree, PIECE_COMMIT_MESSAGE)
        self._progress(
            f"PROGRESS step=piece-history status={'laid' if laid else 'failed'} "
            f"tags={','.join(e['tag'] for e in entries) or 'none'}"
        )

    def _adopt_good_history(
        self, *, run_dir: Path, worktree: Path, phase: Phase
    ) -> None:
        """A cell resumed inside a piece takes the good builds before that piece.

        They are copied out of the run its check-point came from. That run's own
        record is only read: another resume may start from it, and its later
        pieces are not built yet here.
        """
        old_run = Path(self.resume_checkpoint["dir"]).parent.parent
        entries = [
            e
            for e in self._good_entries(old_run)
            if e["ordinal"] < (phase.piece_ordinal or 1)
            and e.get("snapshot")
            and (old_run / e["snapshot"] / "tree").is_dir()
        ]
        for entry in entries:
            shutil.copytree(
                old_run / entry["snapshot"], run_dir / entry["snapshot"], symlinks=True
            )
        write_good_ledger(run_dir, {"good": entries})
        self._lay_good_history(run_dir=run_dir, worktree=worktree)

    def _start_pieces(self, *, run_dir: Path, worktree: Path) -> None:
        """Mark the code the first piece starts from."""
        mend_git(worktree)
        git_commit_all(worktree, PIECE_COMMIT_MESSAGE)
        entry = self._mark_good(
            run_dir=run_dir,
            worktree=worktree,
            ordinal=0,
            state_hash=_snapshot_state_hash(worktree),
        )
        self._piece_events.append(
            {
                "type": "good",
                "piece": None,
                "tag": entry["tag"],
                "commit": entry["commit"],
                "who": "harness",
            }
        )

    def _piece_passed(
        self,
        *,
        run_dir: Path,
        worktree: Path,
        phase: Phase,
        state_hash: str | None,
        session_id: str | None,
        attempt: int,
        grade_kind: str,
    ) -> None:
        """Mark a piece that passed."""
        commits = [
            event
            for event in self._piece_events
            if event["type"] == "commit" and event["piece"] == phase.piece_ordinal
        ]
        who = commits[-1]["who"] if commits else None
        entry = self._mark_good(
            run_dir=run_dir,
            worktree=worktree,
            ordinal=phase.piece_ordinal or 0,
            state_hash=state_hash,
        )
        mark = {"tag": entry["tag"], "commit": entry["commit"], "who": who}
        self._piece_events.append(
            {"type": "good", "piece": phase.piece_ordinal, **mark}
        )
        self._piece_live(
            "piece.good",
            phase,
            grade_kind,
            session_id=session_id,
            attempt=attempt,
            **mark,
        )

    # ── THE COMMIT AFTER A TURN ──────────────────────────────────────────────

    def _piece_live(
        self, kind: str, phase: Phase, grade_kind: str, **fields: Any
    ) -> None:
        live = getattr(self, "_live", None)
        if live is not None:
            live.emit(
                kind,
                cell_seq=getattr(self, "_cell_seq", None),
                **fields,
                **phase_label(phase, grade_kind),
            )

    def _record_piece_commit(
        self,
        *,
        phase: Phase,
        turn_kind: str,
        who: str,
        from_commit: str | None,
        to_commit: str | None,
        attempt: int,
    ) -> None:
        made = {"who": who, "from_commit": from_commit, "to_commit": to_commit}
        self._piece_events.append(
            {
                "type": "commit",
                "piece": phase.piece_ordinal,
                "turn_kind": turn_kind,
                **made,
            }
        )
        self._piece_live(
            "piece.commit",
            phase,
            "build" if turn_kind == "build" else "troubleshooting",
            session_id=self._cell_session_id,
            attempt=attempt,
            turn_kind=turn_kind,
            **made,
        )

    def _piece_commit_after_turn(
        self,
        *,
        run_dir: Path,
        worktree: Path,
        run_label: str,
        phase: Phase,
        turn_kind: str,
        state_before: str | None,
        head_before: str | None,
        attempt: int,
    ) -> None:
        """Leave the turn's work committed, and the repository fit to roll back in.

        The model is asked to commit. What it left uncommitted is committed here
        and recorded as ours; a turn that changed nothing makes no commit. Never
        raises: a record that failed must not end the cell.
        """

        def record(who: str, from_commit: str | None, to_commit: str | None) -> None:
            self._record_piece_commit(
                phase=phase,
                turn_kind=turn_kind,
                who=who,
                from_commit=from_commit,
                to_commit=to_commit,
                attempt=attempt,
            )

        try:
            if mend_git(worktree):
                self._progress(
                    f"PROGRESS run_label={run_label} step=piece-git-mended "
                    f"phase={phase.index} turn_kind={turn_kind}"
                )
                self._lay_good_history(run_dir=run_dir, worktree=worktree)
                record("harness", head_before, git_head(worktree))
                return
            if _snapshot_state_hash(worktree) == state_before:
                return
            head = git_head(worktree)
            if head != head_before:
                record("model", head_before, head)
            if git_dirty(worktree):
                ours = git_commit_all(worktree, PIECE_COMMIT_MESSAGE)
                if ours is None:
                    raise RuntimeError("git would not commit the work left")
                record("harness", head, ours)
        except Exception as exc:
            self._progress(
                f"PROGRESS run_label={run_label} step=piece-commit "
                f"phase={phase.index} turn_kind={turn_kind} status=failed detail={exc}"
            )

    # ── WHAT BROKE, AND GOING BACK ───────────────────────────────────────────

    def _instrument_fault_pause(
        self,
        why: str,
        *,
        run_label: str,
        run_dir: Path,
        worktree: Path,
        active_cell: DockerCell,
        session_id: str | None,
        attempt: int,
        phase: Phase,
        grade_kind: str,
        attempt_reports: list[dict[str, Any]],
        grade: dict[str, Any] | None = None,
    ) -> None:
        """Ask the operator. The model is told nothing; releasing the pause
        grades again — never void, and the run ends only when it is stopped.
        On a piece phase and on any other (`piece` is None there)."""
        self._progress(
            f"PROGRESS run_label={run_label} step=piece-instrument-fault-pause "
            f"phase={phase.index} piece={phase.piece_ordinal} attempt={attempt} "
            f"why={json.dumps(why)}"
        )
        if attempt_reports and attempt_reports[-1].get("attempt") == attempt:
            attempt_reports[-1]["instrument_fault"] = True
        try:
            self._paused_seconds += self._run_operator_pause(
                run_label=run_label,
                run_dir=run_dir,
                worktree=worktree,
                active_cell=active_cell,
                session_id=session_id,
                kind="instrument-fault",
                attempt=attempt,
                told_text=None,
                grade=grade,
                why=why,
                phase_label=phase_label(phase, grade_kind),
            )
        except Exception as exc:
            self._progress(
                f"PROGRESS run_label={run_label} step=piece-instrument-fault-pause "
                f"attempt={attempt} status=pause-failed detail={exc}"
            )

    def _piece_why_not_roll_back(
        self,
        *,
        run_dir: Path,
        worktree: Path,
        phase: Phase,
        broke: list[str],
        state_hash: str | None,
    ) -> str | None:
        """Why this break can't be put to the model, or None when it can."""
        good = self._last_good(run_dir, phase)
        if good is None or not good.get("snapshot"):
            return f"{', '.join(broke)} broke, and no good build is kept to go back to"
        if state_hash is not None and state_hash == good["state_hash"]:
            return (
                f"{', '.join(broke)} failed on the very code that passed and was "
                f"marked {good['tag']}: the grader gave two answers"
            )
        if git_tag_points_at(worktree, good["tag"]) != good["commit"]:
            self._lay_good_history(run_dir=run_dir, worktree=worktree)
            good = self._last_good(run_dir, phase)
            if good is None or good["commit"] is None:
                return f"{', '.join(broke)} broke, and the good build can't be put back"
        return None

    def _piece_rolled_back(
        self, *, worktree: Path, good_commit: str, broken_commit: str | None
    ) -> bool:
        """Whether the new work stands on the good build and not on the broken one."""
        head = git_head(worktree)
        return (
            head is not None
            and git_is_ancestor(worktree, good_commit, head)
            and not (broken_commit and git_is_ancestor(worktree, broken_commit, head))
        )

    def _restore_good_and_rebuild(
        self,
        *,
        worktree: Path,
        run_dir: Path,
        run_label: str,
        phase: Phase,
        session_id: str | None,
        attempt: int,
        active_cell: DockerCell,
        user_events_path: Path,
        cell_cost_usd: float,
        what_broke: str,
    ) -> _OpencodeRunStats | None:
        """The model didn't roll back: do it for them and give the piece again.

        Returns the drive's stats, or None when the good build can't be put back.
        """
        good = self._last_good(run_dir, phase) or {}
        try:
            restore_worktree_from_snapshot(worktree, run_dir / good["snapshot"])
            if not git_reset_hard(worktree, good["commit"]):
                self._lay_good_history(run_dir=run_dir, worktree=worktree)
            git_tag_force(worktree, good["tag"])
        except Exception as exc:
            self._progress(
                f"PROGRESS run_label={run_label} step=piece-restore "
                f"phase={phase.index} attempt={attempt} status=failed detail={exc}"
            )
            return None
        head = git_head(worktree)
        self._piece_events.append(
            {
                "type": "restore",
                "piece": phase.piece_ordinal,
                "who": "harness",
                "from_commit": None,
                "to_commit": head,
                "tag": good["tag"],
            }
        )
        self._piece_live(
            "piece.rollback",
            phase,
            "troubleshooting",
            session_id=session_id,
            attempt=attempt,
            who="harness",
            from_commit=None,
            to_commit=head,
            reason="the model did not roll back",
            method=ROLLBACK_WORK,
        )
        pack = PromptPack(self.task_dir / "prompts")
        message = restore_message(
            measured=what_broke,
            restored=pack.text("pieces/restored.md"),
            own_spec=pack.phase_spec(phase.index),
            phase_index=phase.index,
            phase_name=phase.name,
            constraints=self._constraints_for(phase.index),
            naming_rules=naming_rules_for(phase.index),
            commit=pack.text("pieces/commit.md"),
        )
        self._append_user_event(
            kind="feedback",
            run_label=run_label,
            sidecar_path=user_events_path,
            attempt=attempt + 1,
            text=message,
        )
        self._write_worker_permission_config(worktree=worktree)
        state_before = _snapshot_state_hash(worktree)
        self._round_method = ROLLBACK_WORK
        run = self._run_cell_attempt(
            active_cell=active_cell,
            run_label=run_label,
            phase=f"restore-{attempt}",
            phase_label={
                **phase_label(phase, "troubleshooting"),
                "method": ROLLBACK_WORK,
            },
            prior_cost_usd=cell_cost_usd,
            kill_hook=active_cell.kill_worker_processes,
            kill_shell=getattr(active_cell, "kill_shell", None),
            stdin_text=message,
            attempt=attempt + 1,
        )
        self._piece_commit_after_turn(
            run_dir=run_dir,
            worktree=worktree,
            run_label=run_label,
            phase=phase,
            turn_kind="restore",
            state_before=state_before,
            head_before=head,
            attempt=attempt,
        )
        return run

    def _account_piece_drive(
        self,
        run: _OpencodeRunStats,
        *,
        turn_anomalies_all: list[dict[str, Any]],
        cell_cost_usd: float,
        session_id: str | None,
        input_tokens_total: int,
        output_tokens_total: int,
        reasoning_tokens_total: int,
        turns_total: int,
        provider_truncations_total: int,
        cap_cutoffs_total: int,
        cap_cutoffs_nudged_total: int,
        unmetered_turns_total: int,
        unmetered_turn_wall_total: float,
    ) -> tuple[float, str | None, int, int, int, int, int, int, int, int, float]:
        """Fold one piece rollback/restore drive into the cell's accumulators.

        Mutates the list accumulator in place and returns the updated
        scalars in the order the caller unpacks them:
        ``(cell_cost_usd, session_id, input_tokens_total, output_tokens_total,
        reasoning_tokens_total, turns_total, provider_truncations_total,
        cap_cutoffs_total, cap_cutoffs_nudged_total, unmetered_turns_total,
        unmetered_turn_wall_total)``.
        """
        if run.session_id:
            session_id = run.session_id
        turn_anomalies_all.extend(run.turn_anomalies)
        return (
            cell_cost_usd + run.cost_usd,
            session_id,
            input_tokens_total + run.input_tokens,
            output_tokens_total + run.output_tokens + run.reasoning_tokens,
            reasoning_tokens_total + run.reasoning_tokens,
            turns_total + run.turns,
            provider_truncations_total + run.provider_truncations,
            cap_cutoffs_total + run.cap_cutoffs,
            cap_cutoffs_nudged_total + run.cap_cutoffs_nudged,
            unmetered_turns_total + run.unmetered_turns,
            unmetered_turn_wall_total + run.unmetered_turn_wall_s,
        )

    def _piece_drive_terminal_outcome(
        self, run: _OpencodeRunStats, *, conformed: bool
    ) -> tuple[str, str | int, str] | None:
        """The terminal verdict for a piece rollback/restore drive, or None.

        Mirrors the feedback drive's terminal checks: worker died / context
        exhausted / spend limit / non-zero exit (outside harness-limit reasons).
        """
        if run.killed_reason == WORKER_DIED:
            return ("FAIL", WORKER_DIED, WORKER_DIED)
        if run.killed_reason == INSTRUMENT_FAULT:
            return ("FAIL", "INSTRUMENT_FAULT", INSTRUMENT_FAULT)
        if run.context_exhausted:
            return ("FAIL", "CONTEXT_EXHAUSTED", CONTEXT_EXHAUSTED)
        if run.spend_limit_reached:
            return ("FAIL", "SPEND_LIMIT", SPEND_LIMIT)
        if (
            run.exit_code not in (0, None)
            and run.killed_reason not in _HARNESS_LIMIT_REASONS
        ):
            return (
                "FAIL",
                "DID_NOT_CONFORM" if not conformed else "FAIL",
                "harness_error",
            )
        return None
