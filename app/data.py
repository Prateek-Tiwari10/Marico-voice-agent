"""Loads the synthetic workbook into an in-memory store and answers lookups from it.

The workbook is read once per process into plain dictionaries keyed by ID, so every
lookup during a live call is a dictionary access. This is the only module that knows
the data comes from Excel; replacing it with a database or a stock cache changes
this file and nothing above it.
"""

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as clock_time, timedelta
from functools import lru_cache
from pathlib import Path

import pandas as pd

from app import config

logger = logging.getLogger(__name__)

SAMPLE_RETAILER_ID = "R002"

SHEETS = [
    "README", "Retailer_Master", "Product_Master", "Purchase_History",
    "Distributor_Inventory", "Retailer_Preferences", "Call_Scenarios",
]

# Converts larger units to the base unit so pack sizes compare directly (1 litre = 1000 ml).
PACK_UNITS = {
    "ml": (1, "ml"), "l": (1000, "ml"), "litre": (1000, "ml"), "liter": (1000, "ml"),
    "g": (1, "g"), "gm": (1, "g"), "kg": (1000, "g"),
}

# Ordered so that "distributor-SKU inventory rows" in the README matches inventory before SKU.
README_KEYWORDS = [
    ("inventory", "Distributor_Inventory"), ("purchase", "Purchase_History"),
    ("preference", "Retailer_Preferences"), ("scenario", "Call_Scenarios"),
    ("sku", "Product_Master"), ("retailer", "Retailer_Master"),
]

QUANTITY_COLUMNS = {
    "Purchase_History": [
        "Last_Order_Quantity_Units", "Previous_Order_Quantity_Units",
        "Average_Monthly_Quantity_Units", "Days_Since_Last_Order",
    ],
    "Distributor_Inventory": ["Available_Stock_Units"],
    "Product_Master": ["MOQ_Units"],
}


@dataclass(frozen=True)
class Product:
    sku_id: str
    brand: str
    name: str
    pack_size: str
    category: str
    mrp: int
    price: int
    selling_unit: str
    moq: int
    pack_value: int
    pack_unit: str

    @property
    def label(self) -> str:
        return f"{self.name} {self.pack_size}"


@dataclass(frozen=True)
class Retailer:
    retailer_id: str
    name: str
    city: str
    state: str
    language: str
    outlet_type: str
    segment: str
    distributor_id: str
    contact_id: str
    monthly_sales: int
    calling_window_start: clock_time | None
    calling_window_end: clock_time | None
    preferred_brands: list[str]
    purchase_frequency_days: int
    typical_order_value: int
    cross_sell_opportunity: str
    do_not_call: bool


@dataclass(frozen=True)
class PurchaseRecord:
    retailer_id: str
    sku_id: str
    order_date: date
    last_qty: int
    previous_qty: int
    avg_monthly_qty: int
    days_since_last_order: int


@dataclass
class StockRecord:
    distributor_id: str
    sku_id: str
    available: int
    status: str
    last_updated: date


def _text(value) -> str:
    return "" if pd.isna(value) else str(value).strip()


def _number(value) -> int:
    """Converts a cell to int; blanks become 0 and the quality checks report them."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _date(value) -> date:
    return pd.Timestamp(value).date()


def parse_pack_size(pack_size: str) -> tuple[int, str] | None:
    """Parses '500 ml' into (500, 'ml') and '1 litre' into (1000, 'ml'); None if unreadable."""
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]+)\s*", pack_size)
    if not match or match.group(2).lower() not in PACK_UNITS:
        return None
    factor, unit = PACK_UNITS[match.group(2).lower()]
    return round(float(match.group(1)) * factor), unit


def parse_calling_window(window: str) -> tuple[clock_time, clock_time] | None:
    """Parses '15:00-17:00' into two times; None if unreadable."""
    try:
        start, end = (clock_time.fromisoformat(part.strip()) for part in window.split("-"))
    except ValueError:
        return None
    return start, end


def _product_from_row(row: dict) -> Product:
    pack_value, pack_unit = parse_pack_size(_text(row["Pack_Size"])) or (0, "")
    return Product(
        sku_id=_text(row["SKU_ID"]),
        brand=_text(row["Brand"]),
        name=_text(row["Product_Name"]),
        pack_size=_text(row["Pack_Size"]),
        category=_text(row["Category"]),
        mrp=_number(row["MRP_INR"]),
        price=_number(row["Distributor_Billing_Price_INR"]),
        selling_unit=_text(row["Selling_Unit"]),
        moq=_number(row["MOQ_Units"]),
        pack_value=pack_value,
        pack_unit=pack_unit,
    )


def _retailer_from_rows(master: dict, prefs: dict | None) -> Retailer:
    # A retailer without a preference row is treated as do-not-call: consent and
    # calling window are unknown, so calling them would be a guess.
    prefs = prefs or {}
    window = parse_calling_window(_text(prefs.get("Preferred_Calling_Window"))) or (None, None)
    brands = _text(prefs.get("Preferred_Brands"))
    do_not_call = _text(prefs.get("Do_Not_Call_Flag", "Yes")).lower() in {"yes", "y", "true"}
    return Retailer(
        retailer_id=_text(master["Retailer_ID"]),
        name=_text(master["Retailer_Name"]),
        city=_text(master["City"]),
        state=_text(master["State"]),
        language=_text(master["Preferred_Language"]),
        outlet_type=_text(master["Outlet_Type"]),
        segment=_text(master["Retailer_Segment"]),
        distributor_id=_text(master["Distributor_ID"]),
        contact_id=_text(master["Synthetic_Contact_ID"]),
        monthly_sales=_number(master["Estimated_Monthly_Sales_INR"]),
        calling_window_start=window[0],
        calling_window_end=window[1],
        preferred_brands=[brand.strip() for brand in brands.split(",") if brand.strip()],
        purchase_frequency_days=_number(prefs.get("Purchase_Frequency_Days")),
        typical_order_value=_number(prefs.get("Typical_Order_Value_INR")),
        cross_sell_opportunity=_text(prefs.get("Cross_Sell_Opportunity")),
        do_not_call=do_not_call,
    )


def _purchase_from_row(row: dict) -> PurchaseRecord:
    return PurchaseRecord(
        retailer_id=_text(row["Retailer_ID"]),
        sku_id=_text(row["SKU_ID"]),
        order_date=_date(row["Order_Date"]),
        last_qty=_number(row["Last_Order_Quantity_Units"]),
        previous_qty=_number(row["Previous_Order_Quantity_Units"]),
        avg_monthly_qty=_number(row["Average_Monthly_Quantity_Units"]),
        days_since_last_order=_number(row["Days_Since_Last_Order"]),
    )


def _stock_from_row(row: dict) -> StockRecord:
    return StockRecord(
        distributor_id=_text(row["Distributor_ID"]),
        sku_id=_text(row["SKU_ID"]),
        available=_number(row["Available_Stock_Units"]),
        status=_text(row["Stock_Status"]),
        last_updated=_date(row["Last_Updated"]),
    )


@dataclass
class DataStore:
    """In-memory view of the workbook: records keyed by ID plus brand and category indexes."""

    products: dict[str, Product]
    retailers: dict[str, Retailer]
    history: dict[str, list[PurchaseRecord]]
    inventory: dict[str, dict[str, StockRecord]]
    products_by_brand: dict[str, list[str]]
    products_by_category: dict[str, list[str]]
    scenarios: list[dict]
    issues: list[str] = field(default_factory=list)
    _stock_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @classmethod
    def load(cls, path: Path = config.DATA_FILE) -> "DataStore":
        """Reads the workbook at the given path and builds the store."""
        sheets = pd.read_excel(path, sheet_name=None)
        missing = [name for name in SHEETS if name not in sheets]
        if missing:
            raise ValueError(f"Workbook {path.name} is missing sheets: {', '.join(missing)}")
        return cls.from_sheets(sheets)

    @classmethod
    def from_sheets(cls, sheets: dict[str, pd.DataFrame]) -> "DataStore":
        """Builds the store from already-read sheets."""
        rows = {name: frame.to_dict("records") for name, frame in sheets.items()}

        products = {p.sku_id: p for p in map(_product_from_row, rows["Product_Master"])}
        preferences = {_text(r["Retailer_ID"]): r for r in rows["Retailer_Preferences"]}
        retailers = {}
        for master in rows["Retailer_Master"]:
            retailer = _retailer_from_rows(master, preferences.get(_text(master["Retailer_ID"])))
            retailers[retailer.retailer_id] = retailer

        history: dict[str, list[PurchaseRecord]] = {}
        for record in map(_purchase_from_row, rows["Purchase_History"]):
            history.setdefault(record.retailer_id, []).append(record)

        inventory: dict[str, dict[str, StockRecord]] = {}
        for stock in map(_stock_from_row, rows["Distributor_Inventory"]):
            inventory.setdefault(stock.distributor_id, {})[stock.sku_id] = stock

        products_by_brand: dict[str, list[str]] = {}
        products_by_category: dict[str, list[str]] = {}
        for product in products.values():
            products_by_brand.setdefault(product.brand.lower(), []).append(product.sku_id)
            products_by_category.setdefault(product.category.lower(), []).append(product.sku_id)

        scenarios = [{key: _text(value) for key, value in row.items()} for row in rows["Call_Scenarios"]]

        store = cls(
            products=products,
            retailers=retailers,
            history=history,
            inventory=inventory,
            products_by_brand=products_by_brand,
            products_by_category=products_by_category,
            scenarios=scenarios,
        )
        store.issues = find_issues(sheets, store)
        return store

    def get_product(self, sku_id: str) -> Product | None:
        return self.products.get(sku_id.strip().upper())

    def get_retailer(self, retailer_id: str) -> Retailer | None:
        return self.retailers.get(retailer_id.strip().upper())

    def get_history(self, retailer_id: str) -> list[PurchaseRecord]:
        return list(self.history.get(retailer_id.strip().upper(), []))

    def get_stock(self, distributor_id: str, sku_id: str) -> int:
        """Returns live units at a distributor; an unknown pair counts as zero."""
        stock = self.inventory.get(distributor_id, {}).get(sku_id)
        return stock.available if stock else 0

    def products_for_brand(self, brand: str) -> list[Product]:
        return [self.products[sku] for sku in self.products_by_brand.get(brand.strip().lower(), [])]

    def products_in_category(self, category: str) -> list[Product]:
        return [self.products[sku] for sku in self.products_by_category.get(category.strip().lower(), [])]

    def reserve_stock(self, distributor_id: str, sku_id: str, qty: int) -> bool:
        """Deducts confirmed units from live stock. Returns False and changes nothing
        if the quantity is not positive or more than what is available."""
        # The lock makes check-and-deduct atomic when two calls confirm at once.
        with self._stock_lock:
            stock = self.inventory.get(distributor_id, {}).get(sku_id)
            if stock is None or qty <= 0 or qty > stock.available:
                return False
            stock.available -= qty
            if stock.available == 0:
                stock.status = "Out of stock"
            return True

    def release_stock(self, distributor_id: str, sku_id: str, qty: int) -> None:
        """Returns units taken by reserve_stock, used when a multi-line order fails part way."""
        with self._stock_lock:
            stock = self.inventory.get(distributor_id, {}).get(sku_id)
            if stock is not None and qty > 0:
                if stock.available == 0:
                    stock.status = "In stock"
                stock.available += qty


def _check_references(store: DataStore) -> list[str]:
    issues = []
    unmapped = sorted(r.retailer_id for r in store.retailers.values() if r.distributor_id not in store.inventory)
    if unmapped:
        issues.append(f"Retailers mapped to a distributor with no inventory: {', '.join(unmapped)}")
    unknown_retailers = sorted(set(store.history) - set(store.retailers))
    if unknown_retailers:
        issues.append(f"Purchase history has unknown retailers: {', '.join(unknown_retailers)}")
    history_skus = {record.sku_id for records in store.history.values() for record in records}
    stock_skus = {sku for stock in store.inventory.values() for sku in stock}
    unknown_skus = sorted((history_skus | stock_skus) - set(store.products))
    if unknown_skus:
        issues.append(f"History or inventory has SKUs missing from the product master: {', '.join(unknown_skus)}")
    return issues


def _check_preferences(sheets: dict[str, pd.DataFrame], store: DataStore) -> list[str]:
    issues = []
    prefs = sheets["Retailer_Preferences"]
    pref_language = {_text(rid): _text(lang) for rid, lang in zip(prefs["Retailer_ID"], prefs["Preferred_Language"])}
    missing = sorted(rid for rid in store.retailers if rid not in pref_language)
    if missing:
        issues.append(f"Retailers without preferences (treated as do-not-call): {', '.join(missing)}")
    mismatched = sorted(
        rid for rid, retailer in store.retailers.items()
        if rid in pref_language and pref_language[rid].lower() != retailer.language.lower()
    )
    if mismatched:
        issues.append(f"Language differs between master and preferences for: {', '.join(mismatched)}")
    no_window = sorted(
        rid for rid, retailer in store.retailers.items()
        if rid in pref_language and retailer.calling_window_start is None
    )
    if no_window:
        issues.append(f"Calling window missing or unreadable for: {', '.join(no_window)}")
    return issues


def _readme_counts(readme: pd.DataFrame) -> dict[str, int]:
    """Parses the README 'Records' row into the row count it claims for each sheet."""
    for label, text in readme.iloc[:, :2].astype(str).itertuples(index=False):
        if label.strip().lower() != "records":
            continue
        claims = {}
        for count, description in re.findall(r"([\d,]+)\s+([^;.]+)", text):
            sheet = next((s for word, s in README_KEYWORDS if word in description.lower()), None)
            if sheet:
                claims[sheet] = int(count.replace(",", ""))
        return claims
    return {}


def _check_readme_counts(sheets: dict[str, pd.DataFrame]) -> list[str]:
    return [
        f"README says {claimed} rows in {sheet}; the workbook has {len(sheets[sheet])}"
        for sheet, claimed in _readme_counts(sheets["README"]).items()
        if claimed != len(sheets[sheet])
    ]


def _check_do_not_call(store: DataStore) -> list[str]:
    blocked = [r for r in store.retailers.values() if r.do_not_call]
    if not blocked:
        return []
    names = ", ".join(f"{r.retailer_id} {r.name}" for r in blocked)
    issues = [f"{len(blocked)} retailers are flagged do-not-call and will not be called: {names}"]
    if any(r.retailer_id == "R001" for r in blocked):
        issues.append(
            "R001 Sharma Traders is do-not-call but is the retailer in the brief's example call; "
            "the example flow is shown with a different retailer"
        )
    return issues


def _check_stock(store: DataStore) -> list[str]:
    issues = []
    records = [stock for by_sku in store.inventory.values() for stock in by_sku.values()]
    negative = [s for s in records if s.available < 0]
    if negative:
        issues.append(f"{len(negative)} distributor-SKU pairs have negative stock")
    out_of_stock = [s for s in records if s.available == 0]
    if out_of_stock:
        by_distributor: dict[str, list[str]] = {}
        for stock in out_of_stock:
            product = store.products.get(stock.sku_id)
            by_distributor.setdefault(stock.distributor_id, []).append(product.label if product else stock.sku_id)
        listing = "; ".join(f"{d}: {', '.join(names)}" for d, names in sorted(by_distributor.items()))
        issues.append(f"{len(out_of_stock)} distributor-SKU pairs are out of stock ({listing})")
    return issues


def _check_snapshot(store: DataStore, today: date) -> list[str]:
    issues = []
    dates = sorted({s.last_updated for by_sku in store.inventory.values() for s in by_sku.values()})
    if len(dates) > 1:
        issues.append(f"Stock snapshot has mixed dates: {', '.join(map(str, dates))}")
    if dates:
        latest = dates[-1]
        issues.append(f"Stock snapshot is dated {latest}, {(today - latest).days} days before today")
        if latest != config.DATA_SNAPSHOT_DATE:
            issues.append(f"Stock snapshot date differs from the configured {config.DATA_SNAPSHOT_DATE}")

    # Order_Date + Days_Since_Last_Order should land on the snapshot date for every row.
    implied = {
        record.order_date + timedelta(days=record.days_since_last_order)
        for records in store.history.values() for record in records
    }
    if implied != {config.DATA_SNAPSHOT_DATE}:
        issues.append(f"Days_Since_Last_Order implies snapshot dates {sorted(map(str, implied))[:5]}")
    return issues


def _check_quantities(sheets: dict[str, pd.DataFrame]) -> list[str]:
    issues = []
    for sheet, columns in QUANTITY_COLUMNS.items():
        for column in columns:
            numbers = pd.to_numeric(sheets[sheet][column], errors="coerce")
            bad = int((numbers.isna() | (numbers % 1 != 0)).sum())
            if bad:
                issues.append(f"{sheet}.{column} has {bad} blank or non-integer values")
    return issues


def find_issues(sheets: dict[str, pd.DataFrame], store: DataStore, today: date | None = None) -> list[str]:
    """Returns data-quality findings as plain sentences. Problems are reported, never raised."""
    return [
        *_check_references(store),
        *_check_preferences(sheets, store),
        *_check_readme_counts(sheets),
        *_check_do_not_call(store),
        *_check_stock(store),
        *_check_snapshot(store, today or date.today()),
        *_check_quantities(sheets),
        "No box or case pack size exists in the product master; box quantities must be confirmed in pieces",
    ]


def format_inr(amount: float) -> str:
    """Formats rupees with Indian digit grouping: 155000 -> '₹1,55,000'."""
    digits = str(round(amount))
    if len(digits) > 3:
        head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", digits[:-3])
        digits = f"{head},{digits[-3:]}"
    return f"₹{digits}"


@dataclass
class CallContext:
    """Everything a call needs about one retailer, gathered before the call starts.

    Stock is a snapshot taken at build time so the figures the agent quotes stay
    consistent for the whole call; confirmation re-checks live stock separately.
    """

    retailer: Retailer
    distributor_id: str
    stock: dict[str, int]
    stock_status: dict[str, str]
    history: list[PurchaseRecord]
    products: dict[str, Product]
    recommendations: list = field(default_factory=list)
    cross_sell: object | None = None
    built_at: datetime = field(default_factory=datetime.now)

    def prompt_summary(self) -> str:
        """Returns a compact text block describing the retailer for the system prompt."""
        retailer = self.retailer
        window = (
            f"{retailer.calling_window_start:%H:%M}-{retailer.calling_window_end:%H:%M}"
            if retailer.calling_window_start and retailer.calling_window_end
            else "unknown"
        )
        lines = [
            f"Retailer: {retailer.name} ({retailer.retailer_id}), {retailer.city}, "
            f"{retailer.outlet_type}, {retailer.segment} segment",
            f"Language: {retailer.language} | Calling window: {window} | "
            f"Buys every {retailer.purchase_frequency_days} days | "
            f"Typical order {format_inr(retailer.typical_order_value)}",
            f"Distributor: {self.distributor_id}",
            "Usual products (last qty / avg monthly / days since):",
        ]
        for record in self.history:
            product = self.products.get(record.sku_id)
            label = product.label if product else "unknown product"
            price = format_inr(product.price) if product else "no price"
            stock = self.stock.get(record.sku_id, 0)
            status = self.stock_status.get(record.sku_id, "Out of stock")
            lines.append(
                f"  {record.sku_id} {label} — {record.last_qty} / {record.avg_monthly_qty} / "
                f"{record.days_since_last_order} days — stock {stock} ({status}) — {price}"
            )
        if retailer.preferred_brands:
            lines.append(f"Preferred brands: {', '.join(retailer.preferred_brands)}")
        lines.append(f"Cross-sell idea: {retailer.cross_sell_opportunity or 'none'}")
        if retailer.do_not_call:
            lines.append("Do-not-call: flagged")
        return "\n".join(lines)


def build_call_context(retailer_id: str, store: DataStore | None = None) -> CallContext:
    """Gathers the retailer, their distributor's stock and their history for one call.

    Do-not-call retailers are not blocked here; that is the planner's decision and the
    context carries the flag.
    """
    store = store or get_store()
    retailer = store.get_retailer(retailer_id)
    if retailer is None:
        raise ValueError(f"Unknown retailer: {retailer_id}")
    distributor_stock = store.inventory.get(retailer.distributor_id, {})
    history = sorted(store.get_history(retailer.retailer_id), key=lambda r: (-r.avg_monthly_qty, r.sku_id))
    return CallContext(
        retailer=retailer,
        distributor_id=retailer.distributor_id,
        stock={sku: stock.available for sku, stock in distributor_stock.items()},
        stock_status={sku: stock.status for sku, stock in distributor_stock.items()},
        history=history,
        products=store.products,
    )


@lru_cache(maxsize=1)
def get_store() -> DataStore:
    """Returns the shared store, reading the workbook on the first call only."""
    store = DataStore.load()
    logger.info("Loaded %s with %d data notes", config.DATA_FILE.name, len(store.issues))
    return store


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    started = time.perf_counter()
    store = DataStore.load()
    load_ms = (time.perf_counter() - started) * 1000

    history_rows = sum(len(records) for records in store.history.values())
    inventory_rows = sum(len(stock) for stock in store.inventory.values())
    print(f"Retailers       {len(store.retailers)}")
    print(f"Products        {len(store.products)}")
    print(f"Distributors    {len(store.inventory)}")
    print(f"History rows    {history_rows}")
    print(f"Inventory rows  {inventory_rows}")
    print(f"Scenarios       {len(store.scenarios)}")

    print(f"\nData issues ({len(store.issues)}):")
    for issue in store.issues:
        print(f"  - {issue}")

    started = time.perf_counter()
    context = build_call_context(SAMPLE_RETAILER_ID, store)
    context_ms = (time.perf_counter() - started) * 1000
    print(f"\nCall context for {SAMPLE_RETAILER_ID}:\n{context.prompt_summary()}")

    print(f"\nWorkbook loaded in {load_ms:.0f} ms; call context built in {context_ms:.2f} ms")


if __name__ == "__main__":
    main()
