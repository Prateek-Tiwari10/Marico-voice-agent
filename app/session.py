"""State of one live call, held in server memory for the length of the call.

The retailer's context and recommendations are built when the session is created,
before the greeting, so no lookups are needed while the retailer is talking.
"""

from datetime import datetime

from app import config, outcomes
from app.data import DataStore, build_call_context, get_store
from app.order import CONFIRMED, Order
from app.recommender import build_recommendations

# Outcomes ranked by how much they matter for the record when several happen in one call.
OUTCOME_RANK = [
    "order_placed", "do_not_call", "wrong_person", "escalated", "complaint", "callback",
    "insight", "not_interested", "no_order",
]


class CallSession:
    def __init__(self, retailer_id: str, store: DataStore | None = None):
        self.store = store or get_store()
        self.ctx = build_call_context(retailer_id, self.store)
        self.recs = build_recommendations(self.ctx, self.store)
        self.call_id = outcomes.new_id("calls")
        self.language = config.LANGUAGE_CODES.get(self.ctx.retailer.language, config.DEFAULT_TTS_LANGUAGE)
        self.cart = Order(self.ctx, self.call_id, self.language)
        self.started_at = datetime.now()
        self.ended_at: datetime | None = None
        self.identity_verified = False
        self.transcript: list[dict] = []
        self.messages: list[dict] = []
        self.languages: list[str] = [self.language]
        self.flags: list[str] = []
        self.review_reasons: list[str] = []
        self.outcomes_seen: list[str] = []
        self.tool_log: list[dict] = []
        self.suggestion_made = False
        self.suggestion_blocked = False
        self.suggestion_prompted = False
        self.awaiting_choice: set[str] = set()
        self.clarify_counts: dict[str, int] = {}
        self.unclear_count = 0
        self.retailer_turns = 0
        self.last_retailer_text = ""
        self.read_back_turn: int | None = None
        self.reported_unavailable: set[str] = set()
        self.ended = False
        self.final_outcome: str | None = None
        self.order_id: str | None = None
        self.saved = False

    @property
    def retailer(self):
        return self.ctx.retailer

    def product_names(self) -> list[str]:
        """Products this retailer has bought, is due for, or is offered on this call."""
        products = self.ctx.products
        skus = [record.sku_id for record in self.ctx.history] + [item.sku_id for item in self.recs.replenish]
        if self.recs.suggestion:
            skus.append(self.recs.suggestion.sku_id)
        return list(dict.fromkeys(products[sku].name for sku in skus if sku in products))

    def add_turn(self, speaker: str, text: str, language: str | None = None) -> None:
        language = language or self.language
        if speaker == "retailer":
            self.retailer_turns += 1
            self.last_retailer_text = text
        if language and language not in self.languages:
            self.languages.append(language)
        self.transcript.append({
            "speaker": speaker, "text": text, "language": language, "at": outcomes.now_iso(),
        })

    def flag(self, name: str, review_reason: str | None = None) -> None:
        if name not in self.flags:
            self.flags.append(name)
        if review_reason and review_reason not in self.review_reasons:
            self.review_reasons.append(review_reason)

    def note_outcome(self, outcome: str) -> None:
        if outcome not in self.outcomes_seen:
            self.outcomes_seen.append(outcome)

    @property
    def outcome(self) -> str:
        if self.cart.state == CONFIRMED:
            return "order_placed"
        seen = [o for o in self.outcomes_seen if o != "order_placed"]
        if self.final_outcome and self.final_outcome != "order_placed":
            seen.append(self.final_outcome)
        ranked = sorted(seen, key=lambda o: OUTCOME_RANK.index(o) if o in OUTCOME_RANK else len(OUTCOME_RANK))
        return ranked[0] if ranked else "no_order"

    def call_record(self) -> dict:
        return {
            "call_id": self.call_id,
            "retailer_id": self.retailer.retailer_id,
            "retailer_name": self.retailer.name,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "ended_at": (self.ended_at or datetime.now()).isoformat(timespec="seconds"),
            "languages": self.languages,
            "identity_verified": self.identity_verified,
            "turns": self.transcript,
            "outcome": self.outcome,
            "order_id": self.order_id,
            "cart": self.cart.summary(),
            "flags": self.flags,
            "review_needed": bool(self.review_reasons),
            "review_reason": "; ".join(self.review_reasons),
            "created_at": self.started_at.isoformat(timespec="seconds"),
        }

    def finish(self) -> dict:
        """Ends the call and saves the transcript; safe to call more than once."""
        if not self.ended_at:
            self.ended_at = datetime.now()
        self.ended = True
        if self.cart.lines and self.cart.state != CONFIRMED:
            self.flag("order_not_confirmed")
        record = outcomes.save("calls", self.call_record())
        self.saved = True
        return record

    def status(self) -> dict:
        return {"ended": self.ended, "outcome": self.outcome, "order_id": self.order_id}
