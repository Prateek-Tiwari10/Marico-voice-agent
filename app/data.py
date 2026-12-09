"""Loads the synthetic workbook, provides lookups and checks the data for known issues.

This module is the only place that knows the data lives in Excel. Swapping in a
database or a distributor management system later means changing this file only.
"""

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pandas as pd

from app import config

logger = logging.getLogger(__name__)

REQUIRED_COLUMNS = {
    "Retailer_Master": [
        "Retailer_ID", "Retailer_Name", "City", "State", "Preferred_Language",
        "Outlet_Type", "Retailer_Segment", "Distributor_ID", "Synthetic_Contact_ID",
        "Estimated_Monthly_Sales_INR",
    ],
    "Product_Master": [
        "SKU_ID", "Brand", "Product_Name", "Pack_Size", "Category", "MRP_INR",
        "Distributor_Billing_Price_INR", "Selling_Unit", "MOQ_Units",
    ],
    "Purchase_History": [
        "Transaction_ID", "Retailer_ID", "SKU_ID", "Order_Date",
        "Last_Order_Quantity_Units", "Previous_Order_Quantity_Units",
        "Average_Monthly_Quantity_Units", "Days_Since_Last_Order",
    ],
    "Distributor_Inventory": [
        "Distributor_ID", "SKU_ID", "Available_Stock_Units", "Stock_Status", "Last_Updated",
    ],
    "Retailer_Preferences": [
        "Retailer_ID", "Preferred_Calling_Window", "Preferred_Language", "Preferred_Brands",
        "Purchase_Frequency_Days", "Typical_Order_Value_INR", "Cross_Sell_Opportunity",
        "Do_Not_Call_Flag",
    ],
    "Call_Scenarios": [
        "Scenario_ID", "Scenario_Name", "Retailer_Statement_or_Setup",
        "Expected_Agent_Behaviour", "Pass_Criteria",
    ],
}

PRODUCT_COLUMNS = ["Brand", "Product_Name", "Pack_Size", "Category"]


class DataError(Exception):
    """Raised when the workbook is structurally unusable (missing sheet or column)."""


@dataclass(frozen=True)
class Dataset:
    """All workbook sheets plus a retailer table joined with preferences."""

    readme: pd.DataFrame
    retailer_master: pd.DataFrame
    products: pd.DataFrame
    history: pd.DataFrame
    inventory: pd.DataFrame
    preferences: pd.DataFrame
    scenarios: pd.DataFrame
    retailers: pd.DataFrame

    def retailer(self, retailer_id: str) -> dict | None:
        """Returns one retailer's master and preference fields, or None if unknown."""
        rows = self.retailers[self.retailers["Retailer_ID"] == retailer_id]
        return rows.iloc[0].to_dict() if len(rows) else None

    def product(self, sku_id: str) -> dict | None:
        """Returns one product row, or None if the SKU does not exist."""
        rows = self.products[self.products["SKU_ID"] == sku_id]
        return rows.iloc[0].to_dict() if len(rows) else None

    def history_for(self, retailer_id: str) -> pd.DataFrame:
        """Returns a retailer's purchase history with product names attached."""
        rows = self.history[self.history["Retailer_ID"] == retailer_id]
        return rows.merge(self.products[["SKU_ID", *PRODUCT_COLUMNS]], on="SKU_ID", how="left")

    def available_stock(self, distributor_id: str, sku_id: str) -> int:
        """Returns units available at a distributor; an unknown pair counts as zero stock."""
        inventory = self.inventory
        rows = inventory[
            (inventory["Distributor_ID"] == distributor_id) & (inventory["SKU_ID"] == sku_id)
        ]
        return int(rows.iloc[0]["Available_Stock_Units"]) if len(rows) else 0

    def distributor_stock(self, distributor_id: str) -> pd.DataFrame:
        """Returns a distributor's full stock list with product details."""
        rows = self.inventory[self.inventory["Distributor_ID"] == distributor_id]
        return rows.merge(self.products, on="SKU_ID", how="left")


def _clean_strings(frame: pd.DataFrame) -> pd.DataFrame:
    frame = frame.copy()
    for column in frame.columns:
        if pd.api.types.is_string_dtype(frame[column]):
            frame[column] = frame[column].str.strip()
    return frame


def _require_columns(sheets: dict[str, pd.DataFrame]) -> None:
    for sheet, columns in REQUIRED_COLUMNS.items():
        if sheet not in sheets:
            raise DataError(f"Workbook is missing sheet '{sheet}'")
        missing = [c for c in columns if c not in sheets[sheet].columns]
        if missing:
            raise DataError(f"Sheet '{sheet}' is missing columns: {', '.join(missing)}")


def load_dataset(path: Path = config.DATA_FILE) -> Dataset:
    """Loads and normalises the workbook at the given path."""
    if not path.exists():
        raise DataError(f"Data file not found: {path}")
    sheets = pd.read_excel(path, sheet_name=None)
    _require_columns(sheets)
    sheets = {name: _clean_strings(frame) for name, frame in sheets.items()}

    preferences = sheets["Retailer_Preferences"]
    preferences["Do_Not_Call_Flag"] = preferences["Do_Not_Call_Flag"].str.title()

    # Preferred_Language appears in both sheets; the master copy is kept and the
    # sanity check reports any disagreement.
    retailers = sheets["Retailer_Master"].merge(
        preferences.drop(columns=["Preferred_Language"]), on="Retailer_ID", how="left"
    )

    return Dataset(
        readme=sheets.get("README", pd.DataFrame()),
        retailer_master=sheets["Retailer_Master"],
        products=sheets["Product_Master"],
        history=sheets["Purchase_History"],
        inventory=sheets["Distributor_Inventory"],
        preferences=preferences,
        scenarios=sheets["Call_Scenarios"],
        retailers=retailers,
    )


@lru_cache(maxsize=1)
def get_dataset() -> Dataset:
    """Returns the shared dataset, loading it once per process."""
    dataset = load_dataset()
    issues = check_data(dataset)
    logger.info("Loaded %s", config.DATA_FILE.name)
    if issues:
        logger.warning("%d data issues found; run 'python -m app.data' for details", len(issues))
    return dataset


def _readme_record_counts(readme: pd.DataFrame) -> dict[str, int]:
    """Parses the README 'Records' line into claimed row counts per sheet."""
    # Ordered so that "distributor-SKU inventory rows" matches inventory before SKU.
    keywords = {
        "inventory": "Distributor_Inventory",
        "purchase": "Purchase_History",
        "preference": "Retailer_Preferences",
        "scenario": "Call_Scenarios",
        "sku": "Product_Master",
        "retailer": "Retailer_Master",
    }
    text = " ".join(readme.astype(str).to_numpy().ravel())
    match = re.search(r"Records\s+(.*?)(?:\.\s|$)", text)
    if not match:
        return {}
    claims = {}
    for count, label in re.findall(r"([\d,]+)\s+([^;]+)", match.group(1)):
        for keyword, sheet in keywords.items():
            if keyword in label.lower():
                claims[sheet] = int(count.replace(",", ""))
                break
    return claims


def _sheet_sizes(dataset: Dataset) -> dict[str, int]:
    return {
        "Retailer_Master": len(dataset.retailer_master),
        "Product_Master": len(dataset.products),
        "Purchase_History": len(dataset.history),
        "Distributor_Inventory": len(dataset.inventory),
        "Retailer_Preferences": len(dataset.preferences),
        "Call_Scenarios": len(dataset.scenarios),
    }


def _check_readme_counts(dataset: Dataset) -> list[str]:
    sizes = _sheet_sizes(dataset)
    return [
        f"README says {claimed} rows in {sheet}; workbook has {sizes[sheet]}"
        for sheet, claimed in _readme_record_counts(dataset.readme).items()
        if claimed != sizes[sheet]
    ]


def _check_references(dataset: Dataset) -> list[str]:
    issues = []
    retailer_ids = set(dataset.retailer_master["Retailer_ID"])
    sku_ids = set(dataset.products["SKU_ID"])
    distributor_ids = set(dataset.inventory["Distributor_ID"])

    for name, frame, column in [
        ("Retailer_Master", dataset.retailer_master, "Retailer_ID"),
        ("Product_Master", dataset.products, "SKU_ID"),
        ("Retailer_Preferences", dataset.preferences, "Retailer_ID"),
    ]:
        duplicates = frame[column][frame[column].duplicated()].tolist()
        if duplicates:
            issues.append(f"{name} has duplicate {column}: {', '.join(duplicates)}")

    missing_prefs = retailer_ids - set(dataset.preferences["Retailer_ID"])
    if missing_prefs:
        issues.append(f"Retailers without preferences: {', '.join(sorted(missing_prefs))}")

    unknown = set(dataset.history["Retailer_ID"]) - retailer_ids
    if unknown:
        issues.append(f"Purchase history has unknown retailers: {', '.join(sorted(unknown))}")
    unknown = (set(dataset.history["SKU_ID"]) | set(dataset.inventory["SKU_ID"])) - sku_ids
    if unknown:
        issues.append(f"History or inventory has unknown SKUs: {', '.join(sorted(unknown))}")
    unknown = set(dataset.retailer_master["Distributor_ID"]) - distributor_ids
    if unknown:
        issues.append(f"Retailers mapped to distributors with no inventory: {', '.join(sorted(unknown))}")

    expected_pairs = len(distributor_ids) * len(sku_ids)
    actual_pairs = len(dataset.inventory[["Distributor_ID", "SKU_ID"]].drop_duplicates())
    if actual_pairs < expected_pairs:
        issues.append(
            f"Inventory covers {actual_pairs} of {expected_pairs} distributor-SKU pairs; "
            "missing pairs are treated as zero stock"
        )

    duplicate_history = dataset.history.duplicated(["Retailer_ID", "SKU_ID"]).sum()
    if duplicate_history:
        issues.append(f"Purchase history has {duplicate_history} repeated retailer-SKU rows")

    languages = dataset.retailer_master[["Retailer_ID", "Preferred_Language"]].merge(
        dataset.preferences[["Retailer_ID", "Preferred_Language"]], on="Retailer_ID"
    )
    mismatched = languages[languages["Preferred_Language_x"] != languages["Preferred_Language_y"]]
    if len(mismatched):
        issues.append(
            "Preferred language differs between master and preferences for: "
            + ", ".join(mismatched["Retailer_ID"])
        )
    return issues


def _check_stock(dataset: Dataset) -> list[str]:
    issues = []
    inventory = dataset.inventory.merge(dataset.products, on="SKU_ID", how="left")

    negative = inventory[inventory["Available_Stock_Units"] < 0]
    if len(negative):
        issues.append(f"{len(negative)} inventory rows have negative stock")

    is_zero = inventory["Available_Stock_Units"] == 0
    says_out = inventory["Stock_Status"].str.lower() == "out of stock"
    inconsistent = inventory[is_zero != says_out]
    if len(inconsistent):
        issues.append(f"{len(inconsistent)} inventory rows have a Stock_Status that disagrees with the units")

    out_of_stock = inventory[is_zero]
    if len(out_of_stock):
        by_distributor = [
            f"{distributor} ({', '.join(rows['Product_Name'] + ' ' + rows['Pack_Size'])})"
            for distributor, rows in out_of_stock.groupby("Distributor_ID")
        ]
        issues.append(
            f"{len(out_of_stock)} distributor-SKU pairs are out of stock: " + "; ".join(by_distributor)
        )

    dates = sorted(dataset.inventory["Last_Updated"].astype(str).unique())
    if len(dates) > 1:
        issues.append(f"Stock snapshot has mixed dates: {', '.join(dates)}")
    elif dates and dates[0] != str(config.DATA_SNAPSHOT_DATE):
        issues.append(f"Stock snapshot is dated {dates[0]}, config expects {str(config.DATA_SNAPSHOT_DATE)}")
    return issues


def _check_history(dataset: Dataset) -> list[str]:
    issues = []
    history = dataset.history
    quantity_columns = [
        "Last_Order_Quantity_Units", "Previous_Order_Quantity_Units", "Average_Monthly_Quantity_Units",
    ]
    non_positive = (history[quantity_columns] <= 0).any(axis=1).sum()
    if non_positive:
        issues.append(f"{non_positive} purchase-history rows have zero or negative quantities")

    # Order_Date + Days_Since_Last_Order should land on the snapshot date for every row.
    implied = pd.to_datetime(history["Order_Date"]) + pd.to_timedelta(history["Days_Since_Last_Order"], unit="D")
    implied_dates = sorted(implied.dt.strftime("%Y-%m-%d").unique())
    if implied_dates != [str(config.DATA_SNAPSHOT_DATE)]:
        issues.append(
            "Days_Since_Last_Order does not match a single snapshot date "
            f"(implied: {', '.join(implied_dates[:5])})"
        )
    return issues


def _check_calling_rules(dataset: Dataset) -> list[str]:
    issues = []
    blocked = dataset.retailers[dataset.retailers["Do_Not_Call_Flag"] == "Yes"]
    if len(blocked):
        names = ", ".join(blocked["Retailer_ID"] + " " + blocked["Retailer_Name"])
        message = f"{len(blocked)} retailers are marked Do_Not_Call and will not be called: {names}"
        if "R001" in set(blocked["Retailer_ID"]):
            message += " (R001 is the retailer in the brief's sample call)"
        issues.append(message)

    below_moq = dataset.products[dataset.products["MOQ_Units"] < 1]
    if len(below_moq):
        issues.append(f"Products with MOQ below 1: {', '.join(below_moq['SKU_ID'])}")

    issues.append(
        "No box or case pack size is supplied for any SKU; box quantities must be "
        "clarified in pieces with the retailer"
    )
    return issues


def check_data(dataset: Dataset) -> list[str]:
    """Returns human-readable data issues. Known issues are reported, never raised."""
    return (
        _check_readme_counts(dataset)
        + _check_references(dataset)
        + _check_stock(dataset)
        + _check_history(dataset)
        + _check_calling_rules(dataset)
    )


def summarise(dataset: Dataset) -> list[str]:
    """Returns a short description of what the workbook contains."""
    sizes = _sheet_sizes(dataset)
    retailers = dataset.retailers
    languages = retailers["Preferred_Language"].value_counts()
    history_dates = dataset.history["Order_Date"]
    return [
        *(f"{sheet:<22} {rows:>5} rows" for sheet, rows in sizes.items()),
        "",
        f"Distributors           {dataset.inventory['Distributor_ID'].nunique()}",
        f"Cities                 {retailers['City'].nunique()}",
        "Languages              " + ", ".join(f"{name} {count}" for name, count in languages.items()),
        f"Order dates            {history_dates.min()} to {history_dates.max()}",
        f"Stock snapshot         {', '.join(sorted(dataset.inventory['Last_Updated'].astype(str).unique()))}",
        f"Do-not-call retailers  {(retailers['Do_Not_Call_Flag'] == 'Yes').sum()}",
        f"Out-of-stock pairs     {(dataset.inventory['Available_Stock_Units'] == 0).sum()}",
    ]


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    dataset = load_dataset()
    print(f"Workbook: {config.DATA_FILE.relative_to(config.BASE_DIR)}\n")
    print("\n".join(summarise(dataset)))
    issues = check_data(dataset)
    print(f"\nData issues ({len(issues)}):")
    for issue in issues:
        print(f"  - {issue}")


if __name__ == "__main__":
    main()
