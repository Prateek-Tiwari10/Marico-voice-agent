import pytest

from app.catalog import match_product, normalise


def skus(result):
    return [product.sku_id for product in result.candidates]


@pytest.mark.parametrize(
    "text, sku_id",
    [
        ("parachute 500 ml", "P001"),
        ("paracute paanch sau", "P001"),
        ("parachute aadha litre", "P001"),
        ("Parachute 500ml wala", "P001"),
        ("parachute coconut oil chhota", "P002"),
        ("saffola gold 5 litre", "P007"),
        ("Saffola Gold one litre", "P006"),
        ("livon serum chhota", "P013"),
        ("set wet gel", "P014"),
        ("setwet hair gel", "P014"),
        ("masala oats", "P011"),
        ("nihar 500 ml", "P018"),
        ("saffola honey", "P019"),
        ("पैराशूट 500 ml", "P001"),
        ("पैराशूट नारियल तेल छोटी बोतल", "P002"),
    ],
)
def test_resolves_to_one_sku(text, sku_id):
    result = match_product(text)
    assert result.status == "resolved", result
    assert skus(result) == [sku_id]


def test_small_bottle_without_line_is_ambiguous():
    result = match_product("parachute chhoti bottle")
    assert result.status == "ambiguous"
    assert sorted(skus(result)) == ["P002", "P004", "P005"]


def test_line_without_size_is_ambiguous():
    result = match_product("saffola gold")
    assert result.status == "ambiguous"
    assert sorted(skus(result)) == ["P006", "P007"]


def test_plain_oats_excludes_masala_variant():
    assert sorted(skus(match_product("saffola oats"))) == ["P009", "P010"]


def test_size_not_in_line_asks_which_pack():
    result = match_product("saffola gold 2 litre")
    assert result.status == "ambiguous"
    assert "no 2000 ml pack" in result.reason
    assert sorted(skus(result)) == ["P006", "P007"]


def test_competitor_product_offers_same_category_alternatives():
    result = match_product("dabur amla")
    assert result.status == "no_match"
    assert result.candidates == []
    assert result.alternatives
    assert {product.category for product in result.alternatives} == {"Coconut oil"}


def test_competitor_honey_offers_saffola_honey():
    result = match_product("dabur honey")
    assert result.status == "no_match"
    assert [product.sku_id for product in result.alternatives] == ["P019"]


def test_unknown_text_is_no_match():
    assert match_product("kuch nahi").status == "no_match"


def test_normalise():
    assert normalise("Paracute 500ML") == "parachute 500 ml"
    assert normalise("safola gold ek litre") == "saffola gold 1 litre"
    assert normalise("दोनों") == "दोनों"
