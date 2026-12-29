from intelligence.standard_pipeline import (
    diff_snapshots, gtin_checksum_valid, match_standard, normalized_size,
    parse_structured_data, price_intelligence, snapshot, unit_price)

def prod(title, vendor="", price=10.0, sku=None, barcode=None, available=True, images=None):
    return {"title": title, "vendor": vendor, "product_type": "",
            "variants": [{"price": price, "sku": sku, "barcode": barcode, "available": available}],
            "images": images or []}

def test_gtin_checksum():
    assert gtin_checksum_valid("4006381333931")  # valid EAN-13 example
    assert not gtin_checksum_valid("4006381333932")
    assert not gtin_checksum_valid("12345")

def test_gtin_exact_beats_title():
    p = [prod("Totally Different Name", "BrandA", 20, barcode="4006381333931")]
    c = [prod("Other Listing Title", "BrandB", 18, barcode="4006381333931")]
    m = match_standard(p, c)
    assert len(m) == 1 and m[0]["tier"] == "Exact" and m[0]["method"] == "gtin"
    assert m[0]["price_diff"] == 2.0 and not m[0]["needs_human_review"]

def test_invalid_gtin_not_matched():
    p = [prod("Alpha Serum 30ml", "BrandA", 20, barcode="4006381333932")]
    c = [prod("Beta Cream 50ml", "BrandB", 18, barcode="4006381333932")]
    assert all(x["method"] != "gtin" for x in match_standard(p, c))

def test_sku_exact():
    p = [prod("Nike Dunk Low Retro White Black", "Nike", 110, sku="DD1391-100")]
    c = [prod("Dunk Low Panda", "Nike", 120, sku="DD1391100")]
    m = match_standard(p, c)
    assert m and m[0]["tier"] == "Exact"

def test_brand_title_probable():
    p = [prod("Air Zoom Pegasus 41 Mens Running Shoes", "Nike", 130)]
    c = [prod("Nike Air Zoom Pegasus 41 Running Shoes", "Nike", 125)]
    m = match_standard(p, c)
    assert m and m[0]["tier"] in ("Probable", "Exact", "Similar")

def test_similar_different_name_with_basis():
    p = [prod("Vitamin C Brightening Serum 30ml", "Cocokind", 20)]
    c = [prod("Vitamin C Glow Serum 30ml", "Hero", 17)]
    m = match_standard(p, c)
    assert m and m[0]["tier"] == "Similar" and "shared attributes" in m[0]["basis"]
    assert m[0]["needs_human_review"]

def test_no_fake_match_unrelated():
    p = [prod("Leather Wallet Brown", "BrandA", 40)]
    c = [prod("Ceramic Vase White", "BrandB", 25)]
    assert match_standard(p, c) == []

def test_unit_normalization():
    assert normalized_size({"title": "Serum 1 oz"})[1] == "ml"
    assert abs(normalized_size({"title": "Serum 1 oz"})[0] - 29.57) < 0.1
    up = unit_price(20.0, {"title": "Serum 50ml"})
    assert up == (40.0, "per 100ml")

def test_price_intelligence():
    matches = [
        {"prospect_price": 110, "competitor_price": 100, "price_diff": 10,
         "price_diff_pct": 10.0, "prospect_available": True, "competitor_available": False},
        {"prospect_price": 90, "competitor_price": 100, "price_diff": -10,
         "price_diff_pct": -10.0, "prospect_available": True, "competitor_available": True},
    ]
    pi = price_intelligence(matches)
    assert pi["price_position_index"] == 100.0
    assert pi["undercut_by_5pct_plus"] == 1
    assert pi["competitor_oos_opportunities"] == 1

def test_change_detection():
    old = snapshot([{"handle": "a", "title": "A", "variants": [{"price": 10, "available": True}]},
                    {"handle": "b", "title": "B", "variants": [{"price": 5, "available": True}]}])
    new = snapshot([{"handle": "a", "title": "A", "variants": [{"price": 12, "available": False}]},
                    {"handle": "c", "title": "C", "variants": [{"price": 7, "available": True}]}])
    types = {a["type"] for a in diff_snapshots(old, new)}
    assert types == {"price_change", "availability_change", "new_product", "removed_product"}

def test_json_ld_extraction():
    html = '''<script type="application/ld+json">{"@type":"Product","name":"Serum X",
    "brand":{"name":"BrandA"},"gtin13":"4006381333931","mpn":"MPN1","sku":"SKU1",
    "offers":{"price":"19.99","priceCurrency":"USD","availability":"https://schema.org/InStock"}}
    </script>'''
    out = parse_structured_data(html)
    assert out[0]["gtin"] == "4006381333931" and out[0]["vendor"] == "BrandA"
    assert out[0]["available"] is True

def test_opengraph_fallback():
    html = '<meta property="og:title" content="Vase"><meta property="og:image" content="http://x/v.jpg">'
    out = parse_structured_data(html)
    assert out[0]["source"] == "opengraph" and out[0]["title"] == "Vase"
