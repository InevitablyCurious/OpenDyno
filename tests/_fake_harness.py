"""A scripted in-memory ``HarnessAdapter`` for contract-level tests.

The leading underscore keeps pytest from collecting this file. Every operation
is deterministic and scriptable: the test sets ``script_context``,
``compact_results``, ``self_compaction_count`` (or ``script_state`` /
``script_ended``) and reads back what the driver sent, compacted or aborted.
"""

from __future__ import annotations

from harness.harness_contract import (
    CompactResult,
    Context,
    Ended,
    HarnessStatement,
    SelfCompaction,
)


class FakeHarness:
    """A fake harness that answers only from scripted values."""

    def __init__(
        self,
        statement: HarnessStatement,
        *,
        script_context: list[Context] | None = None,
        compact_results: list[CompactResult | Exception] | None = None,
        self_compaction_count: int = 0,
        script_state: list[str] | None = None,
        script_ended: list[Ended] | None = None,
    ) -> None:
        self.statement = statement
        self.script_context = list(script_context or [])
        self.compact_results = list(compact_results or [])
        self.self_compaction_count = self_compaction_count
        self.script_state = list(script_state or [])
        self.script_ended = list(script_ended or [])
        self.opened: list[str] = []
        self.sent: list[str] = []
        self.compact_calls: list[str] = []
        self.aborts: list[str] = []
        self._handles = 0

    def open(self, title: str) -> str:
        self._handles += 1
        self.opened.append(title)
        return f"fake-session-{self._handles}"

    def send(self, session: str, text: str) -> None:
        self.sent.append(text)

    def state(self, session: str) -> str:
        if self.script_state:
            return self.script_state.pop(0)
        return "idle"

    def ended(self, session: str) -> Ended:
        if self.script_ended:
            return self.script_ended.pop(0)
        return Ended("finished")

    def context(self, session: str) -> Context:
        if self.script_context:
            return self.script_context.pop(0)
        return Context(used=None, size=None)

    def compact(self, session: str) -> CompactResult:
        self.compact_calls.append(session)
        if not self.compact_results:
            raise RuntimeError("FakeHarness.compact() called with no scripted result")
        result = self.compact_results.pop(0)
        if isinstance(result, Exception):
            raise result
        # An ASKED compaction is not the harness's own (self) compaction.
        return result

    def self_compactions(self, session: str) -> list[SelfCompaction]:
        return [SelfCompaction(230_144, 250_000)] * self.self_compaction_count

    def abort(self, session: str) -> None:
        self.aborts.append(session)
