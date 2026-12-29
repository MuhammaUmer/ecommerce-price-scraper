"""Tests for the PriceEye cluster scan + AI advisor (2026-11-26).

No live Gemini calls in pytest: the advisor is tested with a mocked
generate function. Cluster matching uses small synthetic catalogues.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from intelligence.ai_advisor import FALLBACK_SOURCE, GeminiAdvisor
from intelligence.cluster_scan import (
    build_cluster_scan,
    display_cluster,
    filter_products_by_clusters,
    find_near_matches,
    list_available_clusters,
    normalize_cluster_name,
    search_specialised,
)


def _prod(title, vendor, ptype, price, domain, pid):
    return {
        "product_id": pid,
        "title": title,
        "vendor": vendor,
        "product_type": ptype,
        "price": price,
        "currency": "USD",
        "store_domain": domain,
        "store_id": domain,
        "product_url": f"https://{domain}/products/{pid}",
        "variants": [{"title": "Default Title", "sku": f"SKU-{pid}", "price": price, "currency": "USD"}],
    }


CLIENT = [
    _prod("Nike Air Max 90", "Nike", "Footwear", 120.00, "packershoes.com", "c1"),
    _prod("Adidas Ultraboost Tee", "Adidas", "T-Shirts", 45.00, "packershoes.com", "c2"),
    _prod("Leather Wallet Brown", "Fossil", "Accessories", 60.00, "packershoes.com", "c3"),
]

COMPETITOR = [
    _prod("Nike Air Max 90", "Nike", "Footwear", 110.00, "bdgastore.com", "m1"),
    _prod("Nike Air Max 90 White", "Nike", "Footwear", 115.00, "bdgastore.com", "m2"),
    _prod("Adidas Ultraboost Tee Black", "Adidas", "T-Shirts", 40.00, "bdgastore.com", "m3"),
    _prod("Puma Running Shoes", "Puma", "Footwear", 90.00, "bdgastore.com", "m4"),
    _prod("Canvas Tote Bag", "Herschel", "Bags", 55.00, "bdgastore.com", "m5"),
]


# --- cluster name normalisation -------------------------------------------
def test_normalize_cluster_name_accepts_display_raw_and_keyword():
    assert normalize_cluster_name("Footwear") == "footwear"
    assert normalize_cluster_name("FOOTWEAR") == "footwear"
    assert normalize_cluster_name("Low Top Sneakers") == "footwear"
    assert normalize_cluster_name("T-Shirts") == "apparel"
    assert normalize_cluster_name("shoes") == "footwear"
    assert normalize_cluster_name("Accessories & Bags") == "accessories_bags"
    assert display_cluster("footwear") == "Footwear"


def test_list_available_clusters_counts():
    clusters = list_available_clusters(CLIENT, COMPETITOR)
    by_key = {c["cluster"]: c for c in clusters}
    assert by_key["footwear"]["client_count"] == 1
    assert by_key["footwear"]["competitor_count"] == 3
    assert by_key["apparel"]["client_count"] == 1


# --- selective filtering ----------------------------------------------------
def test_filter_only_selected_clusters_and_limit():
    kept = filter_products_by_clusters(COMPETITOR, ["Footwear"], per_cluster_limit=2)
    assert len(kept) == 2
    assert all("Footwear" in (p["product_type"] or "") for p in kept)
    kept_all = filter_products_by_clusters(COMPETITOR, ["Footwear", "Apparel"], per_cluster_limit=50)
    assert len(kept_all) == 4  # 3 footwear + 1 apparel, no bags


def test_filter_keyword():
    kept = filter_products_by_clusters(COMPETITOR, ["Footwear"], keyword="nike", per_cluster_limit=50)
    assert len(kept) == 2
    assert all("Nike" in p["title"] for p in kept)


# --- near matches -----------------------------------------------------------
def test_find_near_matches_same_brand_same_category():
    near = find_near_matches(COMPETITOR[1:2], CLIENT)
    assert len(near) == 1
    assert near[0]["similarity"] >= 0.70
    assert "Nike Air Max 90" in near[0]["similarity_reason"]


def test_find_near_matches_unrelated_product_excluded():
    near = find_near_matches(COMPETITOR[4:5], CLIENT)
    assert near == []


# --- full cluster scan ------------------------------------------------------
def test_build_cluster_scan_only_matching_and_near():
    scan = build_cluster_scan(CLIENT, COMPETITOR, ["Footwear", "Apparel"], per_cluster_limit=50)
    s = scan["summary"]
    assert s["client_products_scanned"] == 2
    assert s["competitor_products_scanned"] == 4
    assert s["matched_rows"] >= 1
    assert s["near_match_rows"] >= 1
    # No full catalogue dump: every row is matched or near-match, and no
    # unrelated competitor product (tote bag / wallet) appears.
    titles = [r["competitor_title"] for r in scan["rows"]]
    assert "Canvas Tote Bag" not in titles
    assert all(r["row_type"] in ("Matched", "Near-match") for r in scan["rows"])
    assert all(r["currency"] == "USD" for r in scan["rows"])
    # Recommendation present with a reason on every row.
    assert all(r["recommendation"] in ("Add", "Watch", "Keep", "Skip") for r in scan["rows"])
    assert all(r["recommendation_reason"] for r in scan["rows"])


def test_build_cluster_scan_keyword_narrows_to_nike():
    scan = build_cluster_scan(CLIENT, COMPETITOR, ["Footwear"], keyword="nike", per_cluster_limit=50)
    titles = [r["competitor_title"] for r in scan["rows"]]
    assert titles and all("Nike" in t for t in titles)


# --- specialised search -----------------------------------------------------
def test_search_specialised_ranks_nearest_first():
    results = search_specialised("nike air max", COMPETITOR, limit=3)
    assert results
    assert results[0]["product_title"] == "Nike Air Max 90"
    assert all("similarity_note" in r for r in results)
    assert all(r["currency"] == "USD" for r in results)


def test_search_specialised_empty_keyword():
    assert search_specialised("", COMPETITOR) == []


# --- AI advisor (mocked) ----------------------------------------------------
def _mock_generate_factory(calls):
    def generate(prompt):
        calls.append(prompt)
        return "This is a smart add because the same brand and category match, at a competitive price."
    return generate


def test_ai_advisor_uses_mock_and_caches(tmp_path):
    calls = []
    advisor = GeminiAdvisor(
        cache_path=tmp_path / "cache.json",
        generate_fn=_mock_generate_factory(calls),
    )
    row = {
        "row_type": "Near-match", "classification": "Near-match (not a confirmed match)",
        "client_title": "Nike Air Max 90", "competitor_title": "Nike Air Max 90 White",
        "brand": "Nike", "canonical_category": "Footwear", "client_price": 120.0,
        "competitor_price": 115.0, "competitor_store": "bdgastore.com",
        "similarity": 0.9, "recommendation": "Add",
        "recommendation_reason": "Same brand and category, similarity 0.90.",
    }
    advice, source = advisor.advise_row(row)
    assert "smart add" in advice
    assert "Gemini" in source
    # Second call for the same row hits the cache — no second Gemini call.
    advice2, _ = advisor.advise_row(row)
    assert advice2 == advice
    assert len(calls) == 1
    # Prompt must forbid inventing sales numbers.
    assert "NEVER invent sales" in calls[0]


def test_ai_advisor_falls_back_when_gemini_fails(tmp_path):
    def failing(prompt):
        raise RuntimeError("quota exceeded")

    advisor = GeminiAdvisor(cache_path=tmp_path / "cache.json", generate_fn=failing)
    row = {
        "row_type": "Near-match", "classification": "Near-match (not a confirmed match)",
        "client_title": "A", "competitor_title": "B", "brand": "Nike",
        "canonical_category": "Footwear", "client_price": 10.0, "competitor_price": 9.0,
        "similarity": 0.8, "recommendation": "Add",
        "recommendation_reason": "Rule reason here.",
    }
    advice, source = advisor.advise_row(row)
    assert advice == "Rule reason here."
    assert source == FALLBACK_SOURCE


def test_ai_advisor_retries_after_rate_limit_then_succeeds(tmp_path):
    """A 429-style failure (generate returns None) is retried, not given up on."""
    attempts = {"n": 0}

    def flaky(prompt):
        attempts["n"] += 1
        if attempts["n"] < 2:
            return None
        return "Smart add — same brand and category at a fair price."

    advisor = GeminiAdvisor(
        cache_path=tmp_path / "cache.json",
        generate_fn=flaky,
        retry_delays=(0, 0),
    )
    row = {
        "row_type": "Near-match", "classification": "Near-match (not a confirmed match)",
        "client_title": "A", "competitor_title": "B", "brand": "Nike",
        "canonical_category": "Footwear", "client_price": 10.0, "competitor_price": 9.0,
        "similarity": 0.8, "recommendation": "Add",
        "recommendation_reason": "Rule reason here.",
    }
    advice, source = advisor.advise_row(row)
    assert "Smart add" in advice
    assert "Gemini" in source
    assert attempts["n"] == 2


def test_predict_smart_products_mocked_and_fallback(tmp_path):
    advice_rows = [
        {"product_title": "Alpha Tee", "brand": "Nike", "price_usd": 50.0,
         "canonical_category": "Apparel", "tier_label": "Tier 1", "competitor_stores": "A, B",
         "why_recommended": "Sold by 2 competitors."},
        {"product_title": "Beta Hoodie", "brand": "Adidas", "price_usd": 80.0,
         "canonical_category": "Apparel", "tier_label": "Tier 2", "competitor_stores": "A",
         "why_recommended": "Shared category."},
    ]

    def mock_pick(prompt):
        return "1. Beta Hoodie — Fits the client's apparel range at a strong price.\n2. Alpha Tee — Sold by two competitors."

    advisor = GeminiAdvisor(cache_path=tmp_path / "c1.json", generate_fn=mock_pick)
    picks = advisor.predict_smart_products(advice_rows, top_n=2)
    assert [p["product_title"] for p in picks] == ["Beta Hoodie", "Alpha Tee"]
    assert all("Gemini" in p["source"] for p in picks)

    def failing(prompt):
        return None

    advisor2 = GeminiAdvisor(cache_path=tmp_path / "c2.json", generate_fn=failing)
    picks2 = advisor2.predict_smart_products(advice_rows, top_n=1)
    assert picks2[0]["product_title"] == "Alpha Tee"
    assert picks2[0]["source"] == FALLBACK_SOURCE
