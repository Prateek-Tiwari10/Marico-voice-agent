"""JSON schemas the model sees for each tool in app/tools.py."""


def _tool(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties or {}, "required": required or []},
        },
    }


SKU = {"type": "string", "description": "SKU ID from a tool result, e.g. P001"}
PACKS = {"type": "integer", "description": "Number of sellable units (pieces/packs)"}

SCHEMAS = [
    _tool(
        "verify_retailer",
        "Record whether the person on the phone confirmed they are the owner of the shop being called.",
        {"confirmed": {"type": "boolean"}}, ["confirmed"],
    ),
    _tool(
        "find_product",
        "Look up a product the retailer named. Returns resolved (SKU, packs, price, stock), clarify "
        "(a question to ask), unavailable (with an alternative and a follow-up already booked), or escalated. "
        "Call it for every product the retailer asks for, before add_item.",
        {
            "product_text": {"type": "string", "description": "The product in the retailer's words, Latin script, "
                             "with brand and pack size if said, e.g. 'parachute 500 ml', 'parachute chhoti bottle'"},
            "quantity": {"type": "number", "description": "Quantity as said; leave out if not said or vague"},
            "unit_said": {"type": "string", "description": "piece, pack, bottle, litre, ml, kg, g, dozen, box, case, "
                          "packet, sachet, or unknown"},
        },
        ["product_text"],
    ),
    _tool(
        "add_item",
        "Add a resolved SKU to the order. If the SKU is already in the order, ask the retailer whether to add "
        "to it or replace it, and pass mode.",
        {"sku_id": SKU, "packs": PACKS, "mode": {"type": "string", "enum": ["add", "replace"]}},
        ["sku_id", "packs"],
    ),
    _tool("update_item", "Change the quantity of a SKU already in the order.", {"sku_id": SKU, "packs": PACKS},
          ["sku_id", "packs"]),
    _tool("remove_item", "Remove a SKU from the order.", {"sku_id": SKU}, ["sku_id"]),
    _tool("read_back_order", "Get the full order and total to read back to the retailer before confirming."),
    _tool("confirm_order", "Confirm the order. Only after read_back_order and a clear yes from the retailer, "
                           "with no change since."),
    _tool("record_sample_request", "Record that the retailer agreed to receive a free sample of the suggested "
                                   "product. Not an order line.", {"sku_id": SKU}, ["sku_id"]),
    _tool(
        "schedule_callback",
        "Book a call back at the time the retailer asked for.",
        {
            "when_text": {"type": "string", "description": "The time in simple English, e.g. 'today 5 pm', "
                          "'tomorrow 11 am', 'tomorrow same time', 'in 2 hours'"},
            "reason": {"type": "string"},
        },
        ["when_text"],
    ),
    _tool(
        "report_unavailable",
        "Book a follow-up for a product the retailer wants that cannot be supplied now. find_product already "
        "does this for products it reports unavailable.",
        {"product_text": {"type": "string"}, "sku_id": SKU}, ["product_text"],
    ),
    _tool("log_complaint", "Record a complaint about an earlier order or delivery.",
          {"details": {"type": "string", "description": "What went wrong, in English"}}, ["details"]),
    _tool(
        "escalate_to_human",
        "Hand over to a Marico sales person who will call back: when the retailer asks for a person, asks for "
        "a discount, credit or scheme, or something cannot be resolved.",
        {
            "reason": {"type": "string"},
            "category": {"type": "string", "enum": ["human_request", "discount_request", "repeated_misunderstanding", "other"]},
        },
        ["reason", "category"],
    ),
    _tool("mark_do_not_call", "Record that the retailer does not want to be called again."),
    _tool("log_market_insight", "Record market information the retailer shared, e.g. a competitor offer.",
          {"note": {"type": "string", "description": "What they said, in English, with brand and offer"}}, ["note"]),
    _tool(
        "end_call",
        "End the call after saying goodbye is due.",
        {"outcome": {"type": "string", "enum": [
            "order_placed", "callback", "not_interested", "do_not_call", "wrong_person", "complaint",
            "escalated", "insight", "no_order",
        ]}},
        ["outcome"],
    ),
]


def schemas_for(names: set[str] | None = None) -> list[dict]:
    """Returns all schemas, or only those whose names are given."""
    return [schema for schema in SCHEMAS if names is None or schema["function"]["name"] in names]
