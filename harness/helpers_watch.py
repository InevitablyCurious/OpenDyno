"""Every helper of a turn, known while the turn goes on.

A helper can start at any moment: the agent starts one, and a helper may start helpers
of its own. One thread per turn keeps looking, beside the wait for the turn's end:

- ``working()`` names the helpers at work right now. The wait reads it on every tick, so
  a helper's work is a sign of life of the whole family from the moment it starts.
  Looked up once at the start of the wait, a helper that came later was not on the list:
  ten quiet minutes of everybody else would have ended the turn as a hang.
- ``tell`` is called when one starts or ends, when the lead begins or stops waiting for
  them, and every quarter of a minute while one works. That is when the run's live
  stream gets its ``helper`` lines.

The look is cheap: the harness's own list of who works, a few hundred bytes. The telling
reads transcripts, so it happens only when there is something to tell. Nothing here can
fail a turn: a look that goes wrong is taken again at the next one, and whoever ends the
turn tells everything once more.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable

_LOG = logging.getLogger(__name__)

#: How often the watch looks who works, and how often it tells about helpers whose work
#: just goes on (seconds).
LOOK_S = 2.0
TELL_S = 15.0


class HelperWatch:
    def __init__(
        self,
        look: Callable[[], tuple[Iterable[str], bool]],
        tell: Callable[[Callable[[], bool]], object],
        *,
        look_s: float = LOOK_S,
        tell_s: float = TELL_S,
    ) -> None:
        """``look`` names the helpers at work now, and says whether the lead only waits for
        them. ``tell(over)`` writes what is new, and asks ``over()`` before every line:
        after the end nothing may follow."""
        self._look = look
        self._tell = tell
        self._look_s = look_s
        self._tell_s = tell_s
        self._working: tuple[str, ...] = ()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="helper-watch", daemon=True
        )

    def working(self) -> tuple[str, ...]:
        """The helpers at work at the last look."""
        return self._working

    def start(self) -> HelperWatch:
        self._thread.start()
        return self

    def stop(self) -> None:
        """No look and no line after this, whatever the thread was in the middle of."""
        self._stop.set()
        self._thread.join(timeout=5.0)

    def _run(self) -> None:
        told: tuple[tuple[str, ...], bool] = ((), False)
        next_tell = 0.0
        while not self._stop.wait(self._look_s):
            try:
                working, waiting = self._look()
                self._working = tuple(sorted(set(working)))
            except Exception as exc:  # noqa: BLE001 - the next look comes in a moment.
                _LOG.debug("helper watch: a look failed: %s", exc)
                continue
            seen = (self._working, waiting)
            due = bool(self._working) and time.monotonic() >= next_tell
            if seen == told and not due:
                continue
            try:
                self._tell(self._stop.is_set)
            except Exception as exc:  # noqa: BLE001 - a line is never worth a turn.
                _LOG.warning("helper watch: could not tell about the helpers: %s", exc)
            told = seen
            next_tell = time.monotonic() + self._tell_s
