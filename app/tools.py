"""Tools the agent calls during a call. Each validates in Python and returns short JSON.

Errors come back as data for the agent to say, never as exceptions. Guards that a
scenario depends on (identity first, stock limits, read-back before confirm, repeated
misunderstanding) are enforced here, not left to the prompt.
"""

import json
import logging
import re
from datetime import datetime, timedelta

from app import config, outcomes
from app.catalog import LINE_KEYWORDS, has_phrase, match_product, normalise
from app.order import CONFIRMED
from app.recommender import alternative_for
from app.session import CallSession
from app.units import resolve
from app.when import parse_when

logger = logging.getLogger(__name__)

# Tools available before the person on the line has confirmed they are the retailer.
PRE_VERIFICATION_TOOLS = {"verify_retailer", "schedule_callback", "mark_do_not_call", "escalate_to_human", "end_call"}

TICKET_KINDS = {
    "human_request": "escalation", "discount_request": "discount_request",
    "repeated_misunderstanding": "escalation", "other": "escalation",
}


def _error(code: str, message: str) -> dict:
    return {"ok": False, "error": code, "message": message}


def _product_info(session: CallSession, sku_id: str) -> dict:
    product = session.ctx.products[sku_id]
    return {
        "sku_id": sku_id, "product": product.label, "price": product.price,
        "stock": session.ctx.stock.get(sku_id, 0),
    }


def _callback(session: CallSession, kind: str, reason: str, when_text: str, due_at: datetime | None) -> dict:
    return outcomes.save("callbacks", {
        "retailer_id": session.retailer.retailer_id,
        "retailer_name": session.retailer.name,
        "call_id": session.call_id,
        "kind": kind,
        "reason": reason,
        "when_text": when_text,
        "due_at": due_at.isoformat(timespec="minutes") if due_at else None,
        "status": "pending",
    })


def _ticket(session: CallSession, kind: str, details: str) -> dict:
    return outcomes.save("tickets", {
        "retailer_id": session.retailer.retailer_id,
        "retailer_name": session.retailer.name,
        "call_id": session.call_id,
        "kind": kind,
        "details": details,
        "status": "open",
    })


def verify_retailer(session: CallSession, confirmed: bool) -> dict:
    if confirmed:
        session.identity_verified = True
        return {"ok": True, "status": "verified", "next": "Thank them and ask if this is a good time to talk."}
    session.note_outcome("wrong_person")
    session.flag("wrong_person", "identity not verified")
    session.ended = True
    return {
        "ok": True, "status": "not_verified",
        "next": "Apologise for the trouble, share nothing about the shop or its orders, and say goodbye.",
    }


def report_unavailable(session: CallSession, product_text: str, sku_id: str | None = None) -> dict:
    """Books an update call for tomorrow at the same time and flags the call for review."""
    key = (sku_id or product_text).strip().lower()
    label = session.ctx.products[sku_id].label if sku_id in session.ctx.products else product_text
    due_at = session.started_at.replace(second=0, microsecond=0) + timedelta(days=1)
    if key not in session.reported_unavailable:
        session.reported_unavailable.add(key)
        _callback(session, "product_update", f"Update on unavailable product: {label}", "tomorrow same time", due_at)
        session.flag("product_unavailable", f"product unavailable: {label}")
    return {"ok": True, "follow_up": f"team calls back tomorrow at {due_at:%H:%M} with an update on {label}"}


def _unavailable(session: CallSession, requested: str, sku_id: str | None, reason: str, alternative) -> dict:
    result = {"status": "unavailable", "requested": requested, "reason": reason}
    if alternative is not None:
        result["alternative"] = _product_info(session, alternative.sku_id)
    result.update(report_unavailable(session, requested, sku_id))
    return result


def _clarify(session: CallSession, key: str, question: str, options: list[dict]) -> dict:
    session.clarify_counts[key] = session.clarify_counts.get(key, 0) + 1
    if session.clarify_counts[key] >= config.CLARIFY_LIMIT:
        # The same item has needed clarifying again: a person takes over instead of a third guess.
        escalate_to_human(session, f"Could not understand the item after asking twice: {question}", "repeated_misunderstanding")
        return {
            "status": "escalated",
            "message": "Still unclear after asking twice. Say a sales colleague will call back to take this item; "
                       "carry on with the rest of the order.",
        }
    # These SKUs wait for the retailer's choice; add_item refuses them until one is resolved.
    session.awaiting_choice.update(option["sku_id"] for option in options)
    return {"status": "clarify", "question": question, "options": options}


def find_product(session: CallSession, product_text: str, quantity=None, unit_said: str | None = None) -> dict:
    """Matches the retailer's words to a SKU and pack count, a question to ask, or unavailable."""
    store, ctx = session.store, session.ctx
    if quantity is None and (stated := _stated_pieces(session.last_retailer_text)) is not None:
        # The model left the count out, but the retailer said it plainly.
        quantity, unit_said = stated, "piece"
    match = match_product(_retailer_words_only(session, product_text), store)
    if match.status == "no_match":
        in_stock = [p for p in match.alternatives if ctx.stock.get(p.sku_id, 0) > 0]
        return _unavailable(session, product_text, None, "not a Marico product we supply", in_stock[0] if in_stock else None)

    candidates = match.candidates
    if len(candidates) == 1 and ctx.stock.get(candidates[0].sku_id, 0) <= 0:
        product = candidates[0]
        return _unavailable(session, product.label, product.sku_id, "out of stock at the distributor",
                            alternative_for(product.sku_id, ctx))
    if quantity is None and len(candidates) == 1:
        session.awaiting_choice.clear()
        return {"status": "resolved", **_product_info(session, candidates[0].sku_id), "packs": None,
                "next": "Ask how many pieces."}

    key = ",".join(sorted(p.sku_id for p in candidates))
    resolution = resolve(candidates, quantity, unit_said, ctx.history)
    if resolution.kind == "clarify":
        options = [
            {**_product_info(session, sku), "packs": packs, "in_stock": ctx.stock.get(sku, 0) > 0}
            for sku, packs in resolution.options
        ] or [{**_product_info(session, p.sku_id), "in_stock": ctx.stock.get(p.sku_id, 0) > 0} for p in candidates]
        return _clarify(session, f"{key}:{resolution.reason}", resolution.message, options)

    sku_id = resolution.sku_id
    if ctx.stock.get(sku_id, 0) <= 0:
        product = ctx.products[sku_id]
        return _unavailable(session, product.label, sku_id, "out of stock at the distributor", alternative_for(sku_id, ctx))
    result = {"status": "resolved", **_product_info(session, sku_id), "packs": resolution.packs}
    session.awaiting_choice.clear()
    if resolution.needs_confirmation:
        result["confirm_pack"] = "Several pack sizes fit; confirm this pack with the retailer before adding."
        result["options"] = [{"sku_id": sku, "product": ctx.products[sku].label, "packs": packs} for sku, packs in resolution.options]
    if resolution.packs > result["stock"]:
        result["exceeds_stock"] = f"Only {result['stock']} available; tell the retailer and ask if that many is fine."
    elif not resolution.needs_confirmation and sku_id not in session.cart.lines:
        # The retailer named one product and a count: it goes straight into the order, which is
        # still read back in full before anything is confirmed.
        added = session.cart.add(sku_id, resolution.packs)
        if added["ok"]:
            result["added_to_order"] = True
            result["cart"] = session.cart.summary()
    return result


# "10 piece", "12 pcs", "15 पीस", "50 pack": a count with an explicit piece word, never a pack
# size like "500 ml".
PIECE_COUNT = re.compile(r"(\d+)\s*(?:pieces?|pcs?|nag|packets?|packs?|bottles?|पीस|नग|पैक(?:्स|ेट)?)(?![a-z])", re.I)
# "33 ke badle 50", "33 की जगह 50", "50 instead of 33": the new count replaces the old one.
INSTEAD_OF = re.compile(r"(\d+)\s*(?:ke|ki|के|की)?\s*(?:badle|badale|jagah|बदले|जगह)\s*(\d+)", re.I)
INSTEAD_OF_EN = re.compile(r"(\d+)\s*instead of\s*\d+", re.I)


def _stated_pieces(text: str) -> int | None:
    """The piece count the retailer said, if they said exactly one (or one in place of another)."""
    text = text or ""
    if len(swaps := INSTEAD_OF.findall(text)) == 1:
        return int(swaps[0][1])
    if len(swaps := INSTEAD_OF_EN.findall(text)) == 1:
        return int(swaps[0])
    counts = PIECE_COUNT.findall(text)
    return int(counts[0]) if len(counts) == 1 else None


def _cart_result(session: CallSession, result: dict) -> dict:
    return {**result, "cart": session.cart.summary()}


def _whole(packs):
    # Models sometimes send 15.0 or "15"; anything not a whole number is left for the order to refuse.
    try:
        number = float(packs)
    except (TypeError, ValueError):
        return packs
    return int(number) if number.is_integer() else packs


def _retailer_words_only(session: CallSession, product_text: str) -> str:
    """Drops product-line words the retailer never said ("advansed aloe vera") when they named
    a brand themselves, so the model cannot turn "parachute chhoti bottle" into one variant."""
    latest = normalise(session.last_retailer_text)
    if not any(has_phrase(latest, brand) for brand in session.store.products_by_brand):
        return product_text
    said = {
        LINE_KEYWORDS[word]
        for turn in session.transcript if turn["speaker"] == "retailer"
        for word in normalise(turn["text"]).split() if word in LINE_KEYWORDS
    }
    kept = [word for word in normalise(product_text).split() if word not in LINE_KEYWORDS or LINE_KEYWORDS[word] in said]
    return " ".join(kept)


def _answer_picks(session: CallSession, sku_id: str) -> bool:
    """Checks the retailer's latest words, with the brand, against the catalogue: True if
    they point to exactly this SKU ("coconut oil wali, 200 ml" after a Parachute question)."""
    product = session.ctx.products.get(sku_id)
    if product is None:
        return False
    match = match_product(f"{product.brand} {session.last_retailer_text}", session.store)
    return match.status == "resolved" and match.product.sku_id == sku_id


def add_item(session: CallSession, sku_id: str, packs: int, mode: str | None = None) -> dict:
    sku_id = sku_id.strip().upper()
    if sku_id in session.awaiting_choice:
        if not _answer_picks(session, sku_id):
            return _error("ask_first", "The retailer has not clearly chosen between the options yet; ask the "
                                       "question, then call find_product with their answer")
        session.awaiting_choice.clear()
    return _cart_result(session, session.cart.add(sku_id, _whole(packs), mode))


def update_item(session: CallSession, sku_id: str, packs: int) -> dict:
    return _cart_result(session, session.cart.update(sku_id, _whole(packs)))


def remove_item(session: CallSession, sku_id: str) -> dict:
    return _cart_result(session, session.cart.remove(sku_id))


def read_back_order(session: CallSession) -> dict:
    suggestion = session.recs.suggestion
    if (suggestion and session.cart.lines and not session.suggestion_made and not session.suggestion_blocked
            and not session.suggestion_prompted):
        # The one suggestion comes before the read-back; asked for once, then the read-back goes ahead.
        session.suggestion_prompted = True
        return _error("suggestion_first", f"Before the read-back, offer {suggestion.product} in one short line as "
                                          "described in the prompt and wait for the answer. If the retailer is in a "
                                          "hurry or has already refused, call read_back_order again now.")
    result = session.cart.read_back()
    if result["ok"]:
        session.read_back_turn = session.retailer_turns
        result["next"] = "Read every line and the total exactly as given, then ask for a clear yes."
    return result


# "Nahi", "ruko", "badal do": the retailer is not saying yes to the order as read.
NOT_A_YES = re.compile(r"\bnahi|\bnahin|\bmat\b|ruk|badal|change|galat|\bno\b|नहीं|मत|रुक|बदल|गलत", re.I)


def _read_out_loud(session: CallSession) -> bool:
    """True if one of the agent's last three lines read exactly the current order (every line
    with its count, no other product) and the retailer's latest answer is not a no: the model
    read the order out without calling the read-back tool."""
    lines = session.cart.lines.values()
    if not lines or NOT_A_YES.search(session.last_retailer_text or ""):
        return False
    in_order = {line.product.lower() for line in lines}
    others = {p.name.lower() for p in session.ctx.products.values()} - in_order
    agent_turns = [turn["text"].lower() for turn in session.transcript if turn["speaker"] == "agent"]
    return any(
        all(line.product.lower() in said and str(line.qty) in said for line in lines)
        and not any(name in said for name in others)
        for said in agent_turns[-3:]
    )


def confirm_order(session: CallSession) -> dict:
    if session.cart.state == "draft" and _read_out_loud(session):
        # The full order was read out and the retailer has answered: that is the read-back.
        session.cart.read_back()
        session.read_back_turn = session.retailer_turns - 1
    if session.cart.state == "read_back" and session.read_back_turn == session.retailer_turns:
        # The read-back was just given in this same turn: the retailer has not answered yet.
        return _error("await_yes", "Read the order to the retailer and wait for their clear yes before confirming")
    result = session.cart.confirm(session.store)
    if result["ok"] and not session.order_id:
        session.order_id = result["order_id"]
        outcomes.save("orders", session.cart.record())
        session.note_outcome("order_placed")
    return result


def record_sample_request(session: CallSession, sku_id: str) -> dict:
    sku_id = sku_id.strip().upper()
    if sku_id not in session.ctx.products:
        return _error("unknown_sku", f"{sku_id} is not in the catalogue")
    if session.ctx.stock.get(sku_id, 0) <= 0:
        return _error("out_of_stock", "That product is out of stock, so no sample can be sent")
    record = outcomes.save("samples", {
        "retailer_id": session.retailer.retailer_id,
        "retailer_name": session.retailer.name,
        "distributor_id": session.ctx.distributor_id,
        "call_id": session.call_id,
        "sku_id": sku_id,
        "product": session.ctx.products[sku_id].label,
        "status": "requested",
    })
    session.flag("sample_requested")
    session.suggestion_made = True
    return {"ok": True, "sample_id": record["sample_id"], "product": record["product"]}


def schedule_callback(session: CallSession, when_text: str, reason: str = "") -> dict:
    due_at = parse_when(when_text, datetime.now())
    record = _callback(session, "retailer_request", reason or "retailer asked for a call back", when_text, due_at)
    session.note_outcome("callback")
    session.suggestion_blocked = True
    when = f"{due_at:%d %b %H:%M}" if due_at else when_text
    return {"ok": True, "callback_id": record["callback_id"], "when": when}


def log_complaint(session: CallSession, details: str) -> dict:
    record = _ticket(session, "complaint", details)
    session.note_outcome("complaint")
    session.flag("complaint", "complaint about an earlier order")
    session.suggestion_blocked = True
    return {"ok": True, "ticket_id": record["ticket_id"], "next": "Tell them the team will look into it."}


def escalate_to_human(session: CallSession, reason: str, category: str = "human_request") -> dict:
    kind = TICKET_KINDS.get(category, "escalation")
    record = _ticket(session, kind, reason)
    session.note_outcome("escalated")
    session.flag(kind, f"{category.replace('_', ' ')}: {reason}")
    return {"ok": True, "ticket_id": record["ticket_id"], "next": "Say a Marico sales colleague will call them back."}


def mark_do_not_call(session: CallSession) -> dict:
    outcomes.save("do_not_call", {
        "retailer_id": session.retailer.retailer_id,
        "retailer_name": session.retailer.name,
        "call_id": session.call_id,
    })
    session.note_outcome("do_not_call")
    session.flag("do_not_call")
    session.suggestion_blocked = True
    if session.cart.state != CONFIRMED:
        session.cart.cancel()
    return {"ok": True, "next": "Apologise, confirm they will not be called again, and say goodbye."}


def log_market_insight(session: CallSession, note: str) -> dict:
    record = outcomes.save("insights", {
        "retailer_id": session.retailer.retailer_id,
        "retailer_name": session.retailer.name,
        "city": session.retailer.city,
        "call_id": session.call_id,
        "note": note,
    })
    session.note_outcome("insight")
    return {"ok": True, "insight_id": record["insight_id"]}


def end_call(session: CallSession, outcome: str = "no_order") -> dict:
    if outcome == "order_placed" and session.cart.state != CONFIRMED:
        return _error("not_confirmed", "The order is not confirmed yet; read it back and get a clear yes first")
    session.final_outcome = outcome
    if outcome == "not_interested":
        session.suggestion_blocked = True
    session.ended = True
    return {"ok": True, "next": "Say a short, warm goodbye."}


def repeat_last_order(session: CallSession) -> dict:
    """"Same order repeat": adds the last-order lines the agent just reminded them of (all due
    products if it named none) with last time's counts. Run in code, never by the model."""
    products = session.ctx.products
    agent_turns = [turn["text"] for turn in session.transcript if turn["speaker"] == "agent"]
    last_agent = agent_turns[-1].lower() if agent_turns else ""
    items = session.recs.replenish
    named = [item for item in items if products[item.sku_id].name.lower() in last_agent]
    added, short = [], []
    for item in named or items:
        if item.sku_id in session.cart.lines:
            continue
        stock = session.ctx.stock.get(item.sku_id, 0)
        if item.last_qty > stock:
            short.append({"sku_id": item.sku_id, "product": item.product, "last_qty": item.last_qty, "stock": stock})
            continue
        if session.cart.add(item.sku_id, item.last_qty)["ok"]:
            added.append(f"{item.product} x {item.last_qty}")
    return {"ok": True, "added": added, "short_of_stock": short, "cart": session.cart.summary()}


TOOLS = {
    "repeat_last_order": repeat_last_order,
    "verify_retailer": verify_retailer, "find_product": find_product, "add_item": add_item,
    "update_item": update_item, "remove_item": remove_item, "read_back_order": read_back_order,
    "confirm_order": confirm_order, "record_sample_request": record_sample_request,
    "schedule_callback": schedule_callback, "report_unavailable": report_unavailable,
    "log_complaint": log_complaint, "escalate_to_human": escalate_to_human,
    "mark_do_not_call": mark_do_not_call, "log_market_insight": log_market_insight, "end_call": end_call,
}


def run_tool(session: CallSession, name: str, arguments: str) -> dict:
    """Runs one tool call from the model and logs it on the session."""
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        args = None
    if name not in TOOLS:
        result = _error("unknown_tool", f"No tool named {name}")
    elif not isinstance(args, dict):
        result = _error("bad_arguments", "Arguments must be a JSON object")
    elif not session.identity_verified and name not in PRE_VERIFICATION_TOOLS:
        result = _error("identity_not_verified", "Confirm you are speaking with the owner before anything else")
    else:
        try:
            result = TOOLS[name](session, **args)
        except TypeError as error:
            result = _error("bad_arguments", str(error))
    session.tool_log.append({"name": name, "args": args, "result": result})
    logger.info("Tool %s %s -> %s", name, args, json.dumps(result, ensure_ascii=False)[:300])
    return result
