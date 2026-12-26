"""opencode harness adapter.

Wraps :class:`harness.serve_client.ServeClient` behind the harness-agnostic
contract in :mod:`harness.harness_contract` so the compaction rule never sees
opencode's message/field/error/event shapes. Everything specific to opencode's
transcript (``info.role``, ``info.summary``, ``info.error.name``, ``tokens``)
lives here; the rule only asks the contract methods.

:meth:`OpencodeHarness.version_probe` and :meth:`OpencodeHarness.window_probe`
are extra: the cell-start handshake asks them.
"""

from __future__ import annotations

from harness.context_budget import (
    context_limit_tokens,
    message_context_tokens,
    model_limits,
)
from harness.harness_contract import (
    SELF_REPORTED,
    CompactResult,
    Context,
    Ended,
    HarnessStatement,
    SelfCompaction,
    TurnSizeMissing,
)
from harness.serve_client import ServeClientError

# How long an aborted compaction may take to let go of the session.
ABORT_WAIT_S = 60.0


def _info(message) -> dict:
    info = message.get("info") if isinstance(message, dict) else None
    return info if isinstance(info, dict) else {}


def _is_compaction(info: dict) -> bool:
    """A summary that was finished: the same receipt ``summarize`` asks for."""
    return (
        info.get("summary") is True
        and bool(info.get("finish"))
        and not info.get("error")
    )


def _took_ms(info: dict) -> int | None:
    time = info.get("time") if isinstance(info.get("time"), dict) else {}
    began, done = time.get("created"), time.get("completed")
    if isinstance(began, int) and isinstance(done, int) and done >= began:
        return done - began
    return None


class OpencodeHarness:
    """The opencode harness behind the harness-agnostic contract."""

    def __init__(self, serve_client, *, model: str, version: str) -> None:
        # No network and no model_limits call here: construction is free.
        self._serve_client = serve_client
        self._model = model
        self._version = version

    @property
    def statement(self) -> HarnessStatement:
        return HarnessStatement(
            name="opencode",
            version=self._version,
            reports_size=True,
            can_compact=True,
            self_compaction=SELF_REPORTED,
            self_compacts_at=context_limit_tokens(self._model),
        )

    # ── contract methods ────────────────────────────────────────────────────

    def open(self, title: str) -> str:
        return self._serve_client.create_session(title=title)

    def send(self, session: str, text: str) -> None:
        self._serve_client.send_prompt(session, text)

    def state(self, session: str) -> str:
        return "busy" if self._serve_client.session_busy(session) else "idle"

    def abort(self, session: str) -> None:
        self._serve_client.abort(session)

    def self_compactions(self, session: str) -> list[SelfCompaction]:
        """The compactions opencode made by itself, read from its transcript.

        opencode marks every compaction with a user message whose ``compaction``
        part says ``auto``: true for its own, false for one asked through
        ``/summarize``. The summary answering it carries the clock times. An
        unreadable transcript raises: a count must never go down.
        """
        messages = self._serve_client.get_messages(session)
        found: list[SelfCompaction] = []
        size = None
        own = False
        for message in messages:
            info = _info(message)
            if info.get("role") == "user":
                own = any(
                    part.get("type") == "compaction" and part.get("auto") is True
                    for part in message.get("parts") or []
                    if isinstance(part, dict)
                )
            elif _is_compaction(info):
                if own:
                    found.append(SelfCompaction(size, _took_ms(info)))
                own, size = False, None
            elif info.get("role") == "assistant" and info.get("summary") is not True:
                size = message_context_tokens(message) or size
        return found

    def ended(self, session: str) -> Ended:
        """Classify the newest transcript message: finished / error / aborted."""
        try:
            messages = self._serve_client.get_messages(session)
        except ServeClientError:
            return Ended("error", "transcript read failed")
        if not messages:
            return Ended("error", "transcript read failed")
        newest = messages[-1]
        info = newest.get("info") if isinstance(newest, dict) else None
        if not isinstance(info, dict):
            info = {}
        err = info.get("error")
        if isinstance(err, dict):
            name = err.get("name")
            data = err.get("data")
            if not isinstance(data, dict):
                data = {}
            parts = [
                name,
                data.get("type"),
                data.get("code"),
                data.get("message") or err.get("message"),
            ]
            text = " ".join(str(part) for part in parts if part)
            if name == "MessageAbortedError":
                return Ended("aborted", text)
            return Ended("error", text)
        # idle, no error: a turn with a finish (or no finish at all) is over
        return Ended("finished")

    def context(self, session: str) -> Context:
        """Prompt plus output of the newest completed request in the session.

        Read back from the end to the latest compaction. A request that was
        aborted or failed states no size, so the one before it stands. Nothing
        between here and the latest compaction means unknown, never an old number.
        """
        size = model_limits(self._model)["context"]
        try:
            messages = self._serve_client.get_messages(session)
        except ServeClientError:
            return Context(None, size)
        for message in reversed(messages):
            info = _info(message)
            if _is_compaction(info):
                break
            if info.get("role") != "assistant" or info.get("summary") is True:
                continue
            used = message_context_tokens(message)
            if used > 0:
                return Context(used, size)
            if info.get("finish") and not info.get("error"):
                raise TurnSizeMissing(
                    "opencode finished a turn without its token counts"
                )
        return Context(None, size)

    def compact(self, session: str) -> CompactResult:
        """ONE summarize attempt. The session is idle again whatever comes of it.

        opencode goes on retrying a compaction that never answered, and a second
        request would join that same loop. So a failed one is aborted here.
        """
        used_before = self.context(session).used
        provider_id, _, model_id = self._model.partition("/")
        try:
            self._serve_client.summarize(
                session, provider_id=provider_id, model_id=model_id, auto=False
            )
        except ServeClientError as exc:
            reason = str(exc)
            try:
                self._serve_client.abort(session)
                if not self._serve_client.wait_idle(session, timeout_s=ABORT_WAIT_S):
                    reason += f"; still busy {ABORT_WAIT_S:.0f} s after the abort"
            except ServeClientError as abort_exc:
                reason += f"; the abort failed too: {abort_exc}"
            return CompactResult("failed", reason, used_before)
        return CompactResult("completed", "", used_before)

    # ── the two probes of the cell-start handshake (opencode's own routes) ──

    def version_probe(self) -> str | None:
        """The running serve's version from ``GET /global/health``, or None."""
        try:
            version = self._serve_client.health().get("version")
        except Exception:  # noqa: BLE001 - probe failure is None, never a crash
            return None
        return version if isinstance(version, str) and version else None

    def window_probe(self) -> int | None:
        """The served model's declared context window from ``/config/providers``."""
        try:
            payload = self._serve_client.providers()
        except Exception:  # noqa: BLE001 - probe failure is None, never a crash
            return None
        if not isinstance(payload, dict):
            return None
        providers = payload.get("providers")
        if not isinstance(providers, list):
            return None
        provider_id, _, model_id = self._model.partition("/")
        for item in providers:
            if not isinstance(item, dict) or item.get("id") != provider_id:
                continue
            models = item.get("models")
            if not isinstance(models, dict):
                return None
            entry = models.get(model_id)
            if not isinstance(entry, dict):
                return None
            limit = entry.get("limit")
            if not isinstance(limit, dict):
                return None
            context = limit.get("context")
            if isinstance(context, int) and context > 0:
                return context
            return None
        return None


__all__ = ["OpencodeHarness"]
