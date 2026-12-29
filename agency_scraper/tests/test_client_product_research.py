"""Tests for Client Product Research (PriceEye, 2026-11-26).

No live Gemini calls in pytest: the advisor is tested with a mocked
generate function, or with advisor=None (rule-based research).
"""
import csv
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from intelligence.ai_advisor import AI_SOURCE, FALLBACK_SOURCE, GeminiAdvisor
from intelligence.client_product_research import (
    MAX_RESEARCH_PRODUCTS,
    RULE_SOURCE,
    accumulate_pushed,
    build_research_prompt,
    parse_gemini_research,
    researched_to_csv_text,
    researched_to_shopify_rows,
    research_products,
    rule_based_research,
    validate_research_products,
    write_researched_csv,
)
from intelligence.products_to_add import SHOPIFY_IMPORT_COLUMNS


def _catalogue():
    return {
        "client_products": [
            {"title": "Nike Air Max 90", "vendor": "Nike", "product_type": "Footwear",
             "price": 120.00, "currency": "USD", "store_domain": "packershoes.com",
             "product_url": "https://packershoes.com/products/nike-air-max-90"},
        ],
        "competitor_products": [
            {"title": "Nike Air Max 90", "vendor": "Nike", "product_type": "Footwear",
             "price": 110.00, "currency": "USD", "store_domain": "bdgastore.com",
             "product_url": "https://bdgastore.com/products/nike-air-max-90"},
            {"title": "Puma Running Shoes", "vendor": "Puma", "product_type": "Footwear",
             "price": 90.00, "currency": "USD", "store_domain": "bdgastore.com",
             "product_url": "https://bdgastore.com/products/puma-running-shoes"},
        ],
    }


def _product(name="Nike Air Max 90", description="Running shoes", quantity=2,
             brand="Nike", price=None):
    return {"product_name": name, "description": description,
            "quantity": quantity, "brand": brand, "price_usd": price}


MOCK_ANSWER = (
    "Category: Footwear\n"
    "Price range USD: 110.00-120.00\n"
    "Advice: This is a strong match for the store's footwear range and the competitor price gives a clear reference point.\n"
    "Match: Yes — bdgastore.com"
)


def _live_advisor():
    return GeminiAdvisor(cache_path=None, retry_delays=(0, 0),
                         generate_fn=lambda prompt: MOCK_ANSWER)


def _dead_advisor():
    return GeminiAdvisor(cache_path=None, retry_delays=(0, 0),
                         generate_fn=lambda prompt: None)


# --- validation -----------------------------------------------------------
def test_empty_name_rejected():
    valid, errors = validate_research_products([_product(name="   "), _product(name="Good Shoes")])
    assert len(valid) == 1
    assert valid[0]["product_name"] == "Good Shoes"
    assert errors and "name is required" in errors[0]


def test_quantity_zero_or_negative_or_text_rejected():
    for bad_qty in (0, -3, "lots"):
        valid, errors = validate_research_products([_product(quantity=bad_qty)])
        assert valid == [], bad_qty
        assert errors and "quantity" in errors[0].lower()


def test_quantity_missing_defaults_to_one():
    valid, errors = validate_research_products([{"product_name": "Blue Hoodie"}])
    assert len(valid) == 1 and valid[0]["quantity"] == 1
    assert errors == []


def test_price_negative_rejected():
    valid, errors = validate_research_products([_product(price=-5.0)])
    assert valid == []
    assert errors and "price" in errors[0].lower()


def test_max_ten_products_per_batch():
    products = [_product(name=f"Product {i}") for i in range(11)]
    valid, errors = validate_research_products(products)
    assert len(valid) == MAX_RESEARCH_PRODUCTS == 10
    assert any("10" in err for err in errors)


# --- Gemini parsing -------------------------------------------------------
def test_gemini_answer_parsing_extracts_fields():
    parsed = parse_gemini_research(MOCK_ANSWER, _product())
    assert parsed["suggested_category"] == "Footwear"
    assert parsed["price_low"] == 110.00 and parsed["price_high"] == 120.00
    assert "strong match" in parsed["ai_advice"]
    assert parsed["match_found"] is True
    assert parsed["matched_store"] == "bdgastore.com"


def test_parsed_price_ignored_when_no_catalogue_match():
    # Gemini invents a price, but nothing similar exists in the catalogue:
    # research_products must blank the price and say no competitor price.
    catalogue = {"client_products": [], "competitor_products": [
        {"title": "Leather Handbag", "vendor": "Coach", "product_type": "Bags",
         "price": 250.00, "currency": "USD", "store_domain": "bdgastore.com",
         "product_url": "https://bdgastore.com/products/handbag"},
    ]}
    researched = research_products([_product()], _live_advisor(), catalogue, sleep_seconds=0)
    assert len(researched) == 1
    row = researched[0]
    assert row["match_found"] is False
    assert row["suggested_price_low"] is None and row["suggested_price_high"] is None
    assert row["suggested_price_usd"] is None


def test_no_invented_sales_words_in_parsed_advice():
    answer = (
        "Category: Footwear\n"
        "Price range USD: 110.00-120.00\n"
        "Advice: This product sold 500 units last month and made $9000 in revenue. "
        "It fits the store's footwear range.\n"
        "Match: Yes — bdgastore.com"
    )
    parsed = parse_gemini_research(answer, _product())
    lowered = parsed["ai_advice"].lower()
    assert "sold" not in lowered
    assert "revenue" not in lowered
    assert "500 units" not in lowered
    assert "fits the store" in parsed["ai_advice"]


def test_prompt_is_grounded_and_forbids_invention():
    prompt = build_research_prompt(_product(), _catalogue())
    assert "Nike Air Max 90" in prompt
    assert "110.00" in prompt  # the real competitor price is in the prompt
    assert "NEVER invent" in prompt
    assert "no similar product" not in prompt  # a match exists here

    no_match_prompt = build_research_prompt(_product(name="Wooden Bird House"), _catalogue())
    assert "No similar product was found" in no_match_prompt


# --- research run: live vs fallback ---------------------------------------
def test_research_products_live_ai_label_and_match():
    researched = research_products([_product()], _live_advisor(), _catalogue(), sleep_seconds=0)
    assert len(researched) == 1
    row = researched[0]
    assert row["ai_source"] == AI_SOURCE
    assert row["match_found"] is True
    assert row["matched_store"] == "bdgastore.com"
    assert row["suggested_price_low"] == 110.00 and row["suggested_price_high"] == 120.00
    assert row["suggested_price_usd"] == 115.00  # midpoint of the Gemini range
    assert row["quantity"] == 2
    assert row["suggested_category"] == "Footwear"


def test_rule_based_fallback_when_gemini_returns_none():
    researched = research_products([_product()], _dead_advisor(), _catalogue(), sleep_seconds=0)
    assert len(researched) == 1
    row = researched[0]
    assert row["ai_source"] == FALLBACK_SOURCE
    assert row["match_found"] is True
    assert "bdgastore.com" in row["ai_advice"]
    assert row["suggested_price_usd"] == 110.00  # the real competitor price


def test_rule_based_research_no_match_means_no_price():
    row = rule_based_research(_product(name="Wooden Bird House"), _catalogue())
    assert row["match_found"] is False
    assert row["suggested_price_usd"] is None
    assert row["ai_source"] == RULE_SOURCE
    assert "No similar product" in row["ai_advice"]
    assert row["suggested_category"] != ""


def test_research_products_without_advisor_is_rule_based():
    researched = research_products([_product()], None, _catalogue(), sleep_seconds=0)
    assert researched[0]["ai_source"] == FALLBACK_SOURCE


# --- instant push: Shopify rows -------------------------------------------
def test_researched_to_shopify_rows_quantity_mapping_and_columns():
    researched = research_products(
        [_product(quantity=5), _product(name="Blue Hoodie", description="Warm hoodie", quantity=3)],
        _dead_advisor(), _catalogue(), sleep_seconds=0,
    )
    rows = researched_to_shopify_rows(researched)
    assert len(rows) == 2  # one row per product (no variants in the source)
    assert list(rows[0].keys()) == SHOPIFY_IMPORT_COLUMNS
    assert rows[0]["Variant Inventory Qty"] == "5"
    assert rows[1]["Variant Inventory Qty"] == "3"
    assert rows[0]["Variant Inventory Tracker"] == "shopify"
    assert rows[0]["Title"] == "Nike Air Max 90"
    assert rows[0]["Body (HTML)"] == "Running shoes"
    assert rows[1]["Title"] == "Blue Hoodie"
    assert rows[0]["Variant Price"] == "110.00"  # Gemini fallback price (competitor)
    assert rows[0]["Status"] == "active"


def test_write_researched_csv_and_text_roundtrip(tmp_path):
    researched = research_products([_product(quantity=4)], _dead_advisor(), _catalogue(), sleep_seconds=0)
    path = write_researched_csv(researched, tmp_path / "Client_Researched_Products.csv")
    assert Path(path).exists()
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1 and rows[0]["Variant Inventory Qty"] == "4"
    text = researched_to_csv_text(researched)
    assert "Client_Researched_Products" not in text  # filename is not inside the CSV
    assert "Nike Air Max 90" in text and "Variant Inventory Qty" in text


def test_instant_push_list_accumulates_across_batches():
    batch1 = research_products([_product()], _dead_advisor(), _catalogue(), sleep_seconds=0)
    batch2 = research_products(
        [_product(name="Blue Hoodie", quantity=3)], _dead_advisor(), _catalogue(), sleep_seconds=0)
    pushed = accumulate_pushed([], batch1)
    pushed = accumulate_pushed(pushed, batch2)
    assert len(pushed) == 2
    assert [p["product_name"] for p in pushed] == ["Nike Air Max 90", "Blue Hoodie"]
    rows = researched_to_shopify_rows(pushed)
    assert len(rows) == 2
    assert rows[0]["Variant Inventory Qty"] == "2"
    assert rows[1]["Variant Inventory Qty"] == "3"
