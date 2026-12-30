"""THE SPEND LIMIT — a run stops once it has cost what its owner allowed.

Counted while the run goes, from the same thing its cost is worked out from at the
end (``cost.json``): every call of the lead and of every helper, clean-ups included,
at the price on the card of the model that answered it. A look costs one read of the
transcripts, so it happens every half minute while a turn goes on, and before every
message. A call counts once it is finished, so a run can go over by the calls it is in
the middle of.

A turn that ended by itself is still graded, since grading costs nothing; then no
new message goes out.
"""

from __future__ import annotations

from typing import Any

from harness.adapters.opencode_harness import answered_by
from harness.model_card import Price, all_cards
from harness.serve_client import ServeClientError
from harness.serve_transport import billed_tokens

#: Why the run ended (``terminal_reason``), and what the wait returns to say so.
SPEND_LIMIT = "spend_limit"


class SpendMixin:
    model: str
    price: Price | None
    spend_limit_usd: float | None

    def _price_of(self, model: str) -> Price | None:
        """The price on a model's card; the lead's is the run's own."""
        if model == self.model:
            return self.price
        return next((c.price for c in all_cards() if c.full_name == model), None)

    def _cost_usd(
        self, tokens: dict[str, int], model: str | None = None
    ) -> float | None:
        price = self._price_of(model or self.model)
        return None if price is None else price.cost_usd(tokens)

    def _spent_usd(self, serve_client: Any, session_id: str) -> float | None:
        """What the lead and all its helpers have cost so far; None = can't be told."""
        total = 0.0
        for sid in (session_id, *serve_client.descendants(session_id)):
            messages = serve_client.get_messages(sid)
            model = None if sid == session_id else answered_by(messages)
            cost = self._cost_usd(billed_tokens(messages), model)
            if cost is None:
                return None
            total += cost
        return total

    def _spend_limit_reached(self, serve_client: Any, session_id: str) -> bool:
        """Has this run cost its limit? A read that fails decides nothing."""
        if getattr(self, "spend_limit_usd", None) is None:
            return False
        try:
            spent = self._spent_usd(serve_client, session_id)
        except ServeClientError:
            return False
        return spent is not None and spent >= self.spend_limit_usd

    def _tell_spend_limit(self, *, run_label: str, phase: str, session_id: str) -> None:
        """Why the run ends here, on its live stream and in its log."""
        live = getattr(self, "_live", None)
        if live is not None:
            live.notice(
                "harness",
                SPEND_LIMIT,
                level="warn",
                cell_seq=getattr(self, "_cell_seq", None),
                session_id=session_id,
                detail={"phase": phase, "limit_usd": self.spend_limit_usd},
            )
        self._progress(
            f"PROGRESS run_label={run_label} step=spend-limit phase={phase} "
            f"limit_usd={self.spend_limit_usd} session_id={session_id}"
        )
