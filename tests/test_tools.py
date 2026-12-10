import json
from datetime import datetime

import pytest

from app import config, outcomes
from app.agent import respond, script_language
from app.data import DataStore
from app.prompts import system_prompt
from app.session import CallSession
from app.tools import run_tool
from app.when import parse_when


@pytest.fixture(autouse=True)
def output_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)


@pytest.fixture
def store() -> DataStore:
    return DataStore.load()


def _session(store, predicate=lambda ctx: True, verified=True) -> CallSession:
    for retailer in store.retailers.values():
        if retailer.do_not_call:
            continue
        session = CallSession(retailer.retailer_id, store)
        if predicate(session.ctx):
            session.identity_verified = verified
            return session
    raise AssertionError("no retailer fits")


def _tool(session, name, **args):
    return run_tool(session, name, json.dumps(args))


def test_nothing_private_before_identity(store):
    session = _session(store, verified=False)
    prompt = system_prompt(session)
    for record in session.ctx.history:
        assert session.ctx.products[record.sku_id].name not in prompt
    assert "₹" not in prompt
    assert _tool(session, "find_product", product_text="parachute 500 ml", quantity=1)["error"] == "identity_not_verified"
    assert _tool(session, "verify_retailer", confirmed=True)["status"] == "verified"
    assert session.ctx.history[0].sku_id in system_prompt(session)


def test_wrong_person_ends_call(store):
    session = _session(store, verified=False)
    _tool(session, "verify_retailer", confirmed=False)
    assert session.ended and session.outcome == "wrong_person" and not session.identity_verified


def test_out_of_stock_gives_alternative_and_next_day_follow_up(store):
    session = _session(store, lambda ctx: ctx.stock.get("P006", 1) == 0 and ctx.stock.get("P008", 0) > 0)
    result = _tool(session, "find_product", product_text="saffola gold 1 litre", quantity=5, unit_said="piece")
    assert result["status"] == "unavailable"
    assert session.ctx.stock[result["alternative"]["sku_id"]] > 0
    callbacks = outcomes.list_outcomes("callbacks")
    assert len(callbacks) == 1 and callbacks[0]["kind"] == "product_update"
    assert datetime.fromisoformat(callbacks[0]["due_at"]).date() > session.started_at.date()
    assert _tool(session, "add_item", sku_id="P006", packs=5)["error"] == "out_of_stock"
    assert "product_unavailable" in session.flags and session.review_reasons


def test_box_quantity_is_clarified(store):
    session = _session(store, lambda ctx: ctx.stock.get("P001", 0) > 0)
    result = _tool(session, "find_product", product_text="parachute 500 ml", quantity=2, unit_said="box")
    assert result["status"] == "clarify" and not session.cart.lines


def test_second_clarification_escalates(store):
    session = _session(store, lambda ctx: ctx.stock.get("P001", 0) > 0)
    for _ in range(2):
        result = _tool(session, "find_product", product_text="parachute 500 ml", quantity=2, unit_said="box")
    assert result["status"] == "escalated"
    assert [t["kind"] for t in outcomes.list_outcomes("tickets")] == ["escalation"]
    assert session.review_reasons


def test_quantity_over_stock_refused(store):
    session = _session(store, lambda ctx: 0 < ctx.stock.get("P001", 0) < 500)
    stock = session.ctx.stock["P001"]
    result = _tool(session, "add_item", sku_id="P001", packs=stock + 5)
    assert result["error"] == "exceeds_stock" and result["available"] == stock
    assert not session.cart.lines


def test_confirm_needs_fresh_read_back(store):
    session = _session(store, lambda ctx: ctx.stock.get("P001", 0) >= 20)
    _tool(session, "add_item", sku_id="P001", packs=10)
    assert _tool(session, "confirm_order")["error"] == "read_back_needed"
    _tool(session, "read_back_order")
    _tool(session, "update_item", sku_id="P001", packs=15)
    assert _tool(session, "confirm_order")["error"] == "read_back_needed"
    _tool(session, "read_back_order")
    assert _tool(session, "confirm_order")["error"] == "await_yes"
    session.add_turn("retailer", "haan ji, confirm")
    assert _tool(session, "confirm_order")["ok"]
    [order] = outcomes.list_outcomes("orders")
    assert [(line["sku_id"], line["qty"]) for line in order["lines"]] == [("P001", 15)]
    assert _tool(session, "end_call", outcome="order_placed")["ok"]


def test_end_call_refuses_unconfirmed_order(store):
    session = _session(store, lambda ctx: ctx.stock.get("P001", 0) >= 20)
    _tool(session, "add_item", sku_id="P001", packs=10)
    assert _tool(session, "end_call", outcome="order_placed")["error"] == "not_confirmed"


def test_unclear_speech_asks_again_without_tools(store):
    session = _session(store)
    session.language = "hi-IN"
    for _ in range(config.UNCLEAR_LIMIT):
        reply = respond(session, "")
        assert reply.tools == [] and reply.text
    assert not session.tool_log and "unclear_speech" in session.flags


def test_do_not_call_and_sample_recorded(store):
    session = _session(store)
    suggestion = session.recs.suggestion
    assert _tool(session, "record_sample_request", sku_id=suggestion.sku_id)["ok"]
    assert not session.cart.lines
    _tool(session, "mark_do_not_call")
    assert outcomes.list_outcomes("do_not_call")[0]["retailer_id"] == session.retailer.retailer_id
    assert session.outcome == "do_not_call"


def test_script_language():
    assert script_language("जी, Parachute 500 ml", "hi-IN") == "hi-IN"
    assert script_language("जी, Parachute 500 ml", "mr-IN") == "mr-IN"
    assert script_language("சரி, Parachute", "ta-IN") == "ta-IN"
    assert script_language("Okay, 10 Parachute", "hi-IN") is None


@pytest.mark.parametrize("text, expected", [
    ("today after 5 pm", datetime(2026, 12, 10, 17, 0)),
    ("shaam 5 baje", datetime(2026, 12, 10, 17, 0)),
    ("tomorrow 11 am", datetime(2026, 12, 11, 11, 0)),
    ("kal isi samay", datetime(2026, 12, 11, 10, 30)),
    ("in 2 hours", datetime(2026, 12, 10, 12, 30)),
    ("jab free hounga", None),
])
def test_parse_when(text, expected):
    assert parse_when(text, datetime(2026, 12, 10, 10, 30)) == expected


def test_option_waits_for_the_retailers_choice(store):
    session = _session(store, lambda ctx: all(ctx.stock.get(sku, 0) > 0 for sku in ("P002", "P004", "P005")))
    session.add_turn("retailer", "parachute chhoti bottle 10 piece")
    assert _tool(session, "find_product", product_text="parachute chhoti bottle", quantity=10)["status"] == "clarify"
    assert _tool(session, "add_item", sku_id="P005", packs=10)["error"] == "ask_first"
    session.add_turn("retailer", "coconut oil wali, 200 ml")
    assert _tool(session, "add_item", sku_id="P002", packs=10)["ok"]


def test_suggestion_offered_before_read_back(store):
    session = _session(store, lambda ctx: ctx.stock.get("P001", 0) >= 20)
    _tool(session, "add_item", sku_id="P001", packs=10)
    assert _tool(session, "read_back_order")["error"] == "suggestion_first"
    assert _tool(session, "read_back_order")["ok"]


def test_safety_net_records_missed_requests(store):
    from app.agent import _safety_nets

    session = _session(store)
    _safety_nets(session, "10 percent extra discount chahiye", used_tools=[])
    _safety_nets(session, "mujhe dobara call mat karna", used_tools=[])
    assert [t["kind"] for t in outcomes.list_outcomes("tickets")] == ["discount_request"]
    assert outcomes.list_outcomes("do_not_call")


def test_quantity_taken_from_retailer_words_when_missing(store):
    session = _session(store, lambda ctx: ctx.stock.get("P001", 0) >= 20)
    session.add_turn("retailer", "Parachute 500 ml 10 piece bhej do")
    result = _tool(session, "find_product", product_text="parachute 500 ml")
    assert result["status"] == "resolved" and result["packs"] == 10
    session.add_turn("retailer", "Parachute 500 ml bhej do")
    assert _tool(session, "find_product", product_text="parachute 500 ml")["packs"] is None


def test_instead_of_count_wins():
    from app.tools import _stated_pieces

    assert _stated_pieces("Livon serum ke 33 ke badle 50 pack kar do") == 50
    assert _stated_pieces("Livon serum के 33 के बदले 50 कर दो") == 50
    assert _stated_pieces("15 पैक्स भेज दो") == 15
    assert _stated_pieces("Parachute 500 ml") is None


def test_repeat_order_adds_last_order_in_code(store):
    from app.agent import REPEAT_ORDER
    from app.tools import repeat_last_order

    assert REPEAT_ORDER.search("Same order repeat kar do")
    assert REPEAT_ORDER.search("वही ऑर्डर भेज दो")
    assert REPEAT_ORDER.search("Pichhla order hi bhej do")
    assert not REPEAT_ORDER.search("Saffola ke same rahenge")
    assert not REPEAT_ORDER.search("Pichhla order galat aaya tha")
    session = CallSession("R069", store)
    session.identity_verified = True
    first, second = session.recs.replenish[0], session.recs.replenish[1]
    reminder = f"Pichhli baar {session.ctx.products[first.sku_id].name} {first.last_qty} aur " \
               f"{session.ctx.products[second.sku_id].name} {second.last_qty} liye the."
    session.add_turn("agent", reminder, "hi-IN")
    result = repeat_last_order(session)
    in_cart = set(session.cart.lines)
    short = {s["sku_id"] for s in result["short_of_stock"]}
    # Only the products just named, each with last time's count or flagged as short of stock.
    assert in_cart | short == {first.sku_id, second.sku_id}
    for sku in in_cart:
        assert session.cart.lines[sku].qty == next(i.last_qty for i in session.recs.replenish if i.sku_id == sku)


def test_stt_hints_only_this_retailers_products(store):
    from app.voice import call_terms

    session = CallSession("R069", store)
    terms = call_terms(session.product_names())
    assert "Livon Serum" in terms and "Livon" in terms
    assert "Parachute Advansed Jasmine" not in terms



def test_order_read_out_without_the_tool_can_be_confirmed(store):
    session = _session(store, lambda ctx: len([s for s, n in ctx.stock.items() if n >= 10]) >= 2)
    skus = [sku for sku, n in session.ctx.stock.items() if n >= 10][:2]
    for sku in skus:
        session.cart.add(sku, 5)
    lines = " aur ".join(f"{line.product} {line.pack_size} ke 5 pieces" for line in session.cart.lines.values())
    session.add_turn("agent", f"Aapka order: {lines}. Kya yeh sahi hai?", "hi-IN")
    session.add_turn("retailer", "taaki woh bura na lage", "hi-IN")
    session.add_turn("agent", "Ji samajh gaya. Kya aap order confirm karte hain?", "hi-IN")
    session.add_turn("retailer", "haan haan, confirm kar do", "hi-IN")
    assert _tool(session, "confirm_order")["ok"]
    assert session.cart.state == "confirmed"


def test_spoken_read_back_needs_a_yes(store):
    session = _session(store, lambda ctx: any(n >= 10 for n in ctx.stock.values()))
    sku = next(sku for sku, n in session.ctx.stock.items() if n >= 10)
    session.cart.add(sku, 5)
    line = next(iter(session.cart.lines.values()))
    session.add_turn("agent", f"Aapka order: {line.product} ke 5 pieces. Sahi hai?", "hi-IN")
    session.add_turn("retailer", "nahi ruko, 8 kar do", "hi-IN")
    assert not _tool(session, "confirm_order")["ok"]
