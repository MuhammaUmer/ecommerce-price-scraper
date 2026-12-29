import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from intelligence.multibrand_matching import normalize_title
from intelligence.standard_pipeline import match_standard

def test_store_code_and_size_stripped():
    a = normalize_title("Santa Maria Novella Quercia Eau de Parfum (100 ml) #10090704", "Santa Maria Novella")
    b = normalize_title("Quercia Eau de Parfum", "Santa Maria Novella")
    assert a == b == "quercia eau de parfum"

def test_brand_title_probable_after_fix():
    prospect = [{"title": "R+Co BLEU Essential Shampoo (8.5 oz) #10090051", "vendor": "R+Co",
                 "variants": [{"price": "48", "sku": "X1"}]}]
    competitor = [{"title": "Bleu Essential Shampoo", "vendor": "R+Co",
                   "variants": [{"price": "48", "sku": "Y9"}]}]
    out = match_standard(prospect, competitor)
    assert out and out[0]["tier"] == "Probable"
