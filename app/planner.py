"""Decides who to call today and in what order.

A retailer is due once their latest order is DUE_THRESHOLD of the way through their usual
buying cycle. Due retailers are ranked by due score times typical order value, so the
most overdue, most valuable shops are called first. Do-not-call is always respected,
including requests recorded during earlier calls.
"""

from dataclasses import asdict, dataclass
from datetime import datetime

from app import config, outcomes
from app.data import DataStore, Retailer, build_call_context, get_store
from app.recommender import build_recommendations


@dataclass
class PlanRow:
    retailer_id: str
    name: str
    city: str
    language: str
    due_score: float
    priority: float
    typical_order_value: int
    calling_window: str
    window_status: str
    in_window: bool
    expected_value: int
    suggestion: str | None
    status: str
    reason: str = ""


@dataclass
class CallPlan:
    due: list[PlanRow]
    not_calling: list[PlanRow]

    def as_dict(self) -> dict:
        return {"due": [asdict(row) for row in self.due], "not_calling": [asdict(row) for row in self.not_calling]}


def due_score(retailer: Retailer, store: DataStore) -> float:
    """Days since the most recent order divided by the usual buying cycle."""
    history = store.get_history(retailer.retailer_id)
    if not history or retailer.purchase_frequency_days <= 0:
        return 0.0
    days = min(record.days_since_last_order for record in history)
    return days / retailer.purchase_frequency_days


def window_status(retailer: Retailer, now: datetime) -> tuple[bool, str, str]:
    """Returns (in window now, status text, window text). Outside the window is a warning only."""
    start, end = retailer.calling_window_start, retailer.calling_window_end
    if start is None or end is None:
        return True, "no window set", "any time"
    window = f"{start:%H:%M}-{end:%H:%M}"
    current = now.time()
    if start <= current <= end:
        return True, "in window now", window
    day = "today" if current < start else "tomorrow"
    return False, f"next at {start:%H:%M} {day}", window


def _recorded_status(retailer_id: str) -> tuple[bool, str]:
    """Reads earlier call outcomes: (asked not to be called, current status text)."""
    if outcomes.list_outcomes("do_not_call", retailer_id):
        return True, "asked not to be called"
    callbacks = [c for c in outcomes.list_outcomes("callbacks", retailer_id) if c.get("status") == "pending"]
    if callbacks:
        due_at = callbacks[0].get("due_at")
        when = datetime.fromisoformat(due_at).strftime("%d %b %H:%M") if due_at else callbacks[0].get("when_text", "")
        return False, f"callback {when}".strip()
    today = datetime.now().date().isoformat()
    calls = [c for c in outcomes.list_outcomes("calls", retailer_id) if c.get("started_at", "").startswith(today)]
    if calls:
        return False, f"called today: {calls[0].get('outcome', 'done')}"
    return False, "to call"


def _row(retailer: Retailer, score: float, now: datetime, store: DataStore, with_plan: bool) -> PlanRow:
    in_window, status_text, window = window_status(retailer, now)
    expected, suggestion = 0, None
    if with_plan:
        recs = build_recommendations(build_call_context(retailer.retailer_id, store), store)
        expected = sum(item.suggested_qty * item.price for item in recs.replenish)
        if recs.suggestion:
            suggestion = recs.suggestion.product
            if recs.suggestion.peer_area:
                suggestion += f" ({recs.suggestion.peer_count} shops in {recs.suggestion.peer_area})"
    return PlanRow(
        retailer_id=retailer.retailer_id,
        name=retailer.name,
        city=retailer.city,
        language=retailer.language,
        due_score=round(score, 2),
        priority=round(score * retailer.typical_order_value),
        typical_order_value=retailer.typical_order_value,
        calling_window=window,
        window_status=status_text,
        in_window=in_window,
        expected_value=expected,
        suggestion=suggestion,
        status="to call",
    )


def build_call_plan(store: DataStore | None = None, now: datetime | None = None) -> CallPlan:
    """Splits retailers into today's call queue (highest priority first) and those not called."""
    store = store or get_store()
    now = now or datetime.now()
    due, not_calling = [], []
    for retailer in store.retailers.values():
        score = due_score(retailer, store)
        asked_dnc, recorded = _recorded_status(retailer.retailer_id)
        if retailer.do_not_call or asked_dnc:
            row = _row(retailer, score, now, store, with_plan=False)
            row.status = "do not call"
            row.reason = "do-not-call flag in retailer preferences" if retailer.do_not_call else "asked not to be called on an earlier call"
            not_calling.append(row)
        elif score >= config.DUE_THRESHOLD:
            row = _row(retailer, score, now, store, with_plan=True)
            row.status = recorded
            due.append(row)
        else:
            row = _row(retailer, score, now, store, with_plan=False)
            row.status = "not due"
            row.reason = f"not due yet ({score:.0%} of buying cycle)"
            not_calling.append(row)
    due.sort(key=lambda row: (-row.priority, row.retailer_id))
    not_calling.sort(key=lambda row: (row.status != "do not call", -row.due_score, row.retailer_id))
    return CallPlan(due=due, not_calling=not_calling)


def main() -> None:
    plan = build_call_plan()
    print(f"Due today: {len(plan.due)}   Not calling: {len(plan.not_calling)}\n")
    for row in plan.due:
        print(
            f"{row.retailer_id}  {row.name:<28} {row.city:<12} score {row.due_score:.2f}  "
            f"priority {row.priority:>6.0f}  {row.window_status:<22} {row.status}"
        )
    print()
    for row in plan.not_calling[:10]:
        print(f"{row.retailer_id}  {row.name:<28} {row.reason}")


if __name__ == "__main__":
    main()
