"""Talk to the agent in the terminal: the same session, tools and prompts as a voice call.

Usage: python scripts/chat.py [RETAILER_ID]
Type as the retailer. An empty line sends unclear speech. Ctrl-D ends the call.
"""

import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import outcomes  # noqa: E402
from app.agent import greet, respond  # noqa: E402
from app.llm import LLMError  # noqa: E402
from app.planner import build_call_plan  # noqa: E402
from app.session import CallSession  # noqa: E402


def show_cart(session: CallSession) -> None:
    cart = session.cart.summary()
    if not cart["lines"]:
        return
    lines = ", ".join(f"{line['product']} {line['pack_size']} x{line['qty']}" for line in cart["lines"])
    print(f"    [order {cart['state']}: {lines} = {cart['order_value_text']}]")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("retailer_id", nargs="?", help="defaults to the top of today's call plan")
    parser.add_argument("--verbose", "-v", action="store_true", help="show tool calls")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="    %(name)s: %(message)s")

    retailer_id = args.retailer_id or build_call_plan().due[0].retailer_id
    session = CallSession(retailer_id)
    print(f"Calling {session.retailer.name} ({retailer_id}), {session.retailer.city}, {session.retailer.language}\n")
    try:
        print(f"Agent: {greet(session).text}")
        while not session.ended:
            try:
                text = input("You:   ")
            except EOFError:
                print()
                break
            reply = respond(session, text)
            print(f"Agent: {reply.text}")
            show_cart(session)
    except LLMError as error:
        print(f"Model error: {error}")
    record = session.finish()
    print(f"\nOutcome: {record['outcome']}  flags: {', '.join(record['flags']) or 'none'}")
    if session.order_id:
        print(json.dumps(outcomes.load("orders", session.order_id), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
