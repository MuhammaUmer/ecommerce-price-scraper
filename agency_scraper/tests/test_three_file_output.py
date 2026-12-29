"""Tests for the PriceEye three-file output (2026-11-26).

No live Gemini calls in pytest: the advisor is tested with a mocked
generate function, or with advisor=None (rule-based report).
"""
import csv
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from intelligence.ai_advisor import AI_SOURCE, FALLBACK_SOURCE, GeminiAdvisor
from intelligence.three_file_output import (
    ALL_PRODUCTS_COLUMNS,
    BANNED_PHRASES,
    MATCHING_COLUMNS,
    REPORT_CSV_COLUMNS,
    REPORT_SECTIONS,
    build_intelligence_report,
    build_report_data,
    build_three_file_output,
    matching_rows,
)


def _prod(title, vendor, ptype, price, domain, pid, role="client"):
    return {
        "product_id": pid,
        "title": title,
        "vendor": vendor,
        "product_type": ptype,
        "price": price,
        "compare_at_price": None,
        "currency": "USD",
        "availability": "in_stock",
        "sku": f"SKU-{pid}",
        "product_url": f"https://{domain}/products/{pid}",
        "handle": pid,
        "store_domain": domain,
        "store_name": domain,
        "store_id": domain,
        "store_role": role,
    }


CLIENT = [
    _prod("Nike Air Max 90", "Nike", "Footwear", 120.00, "packershoes.com", "c1"),
    _prod("Adidas Ultraboost Tee", "Adidas", "T-Shirts", 45.00, "packershoes.com", "c2"),
]
COMPETITOR = [
    _prod("Nike Air Max 90", "Nike", "Footwear", 110.00, "bdgastore.com", "m1", role="competitor"),
    _prod("Nike Air Max 90 White", "Nike", "Footwear", 115.00, "bdgastore.com", "m2", role="competitor"),
    _prod("Puma Running Shoes", "Puma", "Footwear", 90.00, "bdgastore.com", "m3", role="competitor"),
]


def _match(client, comp, classification, confidence):
    return {
        "client_title": client["title"],
        "competitor_title": comp["title"],
        "client_vendor": client["vendor"],
        "competitor_vendor": comp["vendor"],
        "client_price": client["price"],
        "competitor_price": comp["price"],
        "client_currency": "USD",
        "competitor_currency": "USD",
        "client_url": client["product_url"],
        "competitor_url": comp["product_url"],
        "client_store_domain": "packershoes.com",
        "competitor_store_domain": "bdgastore.com",
        "classification": classification,
        "confidence": confidence,
        "needs_human_review": classification != "Exact Match",
        "client_product": client,
        "competitor_product": comp,
    }


MATCHES = [
    _match(CLIENT[0], COMPETITOR[0], "Exact Match", 0.96),
    _match(CLIENT[1], COMPETITOR[1], "Probable Match", 0.84),
]

ADVICE = [
    {
        "product_title": "Puma Running Shoes",
        "brand": "Puma",
        "canonical_category": "Footwear",
        "price_usd": 90.00,
        "tier_label": "Tier 2 — One competitor, shared category",
        "recommendation_tier": 2,
        "why_recommended": "Sold by bdgastore.com in 'Footwear', a category the client already sells.",
        "competitor_stores": "bdgastore.com",
    },
]


def _read(path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


# --- File 1 ---------------------------------------------------------------
def test_file1_row_count_and_store_types(tmp_path):
    out = build_three_file_output(
        CLIENT, COMPETITOR, MATCHES, client_name="Packer Shoes",
        competitor_names=["Bodega"], output_dir=tmp_path,
        products_to_add=ADVICE, unmatched_competitor=[COMPETITOR[2]],
        sleep_seconds=0,
    )
    rows = _read(out["all_products"])
    assert len(rows) == 5  # 2 client + 3 competitor
    assert {r["store_type"] for r in rows} == {"client", "competitor"}
    assert sum(1 for r in rows if r["store_type"] == "client") == 2
    assert sum(1 for r in rows if r["store_type"] == "competitor") == 3
    assert list(rows[0].keys()) == ALL_PRODUCTS_COLUMNS


def test_file1_usd_only_and_no_blob_columns(tmp_path):
    out = build_three_file_output(
        CLIENT, COMPETITOR, MATCHES, client_name="Packer Shoes",
        competitor_names=["Bodega"], output_dir=tmp_path, sleep_seconds=0,
    )
    rows = _read(out["all_products"])
    assert {r["currency"] for r in rows} == {"USD"}
    assert "variants" not in rows[0] and "images" not in rows[0]
    assert all(r["product_title"] for r in rows)


# --- File 2 ---------------------------------------------------------------
def test_file2_only_matched_rows_and_price_difference_math(tmp_path):
    rows = matching_rows(MATCHES)
    assert len(rows) == 2  # only the matched pairs, no unmatched products
    assert {r["match_type"] for r in rows} == {"Exact", "Probable"}
    # Exact pair: client 120.00 vs competitor 110.00 -> diff -10.00, competitor cheaper
    assert rows[0]["price_difference_usd"] == "-10.00"
    assert rows[0]["cheaper_store"] == "bdgastore.com"
    assert rows[0]["similarity"] == 0.96
    # Probable pair: client 45.00 vs competitor 115.00 -> diff +70.00, client cheaper
    assert rows[1]["price_difference_usd"] == "70.00"
    assert rows[1]["cheaper_store"] == "packershoes.com"
    out = build_three_file_output(
        CLIENT, COMPETITOR, MATCHES, client_name="Packer Shoes",
        competitor_names=["Bodega"], output_dir=tmp_path, sleep_seconds=0,
    )
    file_rows = _read(out["matching_products"])
    assert len(file_rows) == 2
    assert list(file_rows[0].keys()) == MATCHING_COLUMNS
    assert all(r["client_url"] and r["competitor_url"] for r in file_rows)


def test_file2_uncomparable_price_leaves_difference_blank():
    no_price = _match(CLIENT[0], COMPETITOR[0], "Exact Match", 0.96)
    no_price["competitor_price"] = None
    rows = matching_rows([no_price])
    assert rows[0]["price_difference_usd"] == ""
    assert rows[0]["cheaper_store"] == ""


# --- File 3 ---------------------------------------------------------------
def test_file3_sections_present_and_sources_labelled(tmp_path):
    out = build_three_file_output(
        CLIENT, COMPETITOR, MATCHES, client_name="Packer Shoes",
        competitor_names=["Bodega"], output_dir=tmp_path,
        products_to_add=ADVICE, unmatched_competitor=[COMPETITOR[2]],
        sleep_seconds=0,
    )
    rows = _read(out["intelligence_report_csv"])
    assert list(rows[0].keys()) == REPORT_CSV_COLUMNS
    assert set(REPORT_SECTIONS) <= {r["section"] for r in rows}
    assert all(r["source"] for r in rows)  # every row has a source label
    assert all(r["source"].startswith(("rule-based", "AI (Gemini")) for r in rows)
    md = Path(out["intelligence_report_md"]).read_text(encoding="utf-8")
    for heading in ("Executive summary", "Top 5 products to add",
                    "Top 5 price gaps", "Top 5 missing from client",
                    "What NOT to add", "Next steps"):
        assert heading in md


def test_file3_no_invented_sales_numbers(tmp_path):
    out = build_three_file_output(
        CLIENT, COMPETITOR, MATCHES, client_name="Packer Shoes",
        competitor_names=["Bodega"], output_dir=tmp_path,
        products_to_add=ADVICE, unmatched_competitor=[COMPETITOR[2]],
        sleep_seconds=0,
    )
    for path in (out["all_products"], out["matching_products"],
                 out["intelligence_report_csv"], out["intelligence_report_md"]):
        text = Path(path).read_text(encoding="utf-8").lower()
        for phrase in BANNED_PHRASES:
            assert phrase.lower() not in text, f"{path} contains {phrase!r}"
        assert not re.search(r"sold \d+ units", text)
        assert not re.search(r"\$\s?[\d,]+ in sales", text)


def test_report_data_counts_are_from_real_inputs():
    data = build_report_data(
        CLIENT, COMPETITOR, MATCHES, products_to_add=ADVICE,
        unmatched_competitor=[COMPETITOR[2]],
        client_name="Packer Shoes", competitor_names=["Bodega"],
    )
    assert data["client_count"] == 2
    assert data["competitor_count"] == 3
    assert data["matched_count"] == 2
    assert data["exact_count"] == 1 and data["probable_count"] == 1
    assert data["comparable_count"] == 2
    assert data["competitor_cheaper_count"] == 1
    assert data["client_cheaper_count"] == 1
    assert data["top_price_gaps"][0]["price_difference_usd"] == 70.00
    assert data["missing_count"] == 1


# --- Gemini labelling -------------------------------------------------------
def test_mock_gemini_summary_is_labelled_ai_and_fallback_is_labelled(tmp_path):
    data = build_report_data(
        CLIENT, COMPETITOR, MATCHES, products_to_add=ADVICE,
        unmatched_competitor=[COMPETITOR[2]],
        client_name="Packer Shoes", competitor_names=["Bodega"],
    )
    live = GeminiAdvisor(cache_path=None, retry_delays=(0, 0),
                          generate_fn=lambda prompt: "Mock summary sentence one. Mock summary sentence two.")
    report = build_intelligence_report(data, advisor=live, products_to_add=ADVICE,
                                       output_dir=tmp_path, sleep_seconds=0)
    rows = _read(report["csv_path"])
    summary_rows = [r for r in rows if r["section"] == "executive_summary"]
    assert summary_rows
    assert all(r["source"] == AI_SOURCE for r in summary_rows)
    assert "Mock summary sentence one." in summary_rows[0]["detail"]

    dead = GeminiAdvisor(cache_path=None, retry_delays=(0, 0),
                         generate_fn=lambda prompt: None)
    report2 = build_intelligence_report(data, advisor=dead, products_to_add=ADVICE,
                                        output_dir=tmp_path, sleep_seconds=0)
    rows2 = _read(report2["csv_path"])
    assert all("rule-based" in r["source"] for r in rows2)
    assert report2["gemini_calls"]["live_calls"] == 0
    assert report2["gemini_calls"]["fallback_calls"] >= 1
