from datetime import datetime

import pytest

from app import config, outcomes
from app.data import DataStore, build_call_context
from app.order import CONFIRMED, DRAFT, READ_BACK, Order
from app.planner import build_call_plan, due_score
from app.recommender import build_recommendations, peer_counts, suggested_qty


@pytest.fixture
def store() -> DataStore:
    return DataStore.load()


@pytest.fixture(autouse=True)
def output_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    return tmp_path


def _in_stock(ctx, minimum=20):
    return next(sku for sku, units in sorted(ctx.stock.items()) if units >= minimum)


# Planner

def test_do_not_call_is_skipped(store):
    plan = build_call_plan(store, datetime(2026, 12, 10, 11, 0))
    due_ids = {row.retailer_id for row in plan.due}
    blocked = {row.retailer_id: row.reason for row in plan.not_calling if row.status == "do not call"}
    assert "R001" not in due_ids
    assert "R001" in blocked and "do-not-call" in blocked["R001"]


def test_due_list_sorted_by_priority(store):
    plan = build_call_plan(store, datetime(2026, 12, 10, 11, 0))
    priorities = [row.priority for row in plan.due]
    assert priorities == sorted(priorities, reverse=True)
    assert all(row.due_score >= config.DUE_THRESHOLD for row in plan.due)
    assert len(plan.due) == 27


def test_due_score_uses_most_recent_order(store):
    retailer = store.get_retailer("R002")
    days = min(record.days_since_last_order for record in store.get_history("R002"))
    assert due_score(retailer, store) == pytest.approx(days / retailer.purchase_frequency_days)


def test_do_not_call_recorded_on_a_call_moves_retailer_out(store):
    plan = build_call_plan(store)
    first = plan.due[0].retailer_id
    outcomes.save("do_not_call", {"retailer_id": first})
    plan = build_call_plan(store)
    assert first not in {row.retailer_id for row in plan.due}
    assert first in {row.retailer_id for row in plan.not_calling}


# Recommender

def test_suggested_qty_capped_at_stock():
    assert suggested_qty(avg_monthly_qty=30, purchase_frequency_days=30, stock=7) == 7
    assert suggested_qty(avg_monthly_qty=1, purchase_frequency_days=7, stock=50) == 1


def test_replenishment_never_out_of_stock(store):
    for retailer_id in store.retailers:
        ctx = build_call_context(retailer_id, store)
        recs = build_recommendations(ctx, store)
        for item in recs.replenish:
            assert 0 < item.suggested_qty <= ctx.stock[item.sku_id]


def test_suggestion_in_stock_and_not_replenished(store):
    for retailer_id in store.retailers:
        ctx = build_call_context(retailer_id, store)
        recs = build_recommendations(ctx, store)
        if recs.suggestion:
            assert ctx.stock[recs.suggestion.sku_id] > 0
            assert recs.suggestion.sku_id not in {item.sku_id for item in recs.replenish}


def test_peer_count_matches_data(store):
    retailer = store.get_retailer("R002")
    sku = "P016"
    expected = sum(
        1 for other in store.retailers.values()
        if other.retailer_id != "R002" and other.city == retailer.city
        and any(record.sku_id == sku for record in store.get_history(other.retailer_id))
    )
    assert peer_counts("R002", sku, store)[0] == expected


def test_peer_count_falls_back_to_state(store):
    for retailer_id in store.retailers:
        ctx = build_call_context(retailer_id, store)
        suggestion = build_recommendations(ctx, store).suggestion
        if not suggestion:
            continue
        city, state = peer_counts(retailer_id, suggestion.sku_id, store)
        if city >= config.SOCIAL_PROOF_MIN_PEERS:
            assert (suggestion.peer_area, suggestion.peer_count) == (ctx.retailer.city, city)
        elif state >= config.SOCIAL_PROOF_MIN_PEERS:
            assert (suggestion.peer_area, suggestion.peer_count) == (ctx.retailer.state, state)
        else:
            assert suggestion.peer_area is None and suggestion.proof_line is None


# Order

def test_order_value_uses_billing_price(store):
    ctx = build_call_context("R002", store)
    order = Order(ctx, "CALL-TEST")
    sku = _in_stock(ctx)
    order.add(sku, 3)
    assert order.total == 3 * store.get_product(sku).price


def test_invalid_sku_and_qty_refused(store):
    order = Order(build_call_context("R002", store), "CALL-TEST")
    assert order.add("P999", 1)["error"] == "unknown_sku"
    assert order.add("P001", 0)["error"] in {"below_moq", "out_of_stock"}
    assert order.add("P001", 2.5)["error"] in {"invalid_qty", "out_of_stock"}


def test_qty_over_stock_refused(store):
    ctx = build_call_context("R002", store)
    sku = _in_stock(ctx)
    result = Order(ctx, "CALL-TEST").add(sku, ctx.stock[sku] + 1)
    assert result["error"] == "exceeds_stock" and result["available"] == ctx.stock[sku]


def test_same_sku_needs_add_or_replace(store):
    ctx = build_call_context("R002", store)
    sku = _in_stock(ctx)
    order = Order(ctx, "CALL-TEST")
    order.add(sku, 5)
    assert order.add(sku, 3)["error"] == "already_in_cart"
    order.add(sku, 3, mode="add")
    assert order.lines[sku].qty == 8
    order.add(sku, 4, mode="replace")
    assert order.lines[sku].qty == 4


def test_change_after_read_back_returns_to_draft(store):
    ctx = build_call_context("R002", store)
    sku = _in_stock(ctx)
    order = Order(ctx, "CALL-TEST")
    order.add(sku, 10)
    order.read_back()
    assert order.state == READ_BACK
    order.update(sku, 15)
    assert order.state == DRAFT
    assert order.confirm(store)["error"] == "read_back_needed"


def test_confirm_refuses_without_read_back(store):
    ctx = build_call_context("R002", store)
    order = Order(ctx, "CALL-TEST")
    order.add(_in_stock(ctx), 2)
    assert order.confirm(store)["error"] == "read_back_needed"


def test_confirm_reserves_stock(store):
    ctx = build_call_context("R002", store)
    sku = _in_stock(ctx)
    before = store.get_stock(ctx.distributor_id, sku)
    order = Order(ctx, "CALL-TEST")
    order.add(sku, 2)
    order.read_back()
    result = order.confirm(store)
    assert result["ok"] and order.state == CONFIRMED and result["order_id"]
    assert store.get_stock(ctx.distributor_id, sku) == before - 2
    assert order.confirm(store)["order_id"] == result["order_id"]


def test_confirm_refuses_if_live_stock_dropped(store):
    ctx = build_call_context("R002", store)
    first, second = sorted(sku for sku, units in ctx.stock.items() if units >= 20)[:2]
    order = Order(ctx, "CALL-TEST")
    order.add(first, 5)
    order.add(second, 10)
    order.read_back()
    first_before = store.get_stock(ctx.distributor_id, first)
    # Another call takes most of the second SKU's stock before this one confirms.
    store.reserve_stock(ctx.distributor_id, second, store.get_stock(ctx.distributor_id, second) - 3)
    result = order.confirm(store)
    assert result["error"] == "stock_changed" and result["available"] == 3
    assert order.state == DRAFT
    assert store.get_stock(ctx.distributor_id, first) == first_before


# Outcomes

def test_outcomes_saved_and_summarised(store):
    ctx = build_call_context("R002", store)
    order = Order(ctx, "CALL-TEST")
    order.add(_in_stock(ctx), 2)
    order.read_back()
    order.confirm(store)
    outcomes.save("orders", order.record())
    outcomes.save("orders", order.record())
    outcomes.save("calls", {"retailer_id": "R002", "review_needed": True})
    summary = outcomes.summary()
    assert summary["orders"] == 1 and summary["order_value"] == order.total
    assert summary["needs_review"] == 1
