"""Can the run's model be reached, with the key it needs?

Asks the endpoint for its list of models, with the key: the one question that costs
nothing. The harness asks the model itself for one token once the agent's container
is up.
"""

from __future__ import annotations

import urllib.error
import urllib.request

from preflight.core import Check


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Being sent on is an answer, and the key never follows it to another address."""

    def redirect_request(self, *_args, **_kwargs):
        return None


def check_model(c: Check, card, *, resolve_key, timeout_s: float = 10.0) -> None:
    """``card`` is a harness ModelCard; ``resolve_key`` finds a key by its name."""
    try:
        key = resolve_key(card.key)
    except Exception as exc:  # noqa: BLE001 — its own words say where to put the key
        c.add("model key", False, str(exc))
        return
    c.add("model key", True, f"{card.key} is set" if card.key else "none needed")
    request = urllib.request.Request(
        f"{card.base_url}/models",
        headers={"accept": "application/json", "authorization": f"Bearer {key}"},
    )
    where = f"{card.provider_name} ({card.base_url})"
    try:
        opener = urllib.request.build_opener(_NoRedirect)
        with opener.open(request, timeout=timeout_s):
            pass
    except urllib.error.HTTPError as exc:
        # Any other answer is an answer: not every endpoint has a list to show.
        if exc.code in (401, 403):
            c.add("model endpoint", False, f"{where} doesn't accept the key {card.key}")
            return
    except (OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or exc
        c.add("model endpoint", False, f"{where} doesn't answer: {reason}")
        return
    c.add("model endpoint", True, f"{where} answers")
