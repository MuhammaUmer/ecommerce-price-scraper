"""Canonical category mapping (2026-12-10 Day-1 strengthening).

Raw Shopify product_type values are often marketing phrases
("For Dark Spots + Discoloration", "Ft. New Pomegranate Shade"), which
inflated category counts to ~49 in the Cocokind run. This module maps a
product (title + raw type) to one canonical format category so category
coverage compares like with like. Beauty formats are mapped in detail;
other verticals fall back to the matching engine's domain, then to the
normalised raw label.
"""
import re
from typing import Optional

# Ordered: first match wins. Bundle/kit before format so
# "Brightening & Exfoliating Bundle" counts as a bundle, not exfoliant.
_FORMAT_RULES = [
    ("Utility / Add-on", r"shipping protection|package protection|gift note|warranty"),
    ("Gift Card", r"gift card|e-?gift|gift certificate"),
    ("Sample", r"\bsample\b|\bgwp\b|gift with purchase"),
    ("Merch / Apparel", r"t-?shirt|hoodie|sweatshirt|\bmerch\b"),
    ("Bundle / Kit", r"bundle|\bkit\b|\bduo\b|\btrio\b|\bset\b|routine|collection box"),
    ("Patch", r"\bpatch(es)?\b|hydrocolloid|pimple patch|under eye (mask|patch)"),
    ("Lip Care", r"\blip\b|lipstick|lip balm|lip gloss|tinted balm|glossy balm"),
    ("Eye Care", r"under eye|eye cream|eye mask|eye serum|\bmascara\b|eyeliner|bright eyes"),
    ("Sunscreen / SPF", r"sunscreen|\bspf\b|sun cream"),
    ("Cleanser", r"cleanser|cleansing|face wash|cleansing bar|soap bar|\bfaded bar\b"),
    ("Toner / Mist", r"\btoner\b|\bmist\b|essence|facial spray"),
    ("Exfoliant", r"exfoliat|peel pad|peel\b|\baha\b|\bbha\b|glycolic|salicylic"),
    ("Serum / Treatment", r"\bserum\b|treatment|retinol|vitamin c|niacinamide|spot cream|post-blemish|pimple correct|dark spot correct"),
    ("Mask", r"\bmask\b|clay mask|sheet mask"),
    ("Moisturizer / Cream", r"moistur|cream|lotion|\bbalm\b|butter|ointment"),
    ("Body Care", r"body serum|body lotion|body wash|body cream|body oil|ingrown|kp\b|deodorant"),
    ("Hair Care", r"shampoo|conditioner|hair oil|hair mask|scalp"),
    ("Tool / Accessory", r"tube key|soap dish|drying dish|headband|hair clip|travel bag|dopp|gua sha|roller|applicator|cotton rounds"),
]

_BEAUTY_HINT = re.compile(
    r"skin|dark spot|discoloration|hyperpigmentation|acne|blemish|hydrat|"
    r"brightening|eczema|dry|texture|pore|glow|soothing|calming|clarifying|"
    r"skincare|beauty|cosmetic|shade|balm|serum|cream",
    re.I,
)


def canonical_category(title: Optional[str], product_type: Optional[str]) -> str:
    """Return one canonical category label for a product."""
    text = f"{title or ''} {product_type or ''}".lower()
    for label, pattern in _FORMAT_RULES:
        if re.search(pattern, text):
            return label
    if _BEAUTY_HINT.search(text):
        return "Skincare (Other)"
    # Non-beauty: reuse matching-engine domain mapping on the raw label.
    try:
        from intelligence.matching_engine import ProductMatchingEngine

        dom = ProductMatchingEngine.normalize_category_domain(product_type or "")
        if dom:
            return dom.replace("_", " ").title()
        norm = ProductMatchingEngine.normalize_text(product_type or "")
        if norm:
            return norm.title()
    except Exception:
        pass
    return "Uncategorized"
