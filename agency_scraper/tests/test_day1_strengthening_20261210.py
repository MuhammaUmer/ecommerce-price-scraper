"""Day-1 strengthening regressions (2026-12-10): canonical category
mapping, duplicate-title dedup, completion wording."""
from intelligence.category_mapping import canonical_category
from intelligence.catalog_gap import CatalogGapAnalyzer
from intelligence.intelligence_engine import coverage_phrase
from intelligence.models import DataQualityReport, StoreJobResult
from intelligence.standardizer import DataStandardizer


def test_marketing_phrase_categories_map_to_formats():
    assert canonical_category("Faded Serum", "For Dark Spots + Discoloration") == "Serum / Treatment"
    assert canonical_category("Tinted Balm", "Ft. New Pomegranate Shade") == "Lip Care"
    assert canonical_category("Mighty Patch", "Hydrocolloid Patch") == "Patch"
    assert canonical_category("Brightening Bundle", "Bundle") == "Bundle / Kit"
    assert canonical_category("Daily Cleanser", "For Dry Skin") == "Cleanser"
    assert canonical_category("Mystery Cream", "For Even Skin Texture") == "Moisturizer / Cream"


def test_summarize_categories_collapses_raw_labels():
    client = [{"title": "A Serum", "product_type": "For Dark Spots", "store_domain": "c.com"},
              {"title": "B Serum", "product_type": "skincare", "store_domain": "c.com"}]
    comp = [{"title": "C Patch", "product_type": "brightening patches", "store_domain": "x.com"}]
    rows, summary = CatalogGapAnalyzer.summarize_categories(client, comp)
    assert summary["total_named_categories"] == 2
    assert summary["competitor_only_categories"] == ["Patch"]


def _store(records):
    return StoreJobResult(store_id="s1", store_url="https://x.com", store_domain="x.com",
                          store_name="X", store_role="competitor", requested_limit=500,
                          extracted_count=len(records), status="completed", records=records)


def _rec(title, handle, price, sku):
    return {"product_id": handle, "product_name": title,
            "product_url": f"https://x.com/products/{handle}", "handle": handle,
            "vendor": "Topicals", "price": price, "currency": "USD", "sku": sku,
            "availability": "in_stock", "variants": [{"variant_id": sku, "price": price}],
            "images": ["https://x.com/i.jpg"]}


def test_duplicate_title_same_price_collapsed_diff_price_kept():
    records = [
        _rec("Faded Under Eye Masks", "masks-a", 22.0, "FE-1"),
        _rec("Faded Under Eye Masks", "masks-b", 22.0, "FE-2"),
        _rec("Slather Body Serum", "slather-1", 14.0, "SL-1"),
        _rec("Slather Body Serum", "slather", 30.0, "SL-2"),
    ]
    unique, dupes = DataStandardizer.standardize_store_products(_store(records))
    assert len(unique) == 3
    assert any(d.get("reason") == "duplicate_title_same_price_vendor" for d in dupes)


def test_coverage_wording_full_catalogue_below_cap():
    store = _store([])
    store.status = "partial"
    store.stats = {"failed": 0, "skipped": 79}
    qr = DataQualityReport(store_id="s1", store_domain="x.com", store_name="X",
                           store_role="client", requested_limit=500, products_extracted=84,
                           missing_requested_records=416, extraction_completion_pct=16.8)
    phrase = coverage_phrase(store, qr)
    assert "full discovered catalogue" in phrase and "16.8" not in phrase
