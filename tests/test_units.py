from datetime import date

import pytest

from app.data import PurchaseRecord, get_store
from app.units import resolve


def products(*sku_ids):
    return [get_store().get_product(sku_id) for sku_id in sku_ids]


def usual(sku_id, avg_monthly_qty=4):
    return PurchaseRecord("R000", sku_id, date(2026, 11, 1), 2, 2, avg_monthly_qty, 19)


def test_pieces():
    result = resolve(products("P001"), 15, "piece")
    assert (result.kind, result.sku_id, result.packs) == ("resolved", "P001", 15)


def test_unknown_unit_is_read_as_pieces():
    assert resolve(products("P001"), 15, "unknown").packs == 15


def test_dozen():
    result = resolve(products("P014"), 2, "dozen")
    assert (result.sku_id, result.packs) == ("P014", 24)


def test_litres_with_several_fitting_packs_asks():
    result = resolve(products("P006", "P007"), 10, "litre")
    assert result.kind == "clarify"
    assert result.reason == "which_pack"
    assert result.options == (("P006", 10), ("P007", 2))


def test_litres_proposes_usual_pack_from_history():
    result = resolve(products("P006", "P007"), 10, "litre", history=[usual("P007")])
    assert (result.kind, result.sku_id, result.packs) == ("resolved", "P007", 2)
    assert result.needs_confirmation is True


def test_litres_with_one_fitting_pack_resolves():
    result = resolve(products("P006", "P007"), 3, "litre")
    assert (result.kind, result.sku_id, result.packs) == ("resolved", "P006", 3)


def test_amount_that_does_not_split_asks():
    assert resolve(products("P007"), 3, "litre").reason == "uneven_amount"


def test_weight_for_volume_product_asks():
    assert resolve(products("P006"), 2, "kg").reason == "weight_volume_mismatch"


def test_grams_for_weight_product():
    result = resolve(products("P009", "P010"), 2, "kg")
    assert result.reason == "which_pack"
    assert result.options == (("P009", 4), ("P010", 2))


@pytest.mark.parametrize("unit", ["box", "case", "boxes", "peti"])
def test_box_or_case_asks_for_pieces(unit):
    assert resolve(products("P001"), 2, unit).reason == "box_size_unknown"


def test_packet_for_sachet_product_asks():
    assert resolve(products("P011"), 5, "packet").reason == "packet_or_sachet"


def test_sachet_for_sachet_product():
    result = resolve(products("P011"), 5, "sachet")
    assert (result.kind, result.sku_id, result.packs) == ("resolved", "P011", 5)


def test_sachet_for_bottle_product_asks():
    assert resolve(products("P001"), 5, "sachet").reason == "not_sold_in_sachets"


@pytest.mark.parametrize(
    "quantity, reason",
    [(None, "quantity_missing"), ("thoda", "quantity_missing"), (2.5, "quantity_not_whole"),
     (0, "quantity_not_positive"), (-3, "quantity_not_positive")],
)
def test_bad_quantities_ask(quantity, reason):
    result = resolve(products("P001"), quantity, "piece")
    assert (result.kind, result.reason) == ("clarify", reason)


def test_ambiguous_candidates_ask_with_options():
    result = resolve(products("P002", "P004", "P005"), 10, "piece")
    assert result.reason == "which_product"
    assert result.options == (("P002", 10), ("P004", 10), ("P005", 10))


def test_no_candidates_asks():
    assert resolve([], 10, "piece").reason == "no_product"
