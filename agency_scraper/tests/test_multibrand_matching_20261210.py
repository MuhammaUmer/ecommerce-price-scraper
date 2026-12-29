from intelligence.multibrand_matching import (
    normalize_brand, normalize_title, extract_style_codes, extract_size,
    extract_type, match_products)

def P(title, vendor, price, sku="", ptype="", tags=""):
    return {"title": title, "vendor": vendor, "product_type": ptype, "tags": tags,
            "variants": [{"price": str(price), "sku": sku, "available": True}]}

def test_brand_aliases():
    assert normalize_brand("Jordan Brand") == "jordan"
    assert normalize_brand("AIR JORDAN") == "jordan"
    assert normalize_brand("Nike Sportswear") == "nike"
    assert normalize_brand("Stüssy") == "stussy"

def test_style_code_extraction():
    assert "DD1391-100" in extract_style_codes("Dunk Low DD1391-100", "")
    assert extract_style_codes("Plain Hoodie", "") == []

def test_title_normalization_strips_brand_size():
    assert normalize_title("Nike Dunk Low Mens White", "Nike") == "dunk low white"

def test_size_extraction():
    assert extract_size("Serum 30ml") == (30.0, "ml")
    assert extract_size("Protein 5 lb") == (5.0, "lb")

def test_type_extraction():
    assert extract_type("Air Force 1 Sneaker") == "sneaker"
    assert extract_type("Vitamin C Serum") == "serum"

def test_exact_by_style_code():
    a = [P("Nike Dunk Low Retro White Black DD1391-100", "Nike", 115)]
    b = [P("Dunk Low Retro 'Panda'", "NIKE", 120, sku="DD1391-100")]
    r = match_products(a, b)
    assert len(r) == 1 and r[0]["tier"] == "Exact" and r[0]["price_diff"] == -5.0

def test_exact_by_brand_title():
    a = [P("Stussy Basic Hoodie Black", "Stussy", 110)]
    b = [P("Basic Hoodie Black", "STÜSSY", 105)]
    r = match_products(a, b)
    assert len(r) == 1 and r[0]["tier"] == "Exact"

def test_similar_different_name_with_basis():
    a = [P("Hydrocolloid Acne Patch 36ct", "Hero", 12.99, ptype="patch")]
    b = [P("Pimple Patch Hydrocolloid 36 count", "OtherBrand", 9.99, ptype="patch")]
    r = match_products(a, b)
    assert len(r) == 1 and r[0]["tier"] == "Similar"
    assert "shared attributes" in r[0]["basis"]

def test_no_fake_pair_unrelated():
    a = [P("Leather Wallet Brown", "BrandA", 50)]
    b = [P("Vitamin D3 5000 IU Softgels", "BrandB", 20)]
    assert match_products(a, b) == []

def test_competitor_not_reused():
    a = [P("Nike Dunk Low DD1391-100", "Nike", 115),
         P("Dunk Low Panda DD1391-100", "Nike", 118)]
    b = [P("Dunk Low", "Nike", 120, sku="DD1391-100")]
    assert len(match_products(a, b)) == 1
