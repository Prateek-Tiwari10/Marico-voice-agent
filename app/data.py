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
from datetime import date, time as clock_time
from functools import lru_cache
from pathlib import Path

import pandas as pd

from app import config

logger = logging.getLogger(__name__)

SHEETS = [
    "README", "Retailer_Master", "Product_Master", "Purchase_History",
    "Distributor_Inventory", "Retailer_Preferences", "Call_Scenarios",
]

# Converts larger units to the base unit so pack sizes compare directly (1 litre = 1000 ml).
PACK_UNITS = {
    "ml": (1, "ml"), "l": (1000, "ml"), "litre": (1000, "ml"), "liter": (1000, "ml"),
    "g": (1, "g"), "gm": (1, "g"), "kg": (1000, "g"),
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

        return cls(
            products=products,
            retailers=retailers,
            history=history,
            inventory=inventory,
            products_by_brand=products_by_brand,
            products_by_category=products_by_category,
            scenarios=scenarios,
        )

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


@lru_cache(maxsize=1)
def get_store() -> DataStore:
    """Returns the shared store, reading the workbook on the first call only."""
    store = DataStore.load()
    logger.info("Loaded %s", config.DATA_FILE.name)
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
    print(f"\nWorkbook loaded in {load_ms:.0f} ms")


if __name__ == "__main__":
    main()
