"""Decides what to offer a retailer: the due products, how many, and one suggestion.

Replenishment comes from the retailer's own history. The single suggestion comes from
the retailer's cross-sell tag, or else from what other shops in the same city buy.
Every number here (quantities, peer counts) is computed from the data, never invented.
"""

from dataclasses import asdict, dataclass

from app import config
from app.data import CallContext, DataStore, Product, get_store

# Cross_Sell_Opportunity tag -> SKUs to try, in order. Extra conditions are in _tag_candidates.
TAG_SKUS = {
    "saffola gold replenishment": ["P006", "P007"],
    "parachute 200 ml to 500 ml trade-up": ["P001"],
    "livon / set wet personal care cross-sell": ["P012", "P014", "P015"],
    "saffola oats cross-sell": ["P009"],
}


@dataclass(frozen=True)
class ReplenishItem:
    sku_id: str
    product: str
    suggested_qty: int
    last_qty: int
    avg_monthly_qty: int
    price: int
    stock: int


@dataclass(frozen=True)
class Suggestion:
    sku_id: str
    product: str
    source: str              # "cross_sell" or "new_product"
    is_new: bool             # retailer has never bought it
    peer_count: int          # other retailers in peer_area whose history has it
    peer_area: str | None    # city or state used for social proof; None means no proof line
    price: int
    stock: int

    @property
    def proof_line(self) -> str | None:
        if not self.peer_area:
            return None
        return f"{self.peer_count} other shops in {self.peer_area} buy {self.product}"


@dataclass(frozen=True)
class Recommendations:
    replenish: list[ReplenishItem]
    suggestion: Suggestion | None
    unavailable: list[str]   # due products the distributor cannot supply today

    def as_dict(self) -> dict:
        suggestion = asdict(self.suggestion) | {"proof_line": self.suggestion.proof_line} if self.suggestion else None
        return {
            "replenish": [asdict(item) for item in self.replenish],
            "suggestion": suggestion,
            "unavailable": self.unavailable,
        }


def suggested_qty(avg_monthly_qty: int, purchase_frequency_days: int, stock: int) -> int:
    """One purchase cycle's worth of units, at least 1 and never more than stock."""
    qty = max(1, round(avg_monthly_qty * purchase_frequency_days / 30))
    return min(qty, stock)


def _due_ratio(days_since: int, frequency: int) -> float:
    return days_since / frequency if frequency else 0.0


def replenishment(ctx: CallContext) -> tuple[list[ReplenishItem], list[str]]:
    """Returns the top due SKUs in stock, and the labels of due SKUs that are out of stock."""
    frequency = ctx.retailer.purchase_frequency_days
    due = [r for r in ctx.history if _due_ratio(r.days_since_last_order, frequency) >= config.DUE_THRESHOLD]
    due.sort(key=lambda r: (-r.avg_monthly_qty, r.sku_id))

    items, unavailable = [], []
    for record in due:
        product = ctx.products.get(record.sku_id)
        if product is None:
            continue
        stock = ctx.stock.get(record.sku_id, 0)
        if stock <= 0:
            unavailable.append(product.label)
            continue
        if len(items) < config.REPLENISH_TOP_N:
            items.append(ReplenishItem(
                sku_id=product.sku_id,
                product=product.label,
                suggested_qty=suggested_qty(record.avg_monthly_qty, frequency, stock),
                last_qty=record.last_qty,
                avg_monthly_qty=record.avg_monthly_qty,
                price=product.price,
                stock=stock,
            ))
    return items, unavailable


def peer_counts(retailer_id: str, sku_id: str, store: DataStore) -> tuple[int, int]:
    """Counts other retailers in the same city and in the same state whose history has the SKU."""
    retailer = store.get_retailer(retailer_id)
    city = state = 0
    for other in store.retailers.values():
        if other.retailer_id == retailer.retailer_id:
            continue
        if not any(record.sku_id == sku_id for record in store.history.get(other.retailer_id, [])):
            continue
        state += other.state == retailer.state
        city += other.city == retailer.city
    return city, state


def _tag_candidates(ctx: CallContext) -> list[str]:
    tag = ctx.retailer.cross_sell_opportunity.strip().lower()
    bought = {record.sku_id: record for record in ctx.history}
    candidates = TAG_SKUS.get(tag, [])
    if tag == "saffola gold replenishment":
        # Retailers who mostly buy the 5 litre pack are offered the 5 litre pack.
        five, one = bought.get("P007"), bought.get("P006")
        if five and (not one or five.avg_monthly_qty > one.avg_monthly_qty):
            candidates = ["P007", "P006"]
    elif tag == "parachute 200 ml to 500 ml trade-up":
        candidates = candidates if "P002" in bought else []
    elif tag == "livon / set wet personal care cross-sell":
        candidates = [sku for sku in candidates if sku not in bought]
    return candidates


def _new_product_candidates(ctx: CallContext, store: DataStore) -> list[str]:
    """SKUs the retailer has never bought, most popular among other shops nearby first."""
    bought = {record.sku_id for record in ctx.history}
    unseen = [sku for sku in store.products if sku not in bought]
    counts = {sku: peer_counts(ctx.retailer.retailer_id, sku, store) for sku in unseen}
    return sorted(unseen, key=lambda sku: (-counts[sku][0], -counts[sku][1], sku))


def _make_suggestion(ctx: CallContext, product: Product, source: str, store: DataStore) -> Suggestion:
    city, state = peer_counts(ctx.retailer.retailer_id, product.sku_id, store)
    if city >= config.SOCIAL_PROOF_MIN_PEERS:
        count, area = city, ctx.retailer.city
    elif state >= config.SOCIAL_PROOF_MIN_PEERS:
        count, area = state, ctx.retailer.state
    else:
        count, area = 0, None
    return Suggestion(
        sku_id=product.sku_id,
        product=product.label,
        source=source,
        is_new=all(record.sku_id != product.sku_id for record in ctx.history),
        peer_count=count,
        peer_area=area,
        price=product.price,
        stock=ctx.stock.get(product.sku_id, 0),
    )


def pick_suggestion(ctx: CallContext, replenish: list[ReplenishItem], store: DataStore) -> Suggestion | None:
    """Returns one in-stock product to suggest that is not already being replenished."""
    excluded = {item.sku_id for item in replenish}
    sources = [("cross_sell", _tag_candidates(ctx)), ("new_product", _new_product_candidates(ctx, store))]
    for source, candidates in sources:
        for sku_id in candidates:
            product = ctx.products.get(sku_id)
            if product and sku_id not in excluded and ctx.stock.get(sku_id, 0) > 0:
                return _make_suggestion(ctx, product, source, store)
    return None


def alternative_for(sku_id: str, ctx: CallContext) -> Product | None:
    """One in-stock alternative for an unavailable SKU: same brand and category first,
    then same category. Products the retailer already buys come first."""
    product = ctx.products.get(sku_id)
    if product is None:
        return None
    usual = {record.sku_id: record.avg_monthly_qty for record in ctx.history}
    others = [p for p in ctx.products.values() if p.sku_id != sku_id and ctx.stock.get(p.sku_id, 0) > 0]
    same_brand = [p for p in others if p.brand == product.brand and p.category == product.category]
    same_category = [p for p in others if p.category == product.category]
    for group in (same_brand, same_category):
        if group:
            return max(group, key=lambda p: (usual.get(p.sku_id, -1), -int(p.sku_id[1:])))
    return None


def build_recommendations(ctx: CallContext, store: DataStore | None = None) -> Recommendations:
    """Builds the replenishment list and the one suggestion, and stores them on the context."""
    store = store or get_store()
    replenish, unavailable = replenishment(ctx)
    suggestion = pick_suggestion(ctx, replenish, store)
    ctx.recommendations = replenish
    ctx.cross_sell = suggestion
    return Recommendations(replenish=replenish, suggestion=suggestion, unavailable=unavailable)
