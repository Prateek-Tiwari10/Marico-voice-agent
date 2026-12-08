from dataclasses import replace

import pytest

from app.data import Dataset, check_data, load_dataset


@pytest.fixture(scope="module")
def dataset() -> Dataset:
    return load_dataset()


def test_sheet_sizes(dataset):
    assert len(dataset.retailers) == 100
    assert len(dataset.products) == 20
    assert len(dataset.history) == 1000
    assert len(dataset.inventory) == 200
    assert dataset.history.groupby("Retailer_ID").size().eq(10).all()


def test_retailer_lookup_joins_preferences(dataset):
    retailer = dataset.retailer("R001")
    assert retailer["Retailer_Name"] == "Sharma Traders"
    assert retailer["Distributor_ID"] == "D001"
    assert retailer["Do_Not_Call_Flag"] == "Yes"
    assert retailer["Purchase_Frequency_Days"] == 28


def test_unknown_ids(dataset):
    assert dataset.retailer("R999") is None
    assert dataset.product("P999") is None
    assert dataset.available_stock("D001", "P999") == 0


def test_stock_lookup(dataset):
    assert dataset.available_stock("D001", "P001") == 134
    assert dataset.available_stock("D005", "P006") == 0


def test_history_has_product_names(dataset):
    history = dataset.history_for("R001")
    assert len(history) == 10
    assert history["Product_Name"].notna().all()


def test_known_issues_are_reported(dataset):
    issues = " | ".join(check_data(dataset))
    assert "README says 100 rows in Distributor_Inventory; workbook has 200" in issues
    assert "README says 20 rows in Call_Scenarios; workbook has 19" in issues
    assert "16 distributor-SKU pairs are out of stock" in issues
    assert "R001 Sharma Traders" in issues


def test_negative_stock_is_reported_not_raised(dataset):
    inventory = dataset.inventory.copy()
    inventory.loc[0, "Available_Stock_Units"] = -5
    issues = check_data(replace(dataset, inventory=inventory))
    assert any("negative stock" in issue for issue in issues)
