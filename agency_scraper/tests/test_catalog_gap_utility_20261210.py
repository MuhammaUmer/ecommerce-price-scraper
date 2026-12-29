from intelligence.catalog_gap import CatalogGapAnalyzer

def _prod(title, cat="", vendor="Hero Cosmetics"):
    return {"title": title, "product_type": cat, "vendor": vendor,
            "price": 9.99, "validation_status": "Validated",
            "store_domain": "x.com", "store_name": "X", "product_url": "https://x.com/products/a"}

def test_gwp_sample_merch_excluded_from_opportunities():
    junk = [_prod("Candy Hair Clips", "GWP"), _prod("Faded Serum Deluxe Sample", "Free Sample"),
            _prod("Soft Headband"), _prod("Hero Cosmetic Travel Bag"),
            _prod("Gift Note", "", "Giftnote"), _prod("Shipping Protection", "", "Corso")]
    gaps = CatalogGapAnalyzer.build_potential_gaps(junk, client_products=[_prod("Serum", "skincare", "cocokind")])
    assert all(g["opportunity_classification"] != CatalogGapAnalyzer.OPPORTUNITY_REVIEW for g in gaps)

def test_real_skincare_still_opportunity():
    gaps = CatalogGapAnalyzer.build_potential_gaps(
        [_prod("Mighty Patch Original", "Hydrocolloid Patch")],
        client_products=[_prod("Serum", "skincare", "cocokind")])
    assert gaps[0]["opportunity_classification"] == CatalogGapAnalyzer.OPPORTUNITY_REVIEW
