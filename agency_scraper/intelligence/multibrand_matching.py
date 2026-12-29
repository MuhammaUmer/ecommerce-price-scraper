"""Multi-brand + semantic-similarity matching (2026-12-10 CEO pivot).

Tiers, honestly labelled:
- Exact: same third-party product — shared style code / SKU core, or same
  normalized brand + normalized title.
- Similar: very similar product, different name/brand — same product type,
  shared key attributes (ingredients/materials/model tokens), compatible
  size/quantity. Every Similar pair carries its similarity basis.

No pair is emitted without justification attributes.
"""
import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

BRAND_ALIASES = {
    "jordan brand": "jordan", "air jordan": "jordan", "jordan": "jordan",
    "nike sportswear": "nike", "nike sb": "nike", "nikeskims": "nike",
    "fear of god essentials": "fear of god essentials",
    "fear of god": "fear of god essentials",
    "stussy": "stussy", "stüssy": "stussy",
    "adidas originals": "adidas", "asics": "asics",
    "the north face": "the north face", "tnf": "the north face",
    "malin+goetz": "malin goetz", "malin + goetz": "malin goetz",
}

SIZE_COLOR_WORDS = {
    "xxs","xs","small","medium","large","xl","xxl","2xl","3xl","mens","womens",
    "men","women","unisex","kids","youth","gs","ps","td",
}
STOP = {"the","a","an","and","or","for","with","of","in","on","by","to"}

# style codes: Nike/Jordan DD1391-100, Adidas HQ1234, generic ABC1234-567
STYLE_CODE_RE = re.compile(r"\b([A-Z]{1,3}\d{3,5})[- ]?(\d{2,4})?\b")
SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(ml|oz|fl oz|g|kg|lb|lbs|mg|ct|count|pack|mm|cm|in|inch)\b", re.I)

TYPE_KEYWORDS = [
    "sneaker","shoe","hoodie","t-shirt","tee","jacket","pants","shorts","cap","hat",
    "beanie","bag","backpack","watch","sunglasses","serum","cleanser","moisturizer",
    "cream","toner","mask","shampoo","conditioner","protein","creatine","vitamin",
    "candle","vase","lamp","chair","table","toy","figure","leash","collar","food",
    "treat","litter","knife","pan","pot","mug","bottle","wallet","belt","sock",
    "sweatshirt","sweater","dress","skirt","boot","sandal","slide","runner",
    "patch","sunscreen","spf","oil","balm","scrub","exfoliator","foundation",
    "lipstick","mascara","perfume","fragrance","soap","lotion","supplement",
]


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.lower()


def normalize_brand(vendor: str) -> str:
    b = re.sub(r"[^a-z0-9+ ]", " ", _fold(vendor)).strip()
    b = re.sub(r"\s+", " ", b)
    return BRAND_ALIASES.get(b, b)


def extract_style_codes(*texts: str) -> List[str]:
    codes = []
    for t in texts:
        for m in STYLE_CODE_RE.finditer((t or "").upper()):
            code = m.group(1) + (("-" + m.group(2)) if m.group(2) else "")
            # require a digit+letter mix, reject pure years/sizes
            if any(c.isalpha() for c in m.group(1)) and len(m.group(1)) >= 4:
                codes.append(code)
    return sorted(set(codes))


def normalize_title(title: str, brand: str = "") -> str:
    t = _fold(title)
    t = re.sub(r"\([^)]*\)", " ", t)
    # Store-internal codes ("#10090704") and size tokens ("100 ml", "6.8 oz")
    # are not product identity; they dilute title similarity (2026-12-11:
    # Smallflower titles carry both, competitor titles carry neither).
    t = re.sub(r"#\s*\d+", " ", t)
    t = SIZE_RE.sub(" ", t)
    t = re.sub(r"[^a-z0-9. ]", " ", t)
    words = [w for w in t.split() if w not in STOP and w not in SIZE_COLOR_WORDS
             and not (w.isdigit() and len(w) >= 5)]
    b = normalize_brand(brand)
    if b:
        # Split on non-alphanumerics too: brand "r+co" appears in titles as
        # the two words "r co" after punctuation stripping.
        bw = set(re.split(r"[^a-z0-9]+", b)) - {""}
        words = [w for w in words if w not in bw]
    return " ".join(words).strip()


def extract_size(text: str) -> Optional[Tuple[float, str]]:
    m = SIZE_RE.search(text or "")
    if not m:
        return None
    unit = m.group(2).lower().replace("fl oz", "oz").replace("lbs", "lb").replace("count", "ct")
    return (float(m.group(1)), unit)


def extract_type(title: str, product_type: str = "") -> str:
    hay = _fold((product_type or "") + " " + (title or ""))
    for kw in TYPE_KEYWORDS:
        if re.search(r"\b" + re.escape(kw) + r"s?\b", hay):
            return kw
    return ""


def attribute_tokens(product: Dict[str, Any]) -> set:
    title = normalize_title(product.get("title", ""), product.get("vendor", ""))
    tags = product.get("tags", "")
    if isinstance(tags, list):
        tags = " ".join(tags)
    toks = set(title.split())
    toks |= {w for w in _fold(tags).split() if len(w) > 2}
    return {t for t in toks if t not in STOP and not t.isdigit()}


def _price(product: Dict[str, Any]) -> Optional[float]:
    prices = []
    for v in product.get("variants", []) or []:
        try:
            prices.append(float(v.get("price")))
        except (TypeError, ValueError):
            pass
    return min(prices) if prices else None


def _sku(product: Dict[str, Any]) -> str:
    for v in product.get("variants", []) or []:
        if v.get("sku"):
            return str(v["sku"]).strip()
    return ""


def match_products(prospect: List[Dict[str, Any]], competitor: List[Dict[str, Any]],
                   similar_threshold: float = 0.45) -> List[Dict[str, Any]]:
    """Return Exact + Similar pairs, best competitor match per prospect product."""
    comp_index = []
    for c in competitor:
        comp_index.append({
            "p": c, "brand": normalize_brand(c.get("vendor", "")),
            "title": normalize_title(c.get("title", ""), c.get("vendor", "")),
            "codes": set(extract_style_codes(c.get("title", ""), _sku(c))),
            "sku": _sku(c).upper(), "type": extract_type(c.get("title", ""), c.get("product_type", "")),
            "size": extract_size(c.get("title", "")), "tokens": attribute_tokens(c),
        })
    by_code: Dict[str, list] = {}
    by_brand_title: Dict[Tuple[str, str], list] = {}
    for ci in comp_index:
        for code in ci["codes"]:
            by_code.setdefault(code, []).append(ci)
        by_brand_title.setdefault((ci["brand"], ci["title"]), []).append(ci)

    by_token: Dict[str, list] = {}
    for ci in comp_index:
        for tok in ci["tokens"]:
            by_token.setdefault(tok, []).append(ci)

    results = []
    used_comp_ids = set()
    for p in prospect:
        brand = normalize_brand(p.get("vendor", ""))
        title = normalize_title(p.get("title", ""), p.get("vendor", ""))
        codes = set(extract_style_codes(p.get("title", ""), _sku(p)))
        best = None  # (tier_rank, score, ci, basis)
        # Exact: style code
        for code in codes:
            for ci in by_code.get(code, []):
                if id(ci["p"]) in used_comp_ids:
                    continue
                cand = (2, 1.0, ci, f"same style code {code}")
                if best is None or cand[:2] > best[:2]:
                    best = cand
        # Exact: brand + title
        if best is None and brand:
            for ci in by_brand_title.get((brand, title), []):
                if title and id(ci["p"]) not in used_comp_ids:
                    best = (2, 0.98, ci, f"same brand ({brand}) + same normalized title")
        # Similar: type + attribute overlap (+ size compatibility)
        if best is None:
            p_type = extract_type(p.get("title", ""), p.get("product_type", ""))
            p_size = extract_size(p.get("title", ""))
            p_tokens = attribute_tokens(p)
            candidates = {}
            for tok in p_tokens:
                for ci in by_token.get(tok, []):
                    candidates[id(ci["p"])] = ci
            for ci in candidates.values():
                if id(ci["p"]) in used_comp_ids:
                    continue
                if p_type and ci["type"] and p_type != ci["type"]:
                    continue
                shared = p_tokens & ci["tokens"]
                if len(shared) < 2:
                    continue
                union = p_tokens | ci["tokens"]
                jaccard = len(shared) / len(union) if union else 0
                ratio = SequenceMatcher(None, title, ci["title"]).ratio()
                score = 0.6 * jaccard + 0.4 * ratio
                basis_bits = []
                if p_type and ci["type"] == p_type:
                    basis_bits.append(f"same type: {p_type}")
                    score += 0.08
                if p_size and ci["size"] and p_size[1] == ci["size"][1]:
                    if abs(p_size[0] - ci["size"][0]) / max(p_size[0], ci["size"][0]) <= 0.25:
                        basis_bits.append(f"similar size: {p_size[0]:g}{p_size[1]} vs {ci['size'][0]:g}{ci['size'][1]}")
                        score += 0.08
                basis_bits.append("shared attributes: " + ", ".join(sorted(shared)[:6]))
                if score >= similar_threshold and (best is None or (1, score) > best[:2]):
                    best = (1, round(score, 3), ci, "; ".join(basis_bits))
        if best:
            tier_rank, score, ci, basis = best
            used_comp_ids.add(id(ci["p"]))
            pp, cp = _price(p), _price(ci["p"])
            results.append({
                "tier": "Exact" if tier_rank == 2 else "Similar",
                "score": score, "basis": basis,
                "prospect": p, "competitor": ci["p"],
                "prospect_price": pp, "competitor_price": cp,
                "price_diff": (round(pp - cp, 2) if pp is not None and cp is not None else None),
            })
    results.sort(key=lambda r: (r["tier"] != "Exact", -r["score"]))
    return results
