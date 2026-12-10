"""Turns a spoken quantity and unit into a whole number of catalogue packs, or a question.

Only meaning is decided here. Stock limits and pricing are applied by the order logic.
Nothing is guessed: boxes, weight-for-volume and amounts that do not split into whole
packs all come back as a clarification.
"""

from dataclasses import dataclass

from app.data import Product, PurchaseRecord

UNIT_ALIASES = {
    "pieces": "piece", "pcs": "piece", "pc": "piece", "nag": "piece", "packs": "pack",
    "bottles": "bottle", "litres": "litre", "liter": "litre", "liters": "litre", "l": "litre",
    "ltr": "litre", "kgs": "kg", "kilo": "kg", "gm": "g", "gram": "g", "grams": "g",
    "dozens": "dozen", "darjan": "dozen", "boxes": "box", "cases": "case", "carton": "case",
    "cartons": "case", "peti": "case", "packets": "packet", "sachets": "sachet",
}
COUNT_UNITS = {"piece", "pack", "bottle", "packet", "unknown"}
MEASURE_UNITS = {"litre": (1000, "ml"), "ml": (1, "ml"), "kg": (1000, "g"), "g": (1, "g")}

CLARIFY_MESSAGES = {
    "no_product": "product not identified",
    "which_product": "several products match; ask which one",
    "which_pack": "several pack sizes fit; ask which pack",
    "quantity_missing": "no quantity given; ask for a number",
    "quantity_not_positive": "quantity must be at least 1",
    "quantity_not_whole": "not a whole number of packs; ask again",
    "box_size_unknown": "pieces per box are not known; ask how many pieces",
    "packet_or_sachet": "confirm that packets means sachets",
    "not_sold_in_sachets": "this product is not sold in sachets; ask how many pieces",
    "weight_volume_mismatch": "weight and volume cannot be converted; ask again",
    "uneven_amount": "the amount does not split into whole packs; ask which pack and how many",
}


@dataclass(frozen=True)
class Resolution:
    kind: str                                         # "resolved" | "clarify"
    sku_id: str | None = None
    packs: int | None = None
    reason: str = ""                                  # clarification key, see CLARIFY_MESSAGES
    options: tuple[tuple[str, int | None], ...] = ()  # (sku_id, packs) the retailer may mean
    needs_confirmation: bool = False

    @property
    def message(self) -> str:
        return CLARIFY_MESSAGES.get(self.reason, "")


def _clarify(reason: str, options: list[tuple[str, int | None]] | None = None) -> Resolution:
    return Resolution(kind="clarify", reason=reason, options=tuple(options or ()))


def _as_number(quantity) -> float | None:
    try:
        return float(quantity)
    except (TypeError, ValueError):
        return None


def _whole(value: float) -> int | None:
    return round(value) if abs(value - round(value)) < 1e-9 else None


def normalise_unit(unit_said: str | None) -> str:
    unit = (unit_said or "unknown").strip().lower()
    unit = UNIT_ALIASES.get(unit, unit)
    return unit if unit in COUNT_UNITS | set(MEASURE_UNITS) | {"dozen", "box", "case", "sachet"} else "unknown"


def _resolve_measure(
    candidates: list[Product], amount: float, unit: str, history: list[PurchaseRecord] | None
) -> Resolution:
    """Splits a total volume or weight into packs, e.g. 10 litre of Saffola Gold."""
    factor, kind = MEASURE_UNITS[unit]
    total = amount * factor
    same_kind = [p for p in candidates if p.pack_unit == kind and p.pack_value]
    if not same_kind:
        return _clarify("weight_volume_mismatch")

    options = []
    for product in same_kind:
        packs = _whole(total / product.pack_value)
        if packs:
            options.append((product.sku_id, packs))
    if not options:
        return _clarify("uneven_amount", [(p.sku_id, None) for p in same_kind])
    if len(options) == 1:
        sku_id, packs = options[0]
        return Resolution(kind="resolved", sku_id=sku_id, packs=packs)

    # Several packs fit (10 litre = 10 x 1 L or 2 x 5 L). The retailer's usual pack is
    # proposed, still flagged so the agent confirms it rather than assuming.
    usual = {record.sku_id: record.avg_monthly_qty for record in history or []}
    known = [option for option in options if option[0] in usual]
    if known:
        sku_id, packs = max(known, key=lambda option: usual[option[0]])
        return Resolution(kind="resolved", sku_id=sku_id, packs=packs, options=tuple(options), needs_confirmation=True)
    return _clarify("which_pack", options)


def resolve(
    candidates: list[Product],
    quantity,
    unit_said: str | None,
    history: list[PurchaseRecord] | None = None,
) -> Resolution:
    """Resolves candidates plus a spoken quantity and unit into one SKU and a pack count."""
    if not candidates:
        return _clarify("no_product")
    amount = _as_number(quantity)
    if amount is None:
        return _clarify("quantity_missing")
    if amount <= 0:
        return _clarify("quantity_not_positive")

    unit = normalise_unit(unit_said)
    if unit in ("box", "case"):
        return _clarify("box_size_unknown", [(p.sku_id, None) for p in candidates])
    if unit in MEASURE_UNITS:
        return _resolve_measure(candidates, amount, unit, history)

    packs = _whole(amount * 12 if unit == "dozen" else amount)
    if packs is None:
        return _clarify("quantity_not_whole")
    if len(candidates) > 1:
        return _clarify("which_product", [(p.sku_id, packs) for p in candidates])

    product = candidates[0]
    is_sachet = product.selling_unit.lower() == "sachet"
    if unit == "packet" and is_sachet:
        return _clarify("packet_or_sachet", [(product.sku_id, packs)])
    if unit == "sachet" and not is_sachet:
        return _clarify("not_sold_in_sachets", [(product.sku_id, None)])
    return Resolution(kind="resolved", sku_id=product.sku_id, packs=packs)
