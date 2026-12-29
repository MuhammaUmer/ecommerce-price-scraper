"""Client Product Research (PriceEye, 2026-11-26).

The client types in their OWN products (name, description, quantity) and
PriceEye researches each one with Gemini and pushes the batch instantly
to a Shopify import CSV.

Honesty contract (do not weaken it):
- Gemini is asked ONLY about what the client typed plus the real catalogue
  from the current run (client + competitor titles / categories / prices).
  It must never invent sales, demand, revenue, stock levels, reviews or
  ratings, and it must never invent a competitor price.
- A suggested price is only given when a matching / near-matching product
  actually exists in the current run's catalogue. Otherwise the price is
  blank and the report says "no competitor price found".
- If Gemini fails (quota / network / HTTP 429) the answer falls back to a
  rule-based reason with source "rule-based, AI unavailable". An AI answer
  is NEVER invented. Every researched row carries its source label.
- "Instant push" means instant export to a Shopify import CSV here.
  Direct push into the client's Shopify needs their Shopify access,
  which is NOT connected yet — the client uploads the CSV in Shopify
  Admin (Products -> Import). The module never calls Shopify.
- Quantity is the one place the client sets stock: the researched CSV
  carries the client's entered quantity in "Variant Inventory Qty"
  (with "Variant Inventory Tracker" set to "shopify" so Shopify honours
  it). The older Products To Add advice CSV still leaves quantities
  blank on purpose — that behaviour is unchanged.
"""
import csv
import io
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from intelligence.ai_advisor import AI_SOURCE, FALLBACK_SOURCE, GeminiAdvisor
from intelligence.matching_engine import ProductMatchingEngine
from intelligence.products_to_add import (
    SHOPIFY_IMPORT_COLUMNS,
    build_shopify_import_rows,
    slugify,
)

MAX_RESEARCH_PRODUCTS = 10
RULE_SOURCE = "rule-based (from catalogue data)"

# Regex patterns that prove an invented sales or demand figure. Any
# sentence matching one of these is dropped from AI advice. Note "is sold
# by" is legitimate catalogue language (a competitor sells the product)
# and is NOT banned — only a claimed number of units sold is.
BANNED_PATTERNS = (
    r"units sold",
    r"sold\s+\d",
    r"revenue",
    r"demand_score",
    r"in sales",
    r"best-seller",
    r"best seller",
    r"conversion rate",
)

# Keyword -> canonical category fallback (used when the matcher's own
# category-domain table returns nothing for the typed name/description).
_CATEGORY_KEYWORDS = {
    "footwear": ("shoe", "sneaker", "boot", "sandal", "footwear", "trainer", "heel", "loafer"),
    "apparel": ("shirt", "tshirt", "t-shirt", "hoodie", "jacket", "dress", "pants", "jeans", "apparel", "clothing", "sweater", "coat", "skirt", "shorts"),
    "skincare": ("skincare", "cream", "serum", "moisturizer", "cleanser", "lotion", "face wash", "sunscreen"),
    "home fragrance": ("candle", "diffuser", "fragrance", "room spray", "home fragrance"),
    "bags": ("bag", "backpack", "tote", "handbag", "purse"),
    "pet": ("dog", "cat", "pet", "puppy", "kitten"),
    "jewelry": ("necklace", "ring", "earring", "bracelet", "jewelry", "jewellery"),
    "beauty": ("makeup", "lipstick", "mascara", "cosmetic", "beauty"),
    "home": ("pillow", "blanket", "mug", "decor", "lamp", "furniture"),
    "sports": ("yoga", "gym", "fitness", "workout", "sport"),
}


# ------------------------------------------------------------------ helpers
def _get(prod: Dict[str, Any], *keys: str, default: Any = "") -> Any:
    for key in keys:
        value = prod.get(key)
        if value not in (None, ""):
            return value
    return default


def _safe_price(value: Any) -> Optional[float]:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    if price != price or price <= 0:
        return None
    return round(price, 2)


def _clean_text(text: str, limit: int = 600) -> str:
    """Collapse whitespace, drop any sentence carrying a banned (invented
    sales/demand) claim, and truncate. Never returns a banned phrase."""
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    kept = []
    for sentence in sentences:
        lowered = sentence.lower()
        if any(re.search(pattern, lowered) for pattern in BANNED_PATTERNS):
            continue
        kept.append(sentence.strip())
    cleaned = " ".join(kept).strip()
    return cleaned[:limit]


def _category_from_keywords(name: str, description: str) -> str:
    """Category from the typed name + description. Tries the matcher's own
    category-domain table first, then a small keyword table."""
    combined = f"{name or ''} {description or ''}".strip()
    domain = ProductMatchingEngine.normalize_category_domain(combined)
    if domain:
        return domain.replace("_", " ").title()
    lowered = ProductMatchingEngine.normalize_text(combined)
    tokens = set(lowered.split())
    for category, keywords in _CATEGORY_KEYWORDS.items():
        if any(kw in lowered for kw in keywords) or any(kw in tokens for kw in keywords):
            return category.title()
    return "Uncategorized"


def _catalogue_entries(catalogue) -> List[Dict[str, Any]]:
    """Normalise the catalogue argument into a flat list of entries.

    Accepts a dict {"client_products": [...], "competitor_products": [...]},
    a dict {"products": [...]}, or a plain list of products. Each entry
    keeps the fields research needs and nothing else.
    """
    if catalogue is None:
        return []
    if isinstance(catalogue, dict):
        raw: List[Dict[str, Any]] = []
        for key in ("client_products", "competitor_products", "products"):
            items = catalogue.get(key)
            if items:
                role = "client" if key == "client_products" else "competitor"
                for prod in items:
                    raw.append((role, prod))
    elif isinstance(catalogue, list):
        raw = [("competitor", prod) for prod in catalogue]
    else:
        return []
    entries: List[Dict[str, Any]] = []
    for role, prod in raw:
        if not isinstance(prod, dict):
            continue
        entries.append({
            "title": str(_get(prod, "title", "product_name", "product_title", default="")).strip(),
            "brand": str(_get(prod, "vendor", "brand", default="")).strip(),
            "category": str(_get(prod, "product_type", "category", "canonical_category", default="")).strip(),
            "price_usd": _safe_price(_get(prod, "price", "price_usd", default=None)),
            "currency": str(_get(prod, "currency", default="")).upper(),
            "store": str(_get(prod, "store_domain", "store_name", "competitor_store", default="")).strip(),
            "store_type": role,
            "url": str(_get(prod, "product_url", default="")).strip(),
        })
    return [entry for entry in entries if entry["title"]]


def build_catalogue_summary(catalogue) -> Dict[str, Any]:
    """Small counts + the flat entry list, for prompts and for tests."""
    entries = _catalogue_entries(catalogue)
    return {
        "client_count": sum(1 for e in entries if e["store_type"] == "client"),
        "competitor_count": sum(1 for e in entries if e["store_type"] == "competitor"),
        "total_count": len(entries),
        "entries": entries,
    }


def _find_similar(product: Dict[str, Any], entries: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Best catalogue match for the typed product, using the same token
    similarity the matching engine uses. Returns None below 0.64."""
    name = (product.get("product_name") or product.get("name") or "").strip()
    if not name or not entries:
        return None
    norm_name = ProductMatchingEngine.normalize_text(name)
    name_tokens = set(norm_name.split())
    best: Optional[Dict[str, Any]] = None
    best_sim = 0.0
    # Competitors first: on an exact tie (the same title in the client's
    # own store and a competitor's), the competitor match is the useful
    # one for "should I add this product?" research.
    ordered = sorted(entries, key=lambda e: 0 if e["store_type"] == "competitor" else 1)
    for entry in ordered:
        norm_title = ProductMatchingEngine.normalize_text(entry["title"])
        sim = ProductMatchingEngine._token_similarity(
            name_tokens, set(norm_title.split()), norm_name, norm_title
        )
        if sim > best_sim:
            best_sim = sim
            best = entry
    if best is None or best_sim < 0.64:
        return None
    return {
        "entry": best,
        "similarity": round(best_sim, 4),
        "match_type": "Probable" if best_sim >= 0.80 else "Possible",
        "store": best["store"],
        "store_type": best["store_type"],
        "title": best["title"],
        "price_usd": best["price_usd"],
        "category": best["category"],
    }


# ------------------------------------------------------------- validation
def validate_research_products(products) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Validate the client's typed rows. Returns (valid_rows, errors).

    Rules: name required and non-empty; quantity an integer >= 1
    (missing quantity defaults to 1); price, when given, >= 0; at most
    10 products per batch (extras are dropped with an error). Invalid
    rows are excluded, never silently fixed — except a missing quantity,
    which defaults to 1.
    """
    valid: List[Dict[str, Any]] = []
    errors: List[str] = []
    for idx, raw in enumerate(products or [], start=1):
        if not isinstance(raw, dict):
            errors.append(f"Product {idx}: not a valid product row.")
            continue
        name = str(raw.get("product_name") or raw.get("name") or "").strip()
        if not name:
            errors.append(f"Product {idx}: product name is required.")
            continue
        description = str(raw.get("description") or "").strip()
        brand = str(raw.get("brand") or "").strip()
        quantity_raw = raw.get("quantity", 1)
        if quantity_raw in (None, ""):
            quantity = 1
        elif isinstance(quantity_raw, bool):
            errors.append(f"Product {idx} ({name}): quantity must be a whole number of 1 or more.")
            continue
        else:
            try:
                quantity_float = float(quantity_raw)
            except (TypeError, ValueError):
                errors.append(f"Product {idx} ({name}): quantity must be a whole number of 1 or more.")
                continue
            if quantity_float != int(quantity_float) or quantity_float < 1:
                errors.append(f"Product {idx} ({name}): quantity must be a whole number of 1 or more.")
                continue
            quantity = int(quantity_float)
        price = _safe_price(raw.get("price_usd", raw.get("price")))
        if raw.get("price_usd", raw.get("price")) not in (None, "", 0, 0.0) and price is None:
            errors.append(f"Product {idx} ({name}): price must be 0 or more in USD.")
            continue
        valid.append({
            "product_name": name,
            "description": description,
            "brand": brand,
            "quantity": quantity,
            "price_usd": price,
        })
    if len(valid) > MAX_RESEARCH_PRODUCTS:
        errors.append(
            f"Only {MAX_RESEARCH_PRODUCTS} products can be researched at once — "
            f"the first {MAX_RESEARCH_PRODUCTS} were kept."
        )
        valid = valid[:MAX_RESEARCH_PRODUCTS]
    return valid, errors


# ------------------------------------------------------- Gemini prompt/parse
def build_research_prompt(product: Dict[str, Any], catalogue) -> str:
    """Prompt grounded ONLY in what the client typed + the real catalogue
    from this run. The similar product (if any) is listed with its real
    price; when there is none, the prompt says so explicitly, so Gemini
    cannot invent a competitor price."""
    summary = build_catalogue_summary(catalogue)
    similar = _find_similar(product, summary["entries"])
    lines = [
        "You are PriceEye, a product-intelligence assistant for a Shopify store owner.",
        "Answer ONLY about the product below and the catalogue facts below. "
        "Use simple English. NEVER invent sales numbers, demand, revenue, stock "
        "levels, reviews or ratings — public Shopify catalogue data has none of "
        "these. NEVER invent a competitor price: only use a price listed below. "
        "If you do not know something, say so.",
        "",
        "Product the client typed in:",
        f"- Name: {product.get('product_name')}",
        f"- Brand: {product.get('brand') or 'not given'}",
        f"- Description: {product.get('description') or 'not given'}",
        f"- Quantity: {product.get('quantity', 1)}",
        f"- Client's price: {product.get('price_usd')} USD" if product.get("price_usd") else "- Client's price: not given",
        "",
        "Catalogue facts from this run "
        f"({summary['client_count']} client products, {summary['competitor_count']} competitor products):",
    ]
    if similar:
        entry = similar["entry"]
        lines.append(
            f"- A similar product exists: '{entry['title']}' in the "
            f"{similar['store_type']} store {entry['store'] or 'unknown store'}"
            + (f" for {entry['price_usd']:.2f} USD" if entry["price_usd"] else " (no USD price listed)")
            + f" — similarity {similar['similarity']}."
        )
    else:
        lines.append("- No similar product was found in this run's catalogue.")
    lines += [
        "",
        "Reply in exactly this format, one item per line:",
        "Category: <suggested category, e.g. Footwear>",
        "Price range USD: <low>-<high> (only when a similar product with a price is listed above; otherwise write exactly: no competitor price found)",
        "Advice: <1-2 sentences on whether to add this product and why>",
        "Match: <Yes — <store> | No>",
    ]
    return "\n".join(lines)


def parse_gemini_research(answer: Optional[str], product: Dict[str, Any]) -> Dict[str, Any]:
    """Parse Gemini's structured answer back into fields. Any sentence
    carrying an invented sales/demand claim is dropped. A price is only
    returned when the answer actually gives one — the caller (research_products)
    then blanks it when no catalogue match exists."""
    result = {
        "product_name": product.get("product_name", ""),
        "suggested_category": "",
        "price_low": None,
        "price_high": None,
        "ai_advice": "",
        "match_found": False,
        "matched_store": "",
    }
    if not answer:
        return result
    fields: Dict[str, str] = {"category": "", "price": "", "advice": "", "match": ""}
    current: Optional[str] = None
    for line in str(answer).splitlines():
        # Label may carry extra words before the colon ("Price range USD:").
        match = re.match(r"\s*(category|price|advice|match)\b[^:]*:\s*(.*)", line, re.I)
        if match:
            key = match.group(1).lower()
            fields[key] = match.group(2).strip()
            current = key
        elif current and line.strip():
            fields[current] += " " + line.strip()
    if fields["category"]:
        result["suggested_category"] = fields["category"].strip()[:80]
    price_text = fields["price"]
    if price_text and "no competitor price" not in price_text.lower():
        range_match = re.search(
            r"\$?\s*(\d+(?:\.\d{1,2})?)\s*(?:[-–—]|to)\s*\$?\s*(\d+(?:\.\d{1,2})?)",
            price_text,
        )
        if range_match:
            low = _safe_price(range_match.group(1))
            high = _safe_price(range_match.group(2))
            if low is not None and high is not None:
                result["price_low"], result["price_high"] = min(low, high), max(low, high)
        else:
            single = re.search(r"\$?\s*(\d+(?:\.\d{1,2})?)", price_text)
            if single:
                price = _safe_price(single.group(1))
                if price is not None:
                    result["price_low"] = result["price_high"] = price
    advice_text = fields["advice"]
    if not advice_text:
        # Unstructured answer: use everything except the labelled lines.
        leftovers = []
        for line in str(answer).splitlines():
            if re.match(r"\s*(category|price|advice|match)\b[^:]*:", line, re.I):
                continue
            if line.strip():
                leftovers.append(line.strip())
        advice_text = " ".join(leftovers)
    result["ai_advice"] = _clean_text(advice_text)
    match_text = fields["match"]
    if match_text and match_text.strip().lower().startswith("yes"):
        result["match_found"] = True
        store_match = re.search(r"\(([^)]+)\)", match_text)
        if store_match:
            result["matched_store"] = store_match.group(1).strip()
        else:
            after_dash = re.split(r"[—\-]", match_text, maxsplit=1)
            if len(after_dash) > 1 and after_dash[1].strip():
                result["matched_store"] = after_dash[1].strip()[:80]
    return result


# ------------------------------------------------------------ rule fallback
def rule_based_research(product: Dict[str, Any], catalogue) -> Dict[str, Any]:
    """Rule-based research from the real catalogue only. Used when Gemini
    is unavailable, and as the base the Gemini answer is checked against."""
    summary = build_catalogue_summary(catalogue)
    similar = _find_similar(product, summary["entries"])
    category = _category_from_keywords(
        product.get("product_name", ""), product.get("description", "")
    )
    if similar and similar.get("category"):
        domain = ProductMatchingEngine.normalize_category_domain(similar["category"])
        if domain:
            category = domain.replace("_", " ").title()
    if similar:
        entry = similar["entry"]
        price = entry["price_usd"]
        if similar["store_type"] == "client":
            advice = (
                f"This product (or a very similar one, '{entry['title']}') already "
                "exists in the client's own store — check before adding a duplicate."
            )
        else:
            advice = (
                f"A similar product '{entry['title']}' is sold by "
                f"{entry['store'] or 'a competitor'}"
                + (f" for {price:.2f} USD" if price else "")
                + " — compare the price and category before adding it."
            )
    else:
        price = None
        advice = (
            "No similar product was found in this run's catalogue, so this looks "
            "like a new product for the store. Set the price from supplier cost "
            "and margin — no competitor price was found to compare with."
        )
    return {
        "product_name": product.get("product_name", ""),
        "description": product.get("description", ""),
        "quantity": product.get("quantity", 1),
        "brand": product.get("brand", ""),
        "price_usd": product.get("price_usd"),
        "suggested_category": category,
        "suggested_price_low": price,
        "suggested_price_high": price,
        "suggested_price_usd": price,
        "ai_advice": _clean_text(advice),
        "ai_source": RULE_SOURCE,
        "match_found": bool(similar),
        "matched_store": similar["store"] if similar else "",
        "matched_title": similar["title"] if similar else "",
        "matched_price_usd": price,
        "match_similarity": similar["similarity"] if similar else None,
        "match_type": similar["match_type"] if similar else "",
    }


# -------------------------------------------------------------- research run
def research_products(products, advisor: Optional[GeminiAdvisor] = None,
                      catalogue=None, sleep_seconds: float = 10.0) -> List[Dict[str, Any]]:
    """Research up to 10 validated products with Gemini (or rule-based
    fallback). One Gemini call per product, cache reused, 10s gap between
    live calls only — cached answers are instant and need no gap."""
    valid, _errors = validate_research_products(products)
    summary = build_catalogue_summary(catalogue)
    entries = summary["entries"]
    researched: List[Dict[str, Any]] = []
    previous_was_live = False
    for product in valid:
        if previous_was_live and sleep_seconds:
            time.sleep(sleep_seconds)
        previous_was_live = False
        similar = _find_similar(product, entries)
        parsed: Dict[str, Any] = {}
        source = FALLBACK_SOURCE
        if advisor is not None:
            prompt = build_research_prompt(product, catalogue)
            payload = {
                "kind": "client_product_research",
                "name": product["product_name"],
                "brand": product.get("brand") or "",
                "quantity": product["quantity"],
            }
            answer, source = advisor.ask(payload, prompt)
            if answer:
                parsed = parse_gemini_research(answer, product)
                if source == AI_SOURCE:
                    previous_was_live = True
        if not parsed or not parsed.get("ai_advice"):
            base = rule_based_research(product, catalogue)
            base["ai_source"] = FALLBACK_SOURCE
            researched.append(base)
            continue
        # The catalogue match is authoritative, not Gemini's claim: if no
        # similar product exists in this run, no price may be suggested.
        if not similar:
            parsed["price_low"] = None
            parsed["price_high"] = None
        else:
            matched_price = similar["price_usd"]
            low, high = parsed.get("price_low"), parsed.get("price_high")
            if matched_price is not None:
                if low is None and high is None:
                    low = high = matched_price
                elif not (low <= matched_price <= high):
                    low = high = matched_price
            parsed["price_low"], parsed["price_high"] = low, high
        category = parsed.get("suggested_category") or _category_from_keywords(
            product["product_name"], product.get("description", "")
        )
        low, high = parsed.get("price_low"), parsed.get("price_high")
        suggested = None
        if low is not None and high is not None:
            suggested = round((low + high) / 2, 2)
        researched.append({
            "product_name": product["product_name"],
            "description": product.get("description", ""),
            "quantity": product["quantity"],
            "brand": product.get("brand", ""),
            "price_usd": product.get("price_usd"),
            "suggested_category": category,
            "suggested_price_low": low,
            "suggested_price_high": high,
            "suggested_price_usd": suggested,
            "ai_advice": _clean_text(parsed.get("ai_advice") or ""),
            "ai_source": source,
            "match_found": bool(similar),
            "matched_store": similar["store"] if similar else "",
            "matched_title": similar["title"] if similar else "",
            "matched_price_usd": similar["price_usd"] if similar else None,
            "match_similarity": similar["similarity"] if similar else None,
            "match_type": similar["match_type"] if similar else "",
        })
    return researched


# ------------------------------------------------------------- instant push
def accumulate_pushed(pushed, new_batch) -> List[Dict[str, Any]]:
    """Append a newly researched batch to the already-pushed list, so a
    second batch never loses the first. Returns a new list."""
    return list(pushed or []) + list(new_batch or [])


def researched_to_shopify_rows(researched_products) -> List[Dict[str, Any]]:
    """Map researched products to Shopify import rows (SHOPIFY_IMPORT_COLUMNS).

    Reuses build_shopify_import_rows() for the real import shape, then
    fills in the one thing only the client can set: Variant Inventory Qty
    = the quantity the client typed, with Variant Inventory Tracker =
    "shopify" so Shopify honours it. Price is the Gemini suggested price
    when present, else the client's own entered price, else blank.
    """
    advice_rows: List[Dict[str, Any]] = []
    for item in researched_products or []:
        price = item.get("suggested_price_usd")
        if price is None:
            price = item.get("price_usd")
        advice_rows.append({
            "product_title": item.get("product_name") or "",
            "brand": item.get("brand") or "Client",
            "canonical_category": item.get("suggested_category") or "",
            "price_usd": price,
            "handle": slugify(item.get("product_name") or ""),
            "sku": "",
            "gtin": "",
            "_source_product": {
                "description": item.get("description") or "",
                "variants": [],
                "images": [],
                "tags": [],
            },
        })
    rows = build_shopify_import_rows(advice_rows)
    quantities = [item_quantity(item) for item in (researched_products or [])]
    for row, quantity in zip(rows, quantities):
        # build_shopify_import_rows makes exactly one row per advice row
        # when the source product has no variants.
        row["Variant Inventory Qty"] = str(quantity)
        row["Variant Inventory Tracker"] = "shopify"
    return rows


def item_quantity(item: Dict[str, Any]) -> int:
    quantity = item.get("quantity", 1)
    try:
        quantity = int(float(quantity))
    except (TypeError, ValueError):
        quantity = 1
    return quantity if quantity >= 1 else 1


def write_researched_csv(researched_products, path) -> str:
    """Write the researched products to a Shopify import CSV at `path`
    and return the path as a string."""
    rows = researched_to_shopify_rows(researched_products)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=SHOPIFY_IMPORT_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return str(path)


def researched_to_csv_text(researched_products) -> str:
    """Same CSV as write_researched_csv, as a string (for Streamlit
    download buttons, which need bytes/text in memory)."""
    rows = researched_to_shopify_rows(researched_products)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=SHOPIFY_IMPORT_COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()
