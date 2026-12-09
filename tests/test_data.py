from datetime import time

import pandas as pd
import pytest

from app import config
from app.data import DataStore, build_call_context, format_inr, parse_calling_window, parse_pack_size


@pytest.fixture
def store() -> DataStore:
    # A fresh store per test, since reserve_stock changes inventory.
    return DataStore.load()


@pytest.fixture
def sheets() -> dict[str, pd.DataFrame]:
    return pd.read_excel(config.DATA_FILE, sheet_name=None)


def test_counts(store):
    assert len(store.retailers) == 100
    assert len(store.products) == 20
    assert len(store.inventory) == 10
    assert sum(len(records) for records in store.history.values()) == 1000
    assert sum(len(stock) for stock in store.inventory.values()) == 200
    assert len(store.scenarios) == 19


def test_get_product(store):
    product = store.get_product("P001")
    assert product.name == "Parachute Coconut Oil"
    assert product.pack_size == "500 ml"
    assert product.price == 176
    assert (product.pack_value, product.pack_unit) == (500, "ml")


def test_pack_parsing():
    assert parse_pack_size("1 litre") == (1000, "ml")
    assert parse_pack_size("5 litre") == (5000, "ml")
    assert parse_pack_size("40 g") == (40, "g")
    assert parse_pack_size("1 kg") == (1000, "g")
    assert parse_pack_size("a few") is None


def test_calling_window_parsing(store):
    assert parse_calling_window("15:00-17:00") == (time(15, 0), time(17, 0))
    assert parse_calling_window("evening") is None
    retailer = store.get_retailer("R001")
    assert (retailer.calling_window_start, retailer.calling_window_end) == (time(15, 0), time(17, 0))


def test_retailer_merges_preferences(store):
    retailer = store.get_retailer("R001")
    assert retailer.name == "Sharma Traders"
    assert retailer.distributor_id == "D001"
    assert retailer.do_not_call is True
    assert retailer.preferred_brands == ["Set Wet", "Nihar", "Saffola"]
    assert retailer.purchase_frequency_days == 28
    assert store.get_retailer("R002").do_not_call is False


def test_every_retailer_has_ten_history_records(store):
    assert all(len(store.get_history(retailer_id)) == 10 for retailer_id in store.retailers)


def test_unknown_ids(store):
    assert store.get_retailer("R999") is None
    assert store.get_product("P999") is None
    assert store.get_history("R999") == []
    assert store.get_stock("D001", "P999") == 0


def test_stock_lookup(store):
    assert store.get_stock("D001", "P001") == 134
    assert store.get_stock("D005", "P006") == 0


def test_reserve_stock_deducts_when_enough(store):
    assert store.reserve_stock("D001", "P001", 34) is True
    assert store.get_stock("D001", "P001") == 100


def test_reserve_stock_refuses_without_change(store):
    assert store.reserve_stock("D001", "P001", 135) is False
    assert store.reserve_stock("D001", "P001", 0) is False
    assert store.reserve_stock("D005", "P006", 1) is False
    assert store.get_stock("D001", "P001") == 134
    assert store.get_stock("D005", "P006") == 0


def test_products_for_brand_is_case_insensitive(store):
    skus = {product.sku_id for product in store.products_for_brand("parachute")}
    assert len(skus) == 6
    assert skus == {product.sku_id for product in store.products_for_brand("  PARACHUTE ")}


def test_products_in_category(store):
    edible_oils = {product.sku_id for product in store.products_in_category("Edible oil")}
    assert edible_oils == {"P006", "P007", "P008"}


def test_known_issues_are_reported(store):
    issues = " | ".join(store.issues)
    assert "README says 100 rows in Distributor_Inventory; the workbook has 200" in issues
    assert "README says 20 rows in Call_Scenarios; the workbook has 19" in issues
    assert "16 distributor-SKU pairs are out of stock" in issues
    assert "Stock snapshot is dated 2026-11-20" in issues


def test_r001_do_not_call_is_called_out(store):
    assert any("R001 Sharma Traders" in issue and "example call" in issue for issue in store.issues)


def test_bad_stock_is_reported_not_raised(sheets):
    inventory = sheets["Distributor_Inventory"].astype({"Available_Stock_Units": "float"})
    inventory.loc[0, "Available_Stock_Units"] = -5
    inventory.loc[1, "Available_Stock_Units"] = 2.5
    sheets["Distributor_Inventory"] = inventory
    issues = " | ".join(DataStore.from_sheets(sheets).issues)
    assert "1 distributor-SKU pairs have negative stock" in issues
    assert "Available_Stock_Units has 1 blank or non-integer values" in issues


def test_broken_references_are_reported(sheets):
    sheets["Retailer_Master"].loc[0, "Distributor_ID"] = "D099"
    sheets["Retailer_Preferences"] = sheets["Retailer_Preferences"].iloc[1:]
    store = DataStore.from_sheets(sheets)
    issues = " | ".join(store.issues)
    assert "distributor with no inventory: R001" in issues
    assert "Retailers without preferences (treated as do-not-call): R001" in issues
    assert store.get_retailer("R001").do_not_call is True


def test_call_context(store):
    context = build_call_context("R002", store)
    assert context.distributor_id == store.get_retailer("R002").distributor_id
    assert len(context.stock) == 20
    assert len(context.history) == 10
    averages = [record.avg_monthly_qty for record in context.history]
    assert averages == sorted(averages, reverse=True)
    assert context.recommendations == [] and context.cross_sell is None


def test_call_context_stock_is_a_snapshot(store):
    context = build_call_context("R002", store)
    before = context.stock["P001"]
    assert store.reserve_stock(context.distributor_id, "P001", 10) is True
    assert context.stock["P001"] == before
    assert store.get_stock(context.distributor_id, "P001") == before - 10


def test_call_context_unknown_retailer(store):
    with pytest.raises(ValueError):
        build_call_context("R999", store)


def test_call_context_carries_do_not_call(store):
    context = build_call_context("R001", store)
    assert context.retailer.do_not_call is True
    assert "Do-not-call: flagged" in context.prompt_summary()


def test_prompt_summary(store):
    summary = build_call_context("R002", store).prompt_summary()
    assert summary.startswith("Retailer: Modern Kirana Store (R002), Lucknow")
    assert "Calling window: 17:00-19:00" in summary
    assert len(summary.splitlines()) == 16


def test_format_inr():
    assert format_inr(2798) == "₹2,798"
    assert format_inr(155000) == "₹1,55,000"
    assert format_inr(840) == "₹840"
