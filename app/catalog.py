"""Matches what a retailer said about a product to catalogue SKUs.

Rule-based and deterministic, so every match can be explained and tested: normalise
the text, narrow by brand, then product line, then pack size or a size word. One
candidate left means resolved; several mean the agent must ask; none means the
product is not in the Marico catalogue and same-category alternatives are offered.
"""

import re
from dataclasses import dataclass, field

from app.data import DataStore, Product, get_store

DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

# STT in code-mix mode usually keeps brand names in Latin script, but not always.
DEVANAGARI_WORDS = {
    "पैराशूट": "parachute", "पैराशुट": "parachute", "पेराशूट": "parachute",
    "सफोला": "saffola", "सफ़ोला": "saffola", "लिवॉन": "livon", "लिवोन": "livon",
    "सेट वेट": "set wet", "सेटवेट": "set wet", "निहार": "nihar",
    "नारियल": "nariyal", "तेल": "tel", "बोतल": "bottle", "गोल्ड": "gold", "एक्टिव": "active",
    "ओट्स": "oats", "मसाला": "masala", "सीरम": "serum", "जेल": "gel", "डियो": "deo",
    "क्रीम": "cream", "शहद": "honey", "हनी": "honey", "पीनट": "peanut", "बटर": "butter",
    "छोटा": "chhota", "छोटी": "chhoti", "छोटे": "chhote", "बड़ा": "bada", "बड़ी": "badi",
    "बड़े": "bade", "बडा": "bada", "बडी": "badi", "लीटर": "litre", "मिली": "ml", "एमएल": "ml",
    "ग्राम": "g", "किलो": "kg", "आधा": "aadha", "आधी": "aadha", "वाला": "wala", "वाली": "wala",
    "एक": "ek", "दो": "do", "तीन": "teen", "चार": "char", "पांच": "paanch", "पाँच": "paanch",
    "दस": "das", "बीस": "bees", "पचास": "pachaas", "सौ": "sau",
}

SPELLING_FIXES = [
    (r"\bpar+a\s?(?:chute|chut|cute|shoot|shut|shute|choot|sute)\b", "parachute"),
    (r"\bsa+f+o+l+a+\b", "saffola"),
    (r"\bset\s?wet\b", "set wet"),
    (r"\b(?:advance|advanced|advanse|advansed)\b", "advansed"),
    (r"\b(?:livon|liwon|lavon|livan)\b", "livon"),
    (r"\bnih?aa?r\b", "nihar"),
    (r"\baloevera\b", "aloe vera"),
    (r"\bdeodrant\b", "deodorant"),
    (r"\b(?:ltr|ltrs|liter|liters|litres|lit|l)\b", "litre"),
    (r"\b(?:gm|gms|gram|grams|grm)\b", "g"),
    (r"\b(?:kgs|kilo|kilos|kilogram|kilograms)\b", "kg"),
    (r"\b(?:mls|millilitre|milliliter)\b", "ml"),
]

NUMBER_WORDS = {
    "ek": 1, "one": 1, "do": 2, "two": 2, "teen": 3, "three": 3, "char": 4, "chaar": 4, "four": 4,
    "paanch": 5, "panch": 5, "paach": 5, "five": 5, "das": 10, "dus": 10, "ten": 10,
    "bees": 20, "twenty": 20, "pachaas": 50, "pachas": 50, "fifty": 50,
}

# A query word mapped to the text it must find in the product name.
LINE_KEYWORDS = {
    "coconut": "coconut oil", "nariyal": "coconut oil", "gold": "gold", "active": "active",
    "oats": "oats", "masala": "masala", "serum": "serum", "gel": "gel", "deo": "deodorant",
    "deodorant": "deodorant", "cream": "cream", "honey": "honey", "peanut": "peanut butter",
    "butter": "peanut butter", "jasmine": "jasmine", "chameli": "jasmine", "aloe": "aloe vera",
    "advansed": "advansed", "naturals": "naturals",
}

# Variants are only picked when named: "Saffola Oats" should not match Masala Oats.
VARIANT_WORDS = ("masala", "advansed")

LIQUID_WORDS = {"bottle", "tel", "oil"}
SMALL_WORDS = {"chhota", "chhoti", "chhote", "chota", "choti", "chote", "small", "smaller"}
LARGE_WORDS = {"bada", "badi", "bade", "bara", "bari", "big", "bigger", "large"}

COMPETITOR_BRANDS = [
    "dabur", "bajaj", "keo karpin", "clinic plus", "fortune", "dhara", "gemini", "sundrop",
    "quaker", "kellogg", "kelloggs", "gatsby", "fogg", "axe", "brylcreem", "patanjali",
]

# Checked in order: product-type words first, then competitor brands they usually mean.
CATEGORY_HINTS = [
    ("honey", "Foods"), ("peanut", "Foods"), ("oats", "Foods"), ("muesli", "Foods"),
    ("cornflakes", "Foods"), ("sunflower", "Edible oil"), ("refined", "Edible oil"),
    ("cooking", "Edible oil"), ("mustard", "Edible oil"), ("sarson", "Edible oil"),
    ("soyabean", "Edible oil"), ("groundnut", "Edible oil"), ("gel", "Personal care"),
    ("deo", "Personal care"), ("deodorant", "Personal care"), ("serum", "Personal care"),
    ("cream", "Personal care"), ("perfume", "Personal care"), ("amla", "Coconut oil"),
    ("hair oil", "Coconut oil"), ("almond", "Coconut oil"), ("badam", "Coconut oil"),
    ("coconut", "Coconut oil"), ("nariyal", "Coconut oil"), ("fortune", "Edible oil"),
    ("dhara", "Edible oil"), ("gemini", "Edible oil"), ("sundrop", "Edible oil"),
    ("quaker", "Foods"), ("kellogg", "Foods"), ("kelloggs", "Foods"), ("gatsby", "Personal care"),
    ("fogg", "Personal care"), ("axe", "Personal care"), ("brylcreem", "Personal care"),
    ("dabur", "Coconut oil"), ("bajaj", "Coconut oil"), ("keo karpin", "Coconut oil"),
    ("clinic plus", "Coconut oil"), ("tel", "Coconut oil"),
]

MAX_ALTERNATIVES = 3


@dataclass(frozen=True)
class MatchResult:
    status: str                      # "resolved" | "ambiguous" | "no_match"
    candidates: list[Product]
    reason: str
    alternatives: list[Product] = field(default_factory=list)

    @property
    def product(self) -> Product | None:
        return self.candidates[0] if self.status == "resolved" else None


def _number_word(match: re.Match) -> str:
    return str(NUMBER_WORDS[match.group(1)])


def normalise(text: str) -> str:
    """Lowercases, maps Devanagari and common misspellings to catalogue words, and
    turns spoken sizes ('paanch sau', 'aadha litre') into digits with units."""
    text = text.translate(DEVANAGARI_DIGITS)
    for word in sorted(DEVANAGARI_WORDS, key=len, reverse=True):
        # \b does not work inside Devanagari (vowel signs are not word characters).
        text = re.sub(rf"(?<![\u0900-\u097F]){word}(?![\u0900-\u097F])", f" {DEVANAGARI_WORDS[word]} ", text)
    text = text.lower()
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
    text = re.sub(r"[^\w.\u0900-\u097F]+|_", " ", text)
    text = re.sub(r"(\d)([a-z])", r"\1 \2", text)
    text = re.sub(r"([a-z])(\d)", r"\1 \2", text)
    for pattern, replacement in SPELLING_FIXES:
        text = re.sub(pattern, replacement, text)

    text = re.sub(r"\b(?:aadha|adha|aadhi|half)\s+litre\b", "500 ml", text)
    text = re.sub(r"\b(?:aadha|adha|aadhi|half)\s+kg\b", "500 g", text)
    numbers = "|".join(NUMBER_WORDS)
    text = re.sub(rf"\b({numbers})\s+(?:sau|hundred)\b", lambda m: str(NUMBER_WORDS[m.group(1)] * 100), text)
    text = re.sub(r"\b(?:sau|hundred)\b(?=\s+(?:ml|g)\b)", "100", text)
    text = re.sub(rf"\b({numbers})(?=\s+(?:ml|litre|g|kg)\b)", _number_word, text)
    return " ".join(text.split())


def _has_phrase(query: str, phrase: str) -> bool:
    return re.search(rf"\b{re.escape(phrase)}\b", query) is not None


def _spoken_size(query: str) -> tuple[float, str | None] | None:
    """Returns the pack size in base units ('1 litre' -> (1000, 'ml')); a bare number has no unit."""
    match = re.search(r"\b(\d+(?:\.\d+)?)\s*(ml|litre|g|kg)\b", query)
    if match:
        value, unit = float(match.group(1)), match.group(2)
        factor, base = {"ml": (1, "ml"), "litre": (1000, "ml"), "g": (1, "g"), "kg": (1000, "g")}[unit]
        return value * factor, base
    match = re.search(r"\b(\d+(?:\.\d+)?)\b", query)
    return (float(match.group(1)), None) if match else None


def _size_label(size: tuple[float, str | None]) -> str:
    value, unit = size
    return f"{value:g} {unit}" if unit else f"{value:g}"


def _alternatives(query: str, store: DataStore, keyword_matches: list[Product]) -> list[Product]:
    """Picks in-catalogue alternatives for a product Marico does not sell, one per product line."""
    products = keyword_matches
    if not products:
        category = next((c for hint, c in CATEGORY_HINTS if _has_phrase(query, hint)), None)
        products = store.products_in_category(category) if category else []
    by_name: dict[str, Product] = {}
    for product in products:
        by_name.setdefault(product.name, product)
    return list(by_name.values())[:MAX_ALTERNATIVES]


def _by_keywords(products: list[Product], keywords: list[str], words: set[str]) -> list[Product]:
    for keyword in keywords:
        products = [p for p in products if LINE_KEYWORDS[keyword] in p.name.lower()]
    if keywords:
        plain = [
            p for p in products
            if not any(variant in p.name.lower() and variant not in words for variant in VARIANT_WORDS)
        ]
        products = plain or products
    return products


def match_product(text: str, store: DataStore | None = None) -> MatchResult:
    """Returns the catalogue products the text could mean, best first."""
    store = store or get_store()
    query = normalise(text)
    words = set(query.split())
    all_products = list(store.products.values())

    brands = [brand for brand in store.products_by_brand if _has_phrase(query, brand)]
    keywords = [keyword for keyword in LINE_KEYWORDS if keyword in words]
    size = _spoken_size(query)
    competitor = any(_has_phrase(query, name) for name in COMPETITOR_BRANDS)

    if competitor and not brands:
        alternatives = _alternatives(query, store, _by_keywords(all_products, keywords, words) if keywords else [])
        return MatchResult("no_match", [], "not a Marico product", alternatives)
    if not brands and not keywords and size is None:
        return MatchResult("no_match", [], "no Marico product named", _alternatives(query, store, []))

    candidates = [p for p in all_products if p.brand.lower() in brands] if brands else all_products
    candidates = _by_keywords(candidates, keywords, words)
    if not candidates:
        alternatives = _alternatives(query, store, _by_keywords(all_products, keywords, words))
        return MatchResult("no_match", [], "no such product in the catalogue", alternatives)

    liquids = [p for p in candidates if p.pack_unit == "ml"]
    if words & LIQUID_WORDS and liquids:
        candidates = liquids

    reason = "matched"
    if size is not None:
        value, unit = size
        sized = [p for p in candidates if p.pack_value == value and (unit is None or p.pack_unit == unit)]
        if not sized:
            return MatchResult("ambiguous", candidates, f"no {_size_label(size)} pack; ask which pack")
        candidates = sized
    elif words & (SMALL_WORDS | LARGE_WORDS) and len({p.pack_unit for p in candidates}) == 1:
        pick = min if words & SMALL_WORDS else max
        target = pick(p.pack_value for p in candidates)
        candidates = [p for p in candidates if p.pack_value == target]
        reason = "smallest pack" if pick is min else "largest pack"

    if len(candidates) == 1:
        return MatchResult("resolved", candidates, reason)
    return MatchResult("ambiguous", candidates, "several products match; ask which one")
