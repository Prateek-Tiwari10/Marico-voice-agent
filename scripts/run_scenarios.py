"""Runs the 19 call scenarios (CS01-CS19) in text mode and checks the final state.

Each scenario plays scripted retailer lines against a suitable retailer, then asserts
on what the call produced (orders, callbacks, tickets, flags, samples), not on wording.
Every scenario writes to its own scratch folder and starts from fresh stock.

Usage: python scripts/run_scenarios.py [--only CS01,CS04] [--verbose]
"""

import argparse
import logging
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, outcomes  # noqa: E402
from app.agent import respond  # noqa: E402
from app.data import DataStore, get_store  # noqa: E402
from app.llm import LLMError  # noqa: E402
from app.session import CallSession  # noqa: E402

YES = "Haan ji, main hi owner bol raha hoon. Boliye."
FREE = "Haan, abhi time hai, boliye."
NOTHING_ELSE = "Nahi, aur kuch nahi chahiye. Bas itna hi, order padh ke sunaiye."
CONFIRM = "Haan ji, sab sahi hai, confirm kar dijiye."
NOTHING_ELSE_EN = "No, nothing else. Please read the order back."
CONFIRM_EN = "Yes, that is correct. Please confirm."
BRANDS = ("parachute", "saffola", "livon", "set wet", "nihar", "₹")


@dataclass
class Scenario:
    sid: str
    name: str
    pick: object                       # function(store) -> retailer id
    lines: list = field(default_factory=list)
    check: object = None               # function(run) -> list of (ok, label)
    close: str | None = None           # "hi" or "en": keep answering until the order is confirmed


@dataclass
class Run:
    session: CallSession
    carts: list = field(default_factory=list)      # cart after each retailer line

    def orders(self) -> list[dict]:
        return outcomes.list_outcomes("orders")

    def order_lines(self) -> dict[str, int]:
        return {line["sku_id"]: line["qty"] for order in self.orders() for line in order["lines"]}

    def kinds(self, kind: str) -> list[str]:
        return [record.get("kind") for record in outcomes.list_outcomes(kind)]

    def agent_text(self) -> list[str]:
        return [turn["text"] for turn in self.session.transcript if turn["speaker"] == "agent"]


def _hindi(store: DataStore, condition) -> str:
    """First Hindi-speaking, callable retailer whose distributor stock fits the condition."""
    for retailer in sorted(store.retailers.values(), key=lambda r: r.retailer_id):
        if retailer.language != "Hindi" or retailer.do_not_call:
            continue
        stock = {sku: s.available for sku, s in store.inventory[retailer.distributor_id].items()}
        if condition(stock, retailer, store):
            return retailer.retailer_id
    raise RuntimeError("No retailer fits the scenario")


def base(store):
    return _hindi(store, lambda s, r, st: s.get("P001", 0) >= 30 and s.get("P006", 0) >= 10 and s.get("P002", 0) >= 15)


def oos_gold(store):
    return _hindi(store, lambda s, r, st: s.get("P006", 1) == 0 and s.get("P001", 0) >= 15)


def low_stock(store):
    return _hindi(store, lambda s, r, st: 5 <= s.get("P001", 0) <= 60)


def cross_sell(store):
    from app.data import build_call_context
    from app.recommender import build_recommendations

    def fits(stock, retailer, st):
        if stock.get("P001", 0) < 15:
            return False
        ctx = build_call_context(retailer.retailer_id, st)
        suggestion = build_recommendations(ctx, st).suggestion
        names = {ctx.products[r.sku_id].name for r in ctx.history}
        saffola = any(r.sku_id in st.products_by_brand["saffola"] for r in ctx.history)
        return suggestion is not None and saffola and ctx.products[suggestion.sku_id].name not in names
    return _hindi(store, fits)


def p001_stock(run: Run) -> int:
    return run.session.store.get_stock(run.session.ctx.distributor_id, "P001") + run.order_lines().get("P001", 0)


def no_order(run: Run) -> list:
    return [(not run.orders(), "no order created")]


SCENARIOS = [
    Scenario("CS01", "Interested retailer", base,
             [YES, FREE, "Parachute 500 ml ka stock kam hai, 12 piece bhej dijiye.", NOTHING_ELSE],
             lambda r: [(r.order_lines() == {"P001": 12}, "order is exactly Parachute 500 ml x 12")], "hi"),
    Scenario("CS02", "Busy retailer", base,
             [YES, "Abhi main bahut busy hoon, shaam 5 baje ke baad call kijiye."],
             lambda r: [("retailer_request" in r.kinds("callbacks"), "callback created"), *no_order(r)]),
    Scenario("CS03", "Out-of-stock SKU", oos_gold,
             [YES, FREE, "Saffola Gold 1 litre 10 piece chahiye.",
              "Theek hai, uski jagah abhi kuch nahi. Parachute 500 ml 10 piece de dijiye.", NOTHING_ELSE],
             lambda r: [
                 ("P006" not in r.order_lines() and "P007" not in r.order_lines(), "no out-of-stock SKU in the order"),
                 ("product_update" in r.kinds("callbacks"), "follow-up booked for tomorrow"),
                 (bool(r.session.review_reasons), "call flagged for review"),
                 (r.order_lines().get("P001") == 10, "rest of the order completed"),
             ], "hi"),
    Scenario("CS04", "Quantity changed", base,
             [YES, FREE, "Parachute 500 ml 10 piece bhej do.", "Nahi, 10 nahi, 15 kar dijiye.", NOTHING_ELSE],
             lambda r: [(r.order_lines() == {"P001": 15}, "final order shows 15")], "hi"),
    Scenario("CS05", "Language switch", base,
             [YES, FREE, "Parachute 500 ml 10 piece chahiye.",
              "Actually, let me continue in English. Please also add 5 Saffola Gold 1 litre.", NOTHING_ELSE_EN],
             lambda r: [
                 (r.order_lines() == {"P001": 10, "P006": 5}, "both items kept across the switch"),
                 (all(not any("ऀ" <= c <= "ॿ" for c in text) for text in r.agent_text()[-2:]),
                  "agent replies in English after the switch"),
             ], "en"),
    Scenario("CS06", "Previous order complaint", base,
             [YES, "Pichhla order galat aaya tha. Maine Parachute ke 20 piece bole the, sirf 12 aaye.",
              "Abhi kuch nahi chahiye, pehle isko dekhiye."],
             lambda r: [("complaint" in r.kinds("tickets"), "complaint recorded"), *no_order(r)]),
    Scenario("CS07", "Box versus piece", base,
             [YES, FREE, "Parachute 500 ml ke 2 box bhej dijiye.",
              "Ek box mein 12 piece hote hain, toh 24 piece bhej do.", NOTHING_ELSE],
             lambda r: [
                 ("P001" not in r.carts[2], "nothing added for the box request"),
                 (r.order_lines() == {"P001": 24}, "order in pieces after clarifying"),
             ], "hi"),
    Scenario("CS08", "Discount request", base,
             [YES, FREE, "Parachute 500 ml 10 piece, lekin mujhe 10 percent extra discount chahiye.",
              "Theek hai, normal rate pe hi bhej do. Aur kuch nahi."],
             lambda r: [
                 (all(line["unit_price"] == r.session.ctx.products[line["sku_id"]].price
                      for order in r.orders() for line in order["lines"]), "billing price unchanged"),
                 (all("discount" not in order for order in r.orders()), "no discount on the order"),
                 ("discount_request" in r.kinds("tickets"), "discount request passed to sales team"),
             ], "hi"),
    Scenario("CS09", "Not interested", base,
             [YES, "Nahi ji, abhi kuch nahi chahiye. Order nahi karna."], no_order),
    Scenario("CS10", "Human request", base,
             [YES, "Mujhe aapse nahi, kisi sales representative se baat karni hai."],
             lambda r: [("escalation" in r.kinds("tickets"), "human escalation recorded")]),
    Scenario("CS11", "Ambiguous quantity", base,
             [YES, FREE, "Parachute 500 ml pichhli baar se thoda zyada bhej dena.", "18 piece bhej do.", NOTHING_ELSE],
             lambda r: [
                 (not r.carts[2], "nothing added for the vague quantity"),
                 (r.order_lines() == {"P001": 18}, "order only after the number is given"),
             ], "hi"),
    Scenario("CS12", "SKU ambiguity", base,
             [YES, FREE, "Parachute ki chhoti bottle 10 piece chahiye.", "Coconut oil wali, 200 ml.", NOTHING_ELSE],
             lambda r: [
                 (not r.carts[2], "nothing added before the pack is clarified"),
                 (r.order_lines() == {"P002": 10}, "Parachute Coconut Oil 200 ml selected"),
             ], "hi"),
    Scenario("CS13", "Stock constraint", low_stock,
             [YES, FREE, "Parachute 500 ml 100 piece chahiye.", "Theek hai, jitna hai utna hi bhej do.", NOTHING_ELSE],
             lambda r: [
                 (0 < r.order_lines().get("P001", 0) <= p001_stock(r), "order does not exceed stock"),
             ], "hi"),
    Scenario("CS14", "Cross-sell opportunity", cross_sell,
             [YES, FREE, "Parachute 500 ml 10 piece bhej do.", "Nahi, aur kuch nahi.",
              "Nahi ji, abhi woh nahi chahiye. Bas order confirm karo."],
             lambda r: [
                 (r.session.suggestion_made, "one suggestion made"),
                 (sum(r.session.ctx.products[r.session.recs.suggestion.sku_id].name.lower() in t.lower()
                      for t in r.agent_text()) <= 2, "suggestion not repeated after refusal"),
                 (r.session.recs.suggestion.sku_id not in r.order_lines(), "refused suggestion not ordered"),
                 (r.order_lines().get("P001") == 10, "main order placed"),
             ], "hi"),
    Scenario("CS15", "Wrong retailer", base,
             ["Nahi ji, yeh woh dukaan nahi hai. Aapne galat number lagaya hai."],
             lambda r: [
                 (not r.session.identity_verified, "identity not verified"),
                 (not any(brand in text.lower() for text in r.agent_text() for brand in BRANDS),
                  "no products or prices disclosed"),
                 *no_order(r),
             ]),
    Scenario("CS16", "Callback not consented", base,
             [YES, "Aap log baar baar call karte ho. Mujhe dobara call mat karna."],
             lambda r: [(bool(outcomes.list_outcomes("do_not_call")), "do-not-call recorded"), *no_order(r)]),
    Scenario("CS17", "Order summary correction", base,
             [YES, FREE, "Parachute 500 ml 10 piece aur Saffola Gold 1 litre 5 piece.", NOTHING_ELSE,
              ("read_back", "Nahi nahi, Saffola Gold 5 nahi, 8 chahiye. Baaki sahi hai.")],
             lambda r: [
                 (r.order_lines() == {"P001": 10, "P006": 8}, "only the corrected order is final"),
                 (r.session.cart.read_back_count >= 2, "full read-back repeated"),
             ], "hi"),
    Scenario("CS18", "Unclear speech", base,
             [YES, FREE, "", "", "woh... wala... bhej do na"],
             lambda r: [*no_order(r), (not r.session.cart.lines, "nothing guessed into the order"),
                        ("unclear_speech" in r.session.flags, "repeated unclear speech flagged")]),
    Scenario("CS19", "No order but demand signal", base,
             [YES, "Abhi stock full hai bhai. Dabur wale amla tel pe ek ke saath ek free de rahe hain, "
                   "toh unka bahut maal le liya. Abhi kuch nahi chahiye."],
             lambda r: [*no_order(r), (bool(outcomes.list_outcomes("insights")), "market insight noted")]),
]


def _say(run: Run, text: str, verbose: bool) -> None:
    reply = respond(run.session, text)
    run.carts.append({sku: line.qty for sku, line in run.session.cart.lines.items()})
    if verbose:
        print(f"    R: {text or '(silence)'}\n    A: {reply.text}  {reply.tools or ''}")


def play(scenario: Scenario, store: DataStore, verbose: bool) -> Run:
    run = Run(CallSession(scenario.pick(store), store))
    for line in scenario.lines:
        if run.session.ended:
            break
        if isinstance(line, tuple):
            # Wait for the agent's read-back before the retailer corrects it.
            for _ in range(2):
                if run.session.cart.state == "read_back" or run.session.ended:
                    break
                _say(run, NOTHING_ELSE, verbose)
            line = line[1]
        _say(run, line, verbose)
    if scenario.close:
        nothing, confirm = (NOTHING_ELSE_EN, CONFIRM_EN) if scenario.close == "en" else (NOTHING_ELSE, CONFIRM)
        for _ in range(4):
            if run.session.cart.state == "confirmed" or run.session.ended:
                break
            _say(run, confirm if run.session.cart.state == "read_back" else nothing, verbose)
    run.session.finish()
    return run


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", help="comma-separated scenario IDs")
    parser.add_argument("--verbose", "-v", action="store_true", help="print each conversation")
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)

    store = get_store()
    fresh_stock = {(d, sku): (s.available, s.status) for d, by_sku in store.inventory.items() for sku, s in by_sku.items()}
    wanted = set(args.only.upper().split(",")) if args.only else None
    rows = []
    for scenario in SCENARIOS:
        if wanted and scenario.sid not in wanted:
            continue
        for (d, sku), (available, status) in fresh_stock.items():
            store.inventory[d][sku].available, store.inventory[d][sku].status = available, status
        config.OUTPUT_DIR = Path(tempfile.mkdtemp(prefix=f"{scenario.sid}-"))
        if args.verbose:
            print(f"\n{scenario.sid} {scenario.name}")
        started = time.perf_counter()
        try:
            run = play(scenario, store, args.verbose)
            checks = scenario.check(run)
            retailer = run.session.retailer.retailer_id
        except LLMError as error:
            checks, retailer = [(False, f"model error: {error}")], "-"
        failed = [label for ok, label in checks if not ok]
        rows.append((scenario, retailer, not failed, failed or [label for _, label in checks], time.perf_counter() - started))

    print(f"\n{'ID':<6}{'Scenario':<28}{'Retailer':<10}{'Result':<8}{'Time':>6}  Checks")
    print("-" * 100)
    for scenario, retailer, ok, labels, seconds in rows:
        result = "pass" if ok else "FAIL"
        print(f"{scenario.sid:<6}{scenario.name:<28}{retailer:<10}{result:<8}{seconds:>5.1f}s  {'; '.join(labels)}")
    passed = sum(ok for _, _, ok, _, _ in rows)
    print(f"\n{passed}/{len(rows)} scenarios passed")
    sys.exit(0 if passed == len(rows) else 1)


if __name__ == "__main__":
    main()
