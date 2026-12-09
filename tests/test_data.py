from datetime import time

import pytest

from app.data import DataStore, parse_calling_window, parse_pack_size


@pytest.fixture
def store() -> DataStore:
    # A fresh store per test, since reserve_stock changes inventory.
    return DataStore.load()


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
