"""Industry-standard matching + price intelligence (2026-12-10 upgrade).

Cascade (Prisync/Price2Spy/PriceMole class):
 1 GTIN/EAN/UPC exact (checksum-validated)
 2 MPN/SKU/style-code exact
 3 Brand + normalized-title fuzzy  -> Probable
 4 Attribute similarity (type/size/ingredients) -> Similar
Image-filename token overlap is a supporting signal only, never sole basis.
Low-confidence pairs are flagged needs_human_review. No fake matches:
every pair carries method, confidence and evidence basis.
"""
import json
import re
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from .multibrand_matching import (attribute_tokens, extract_size, extract_style_codes,
                                  extract_type, normalize_brand, normalize_title)

# ---------- identifiers ----------
def gtin_checksum_valid(code: str) -> bool:
    d = re.sub(r"\D", "", code or "")
    if len(d) not in (8, 12, 13, 14):
        return False
    digits = [int(c) for c in d]
    check, body = digits[-1], digits[:-1]
    total = sum(v * (3 if (len(body) - i) % 2 == 1 else 1) for i, v in enumerate(body))
    return (10 - total % 10) % 10 == check

def normalize_gtin(code: Any) -> str:
    d = re.sub(r"\D", "", str(code or ""))
    return d.lstrip("0") if gtin_checksum_valid(d) else ""

def product_gtins(p: Dict[str, Any]) -> set:
    out = set()
    for key in ("gtin", "gtin13", "gtin12", "gtin14", "ean", "upc", "barcode"):
        g = normalize_gtin(p.get(key))
        if g: out.add(g)
    for v in p.get("variants", []) or []:
        for key in ("barcode", "gtin", "ean", "upc"):
            g = normalize_gtin(v.get(key))
            if g: out.add(g)
    return out

def product_skus(p: Dict[str, Any]) -> set:
    out = set()
    if p.get("sku"): out.add(re.sub(r"[^A-Z0-9]", "", str(p["sku"]).upper()))
    if p.get("mpn"): out.add(re.sub(r"[^A-Z0-9]", "", str(p["mpn"]).upper()))
    for v in p.get("variants", []) or []:
        if v.get("sku"): out.add(re.sub(r"[^A-Z0-9]", "", str(v["sku"]).upper()))
    return {s for s in out if len(s) >= 4}

# ---------- unit normalization ----------
UNIT_TO_BASE = {  # to ml / g / ct
    "ml": (1.0, "ml"), "l": (1000.0, "ml"), "oz": (29.5735, "ml"),
    "g": (1.0, "g"), "kg": (1000.0, "g"), "lb": (453.592, "g"), "mg": (0.001, "g"),
    "ct": (1.0, "ct"), "pack": (1.0, "ct"),
}
def normalized_size(p: Dict[str, Any]) -> Optional[Tuple[float, str]]:
    s = extract_size(p.get("title", ""))
    if not s: return None
    factor, base = UNIT_TO_BASE.get(s[1], (1.0, s[1]))
    return (round(s[0] * factor, 2), base)

def unit_price(price: Optional[float], p: Dict[str, Any]) -> Optional[Tuple[float, str]]:
    ns = normalized_size(p)
    if price is None or not ns or ns[0] <= 0: return None
    per = 100.0 if ns[1] in ("ml", "g") else 1.0
    return (round(price / ns[0] * per, 4), f"per {int(per)}{ns[1]}" if per > 1 else f"per {ns[1]}")

def _price(p: Dict[str, Any]) -> Optional[float]:
    vals = []
    for v in p.get("variants", []) or []:
        try: vals.append(float(v.get("price")))
        except (TypeError, ValueError): pass
    if not vals and p.get("price") is not None:
        try: vals.append(float(p["price"]))
        except (TypeError, ValueError): pass
    return min(vals) if vals else None

def _available(p: Dict[str, Any]) -> Optional[bool]:
    vs = p.get("variants", []) or []
    if vs: return any(v.get("available") for v in vs)
    return p.get("available")

def image_tokens(p: Dict[str, Any]) -> set:
    urls = []
    for img in p.get("images", []) or []:
        urls.append(img.get("src", "") if isinstance(img, dict) else str(img))
    if p.get("image"): urls.append(str(p["image"]))
    toks = set()
    for u in urls:
        name = urlparse(u).path.rsplit("/", 1)[-1].lower()
        name = re.sub(r"\.(jpg|jpeg|png|webp|gif).*", "", name)
        toks |= {t for t in re.split(r"[^a-z0-9]+", name) if len(t) > 2 and not t.isdigit()}
    return toks

# ---------- cascade matching ----------
def match_standard(prospect: List[Dict[str, Any]], competitor: List[Dict[str, Any]],
                   similar_threshold: float = 0.45) -> List[Dict[str, Any]]:
    idx = []
    for c in competitor:
        idx.append({"p": c, "gtins": product_gtins(c), "skus": product_skus(c),
                    "brand": normalize_brand(c.get("vendor", "")),
                    "title": normalize_title(c.get("title", ""), c.get("vendor", "")),
                    "codes": set(extract_style_codes(c.get("title", ""))),
                    "type": extract_type(c.get("title", ""), c.get("product_type", "")),
                    "size": normalized_size(c), "tokens": attribute_tokens(c),
                    "img": image_tokens(c)})
    by_gtin, by_sku = {}, {}
    for ci in idx:
        for g in ci["gtins"]: by_gtin.setdefault(g, []).append(ci)
        for s in ci["skus"]: by_sku.setdefault(s, []).append(ci)

    results, used = [], set()
    for p in prospect:
        brand = normalize_brand(p.get("vendor", ""))
        title = normalize_title(p.get("title", ""), p.get("vendor", ""))
        best = None  # (rank, confidence, ci, method, basis)
        for g in product_gtins(p):
            for ci in by_gtin.get(g, []):
                if id(ci["p"]) not in used:
                    best = (4, 0.99, ci, "gtin", f"same GTIN/EAN/UPC {g}")
        if best is None:
            codes = set(extract_style_codes(p.get("title", "")))
            for s in product_skus(p) | codes:
                for ci in by_sku.get(s, []):
                    if id(ci["p"]) not in used:
                        best = (3, 0.97, ci, "sku_mpn", f"same SKU/MPN {s}")
                if best is None and s in codes:
                    for ci in idx:
                        if s in ci["codes"] and id(ci["p"]) not in used:
                            best = (3, 0.95, ci, "style_code", f"same style code {s}")
        if best is None and brand and title:
            KIDS = {"ps","gs","td","kids","youth","toddler","infant"}
            p_kids = bool(set(re.split(r"[^a-z]+", (p.get("title","")).lower())) & KIDS)
            for ci in idx:
                if id(ci["p"]) in used or ci["brand"] != brand: continue
                if p_kids != bool(set(re.split(r"[^a-z]+", (ci["p"].get("title","")).lower())) & KIDS): continue
                ratio = SequenceMatcher(None, title, ci["title"]).ratio()
                if ratio >= 0.92:
                    cand = (2, round(0.85 + 0.1 * ratio, 3), ci, "brand_title",
                            f"same brand ({brand}), title similarity {ratio:.2f}")
                    if best is None or cand[1] > best[1]: best = cand
        if best is None:
            p_type = extract_type(p.get("title", ""), p.get("product_type", ""))
            p_size, p_tokens, p_img = normalized_size(p), attribute_tokens(p), image_tokens(p)
            GENERIC = {"shirt","t-shirt","tee","jacket","pants","shoes","shoe","sneaker",
                       "hoodie","mens","womens","retro","og","high","low","s","l","x"}
            KIDS = {"ps","gs","td","kids","youth","toddler","infant"}
            p_kids = bool(set(re.split(r"[^a-z]+", (p.get("title","")).lower())) & KIDS)
            for ci in idx:
                if id(ci["p"]) in used: continue
                if p_type and ci["type"] and p_type != ci["type"]: continue
                if p_kids != bool(set(re.split(r"[^a-z]+", (ci["p"].get("title","")).lower())) & KIDS): continue
                shared = p_tokens & ci["tokens"]
                if len(shared) < 2 or not (shared - GENERIC): continue
                union = p_tokens | ci["tokens"]
                score = 0.6 * (len(shared) / len(union) if union else 0) \
                    + 0.4 * SequenceMatcher(None, title, ci["title"]).ratio()
                basis = []
                if p_type and ci["type"] == p_type:
                    score += 0.08; basis.append(f"same type: {p_type}")
                if p_size and ci["size"] and p_size[1] == ci["size"][1] and \
                        abs(p_size[0] - ci["size"][0]) / max(p_size[0], ci["size"][0]) <= 0.25:
                    score += 0.08
                    basis.append(f"similar size: {p_size[0]:g}{p_size[1]} vs {ci['size'][0]:g}{ci['size'][1]}")
                img_shared = p_img & ci["img"]
                if len(img_shared) >= 2:
                    score += 0.05; basis.append("image filename overlap: " + ", ".join(sorted(img_shared)[:4]))
                basis.append("shared attributes: " + ", ".join(sorted(shared)[:6]))
                floor = similar_threshold if (brand and ci["brand"] == brand) else max(similar_threshold, 0.55)
                if score >= floor and (best is None or score > best[1]):
                    best = (1, round(min(score, 0.84), 3), ci, "attribute_similarity", "; ".join(basis))
        if best:
            rank, conf, ci, method, basis = best
            used.add(id(ci["p"]))
            pp, cp = _price(p), _price(ci["p"])
            tier = {4: "Exact", 3: "Exact", 2: "Probable", 1: "Similar"}[rank]
            results.append({
                "tier": tier, "method": method, "confidence": conf, "basis": basis,
                "needs_human_review": conf < 0.85 or (pp is not None and cp and abs(pp-cp)/cp > 0.4),
                "prospect": p, "competitor": ci["p"],
                "prospect_price": pp, "competitor_price": cp,
                "price_diff": round(pp - cp, 2) if pp is not None and cp is not None else None,
                "price_diff_pct": round((pp - cp) / cp * 100, 1) if pp is not None and cp else None,
                "prospect_unit_price": unit_price(pp, p),
                "competitor_unit_price": unit_price(cp, ci["p"]),
                "prospect_available": _available(p), "competitor_available": _available(ci["p"]),
            })
    return results

# ---------- price intelligence ----------
def price_intelligence(matches: List[Dict[str, Any]]) -> Dict[str, Any]:
    priced = [m for m in matches if m["prospect_price"] is not None and m["competitor_price"]]
    if not priced:
        return {"matched_priced": 0}
    ratios = [m["prospect_price"] / m["competitor_price"] for m in priced]
    cheaper = [m for m in priced if m["price_diff"] < 0]
    dearer = [m for m in priced if m["price_diff"] > 0]
    undercut = [m for m in priced if m["price_diff_pct"] is not None and m["price_diff_pct"] >= 5]
    oos_opp = [m for m in priced if m["competitor_available"] is False and m["prospect_available"]]
    return {
        "matched_priced": len(priced),
        "price_position_index": round(sum(ratios) / len(ratios) * 100, 1),  # 100 = parity
        "prospect_cheaper": len(cheaper), "prospect_dearer": len(dearer),
        "same_price": len(priced) - len(cheaper) - len(dearer),
        "undercut_by_5pct_plus": len(undercut),
        "competitor_oos_opportunities": len(oos_opp),
        "avg_price_diff_pct": round(sum(m["price_diff_pct"] for m in priced) / len(priced), 1),
    }

# ---------- change detection / alerts ----------
def snapshot(products: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    out = {}
    for p in products:
        key = str(p.get("handle") or p.get("id") or p.get("title", ""))
        if key:
            out[key] = {"title": p.get("title", ""), "price": _price(p),
                        "available": _available(p)}
    return out

def diff_snapshots(old: Dict[str, Any], new: Dict[str, Any]) -> List[Dict[str, Any]]:
    alerts = []
    for key, cur in new.items():
        prev = old.get(key)
        if prev is None:
            alerts.append({"type": "new_product", "handle": key, "title": cur["title"]})
            continue
        if prev.get("price") is not None and cur.get("price") is not None and prev["price"] != cur["price"]:
            alerts.append({"type": "price_change", "handle": key, "title": cur["title"],
                           "old_price": prev["price"], "new_price": cur["price"],
                           "change_pct": round((cur["price"] - prev["price"]) / prev["price"] * 100, 1)
                           if prev["price"] else None})
        if prev.get("available") != cur.get("available"):
            alerts.append({"type": "availability_change", "handle": key, "title": cur["title"],
                           "old": prev.get("available"), "new": cur.get("available")})
    for key, prev in old.items():
        if key not in new:
            alerts.append({"type": "removed_product", "handle": key, "title": prev.get("title", "")})
    return alerts

# ---------- structured data extraction (JSON-LD / OpenGraph) ----------
def parse_structured_data(html: str) -> List[Dict[str, Any]]:
    products = []
    for block in re.findall(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>',
                            html or "", re.S | re.I):
        try:
            data = json.loads(block.strip())
        except (ValueError, TypeError):
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and item.get("@graph"):
                items.extend(item["@graph"])
            if not isinstance(item, dict) or item.get("@type") != "Product":
                continue
            offers = item.get("offers") or {}
            if isinstance(offers, list): offers = offers[0] if offers else {}
            brand = item.get("brand") or {}
            products.append({
                "title": item.get("name", ""),
                "vendor": brand.get("name", "") if isinstance(brand, dict) else str(brand),
                "gtin": item.get("gtin13") or item.get("gtin12") or item.get("gtin") or item.get("gtin14"),
                "mpn": item.get("mpn"), "sku": item.get("sku"),
                "price": offers.get("price"), "currency": offers.get("priceCurrency"),
                "available": "InStock" in str(offers.get("availability", "")),
                "image": item.get("image") if isinstance(item.get("image"), str) else None,
                "source": "json_ld",
            })
    if not products:
        og = dict(re.findall(r'<meta[^>]+property="(og:[^"]+)"[^>]+content="([^"]*)"', html or ""))
        price = re.search(r'<meta[^>]+property="product:price:amount"[^>]+content="([^"]*)"', html or "")
        if og.get("og:title"):
            products.append({"title": og["og:title"], "image": og.get("og:image"),
                             "price": price.group(1) if price else None,
                             "source": "opengraph"})
    return products
