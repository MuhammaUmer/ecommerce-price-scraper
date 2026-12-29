"""Products To Add advice + Monitoring Dashboard (PriceEye, 2026-11-26).

Honesty contract (do not weaken it):
- Public Shopify products.json has NO sales numbers, NO revenue, NO stock
  levels and NO demand data. Nothing in this module invents them.
- "Most-selling" is therefore a PROXY ranking from evidence the scraper
  can actually see, and every file/sheet built here says so in plain words:
    Tier 1 — the same product (same brand + same normalised title) is sold
             by 2+ competing stores and is missing from the client. Two
             independent competitors stocking it is the strongest signal
             public catalog data can give.
    Tier 2 — sold by 1 competitor, in a canonical category the client
             already sells (fits the client's existing assortment).
    Tier 3 — sold by 1 competitor, in an adjacent category (review fit).
- The Shopify import CSV is built ONLY from real competitor product data
  (real titles, handles, vendors, variant SKUs/prices, images). Stock
  quantities are left BLANK on purpose — the client must set their own
  stock before importing. No field is invented.
"""
import csv
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional

from intelligence.matching_engine import ProductMatchingEngine

MAX_ADVICE_ROWS = 100

TIER_1 = "Tier 1 — Both competitors sell it"
TIER_2 = "Tier 2 — One competitor, shared category"
TIER_3 = "Tier 3 — One competitor, adjacent category"

RANKING_HONESTY_NOTE = (
    "Proxy ranking only — public Shopify catalog data has NO sales, revenue, "
    "demand or stock figures, so no product here is proven to be a "
    "'most-selling' product. Rank is by cross-competitor evidence only: "
    "products stocked by 2+ competitors rank above products stocked by 1. "
    "Confirm margin, supplier and demand before adding any product."
)

SALES_DATA_NOTE = (
    "Sales data is NOT available from public Shopify storefront data. "
    "To monitor the client's own sales and best-selling products, PriceEye "
    "needs the client's Shopify access — ask for it at onboarding "
    "(see Onboarding Checklist). Until then, monitoring covers competitor "
    "catalogues and matched-product prices only."
)

SHOPIFY_IMPORT_COLUMNS = [
    "Handle", "Title", "Body (HTML)", "Vendor", "Product Category", "Type",
    "Tags", "Published",
    "Option1 Name", "Option1 Value",
    "Option2 Name", "Option2 Value",
    "Option3 Name", "Option3 Value",
    "Variant SKU", "Variant Inventory Tracker", "Variant Inventory Qty",
    "Variant Inventory Policy", "Variant Fulfillment Service",
    "Variant Price", "Variant Compare At Price",
    "Variant Requires Shipping", "Variant Taxable", "Variant Barcode",
    "Image Src", "Image Position", "Image Alt Text", "Variant Image",
    "Variant Weight Unit", "Variant Tax Code", "Cost per item", "Status",
]


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug or "product"


def _safe_price(value: Any) -> Optional[float]:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    if price != price or price <= 0:
        return None
    return round(price, 2)


def _client_category_domains(client_products) -> set:
    domains = set()
    for p in client_products or []:
        dom = ProductMatchingEngine.normalize_category_domain(
            p.get("product_type") or p.get("category") or ""
        )
        if dom:
            domains.add(dom)
    return domains


def build_products_to_add(opportunities, client_products, competitor_products, max_rows: int = MAX_ADVICE_ROWS) -> List[Dict[str, Any]]:
    """Rank vetted competitor-only products (opportunities list).

    Groups the same product across competitors by (normalised brand,
    normalised title). Only USD-priced rows carry a price; anything else
    keeps price None and is labelled, never converted.
    """
    client_domains = _client_category_domains(client_products)
    from intelligence.category_mapping import canonical_category as _canon_cat
    client_canonical = {_canon_cat(p.get("title"), p.get("product_type") or p.get("category")) for p in client_products or []}

    # Lookup of full standardized competitor products by product URL, for
    # handle / SKU / GTIN / variants / tags / description (import CSV).
    source_by_url: Dict[str, Dict[str, Any]] = {}
    for p in competitor_products or []:
        url = (p.get("product_url") or "").strip().lower().rstrip("/")
        if url and url not in source_by_url:
            source_by_url[url] = p

    groups: Dict[tuple, Dict[str, Any]] = {}
    for opp in opportunities:
        title = (opp.get("product_title") or "").strip()
        vendor = (opp.get("vendor") or "").strip()
        if not title:
            continue
        key = (
            ProductMatchingEngine.normalize_brand(vendor),
            ProductMatchingEngine.normalize_text(title),
        )
        group = groups.get(key)
        if group is None:
            group = {
                "product_title": title,
                "brand": vendor or "Unknown",
                "members": [],
            }
            groups[key] = group
        group["members"].append(opp)

    rows: List[Dict[str, Any]] = []
    for group in groups.values():
        members = group["members"]
        stores = sorted({(m.get("competitor_store") or "").strip() for m in members if m.get("competitor_store")})
        usd_prices = [
            (_safe_price(m.get("price")), m.get("competitor_store"))
            for m in members
            if (m.get("currency") or "").upper() == "USD" and _safe_price(m.get("price")) is not None
        ]
        price = min((p for p, _ in usd_prices), default=None)
        if usd_prices:
            price_range = " – ".join(
                f"{p:.2f} USD ({store})" for p, store in sorted(set(usd_prices))
            )
        else:
            price_range = "No USD price observed (not converted or guessed)"

        first = members[0]
        category_raw = (first.get("product_category") or "").strip()
        domain = ProductMatchingEngine.normalize_category_domain(category_raw)
        from intelligence.category_mapping import canonical_category as _canon
        canonical = _canon(group["product_title"], category_raw)
        in_stock = any((m.get("availability") or "") == "in_stock" for m in members)

        if len(stores) >= 2:
            tier, tier_label = 1, TIER_1
            why = (
                f"Sold by {len(stores)} competing stores ({', '.join(stores)}) and missing "
                "from the client's catalogue — the strongest cross-competitor signal in "
                "public catalog data. Proxy ranking only: no sales figures exist in "
                "public Shopify data, so confirm demand and margin before adding."
            )
        elif (domain and domain in client_domains) or canonical in client_canonical:
            tier, tier_label = 2, TIER_2
            why = (
                f"Sold by {stores[0] if stores else 'a competitor'} in '{canonical}', a "
                "category the client already sells — fits the client's existing assortment. "
                "Proxy ranking only: no sales figures exist in public Shopify data."
            )
        else:
            tier, tier_label = 3, TIER_3
            why = (
                f"Sold by {stores[0] if stores else 'a competitor'} in '{canonical}', an "
                "adjacent category the client does not currently sell — review assortment "
                "fit before adding. Proxy ranking only: no sales figures exist in public "
                "Shopify data."
            )

        # Representative source product (cheapest in-stock member first) for
        # handle / SKU / GTIN / variants in the import CSV.
        rep = min(
            members,
            key=lambda m: (
                0 if (m.get("availability") or "") == "in_stock" else 1,
                _safe_price(m.get("price")) if _safe_price(m.get("price")) is not None else 1e12,
            ),
        )
        rep_url = (rep.get("product_url") or "").strip().lower().rstrip("/")
        source = source_by_url.get(rep_url) or {}
        rows.append(
            {
                "product_title": group["product_title"],
                "brand": group["brand"],
                "canonical_category": canonical,
                "price_usd": price,
                "price_range": price_range,
                "currency": "USD" if price is not None else "",
                "competitor_stores": ", ".join(stores),
                "competitor_count": len(stores),
                "availability": "in_stock" if in_stock else (rep.get("availability") or "unknown"),
                "recommendation_tier": tier,
                "tier_label": tier_label,
                "why_recommended": why,
                "product_url": rep.get("product_url") or "",
                "image_url": rep.get("image_url") or source.get("main_image") or "",
                "handle": source.get("handle") or slugify(group["product_title"]),
                "sku": source.get("sku") or "",
                "gtin": source.get("gtin") or "",
                "variant_count": len(source.get("variants") or []),
                "_source_product": source,
                "_representative_url": rep.get("product_url") or "",
            }
        )

    rows.sort(key=lambda r: (r["recommendation_tier"], 0 if r["availability"] == "in_stock" else 1, (r["product_title"] or "").lower()))
    for idx, row in enumerate(rows[:max_rows], start=1):
        row["rank"] = idx
    return rows[:max_rows]


def build_shopify_import_rows(advice_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One Shopify-import CSV row per real variant of each advised product.

    Only real data from the source competitor product is used. Stock
    quantities are left blank on purpose — the client sets their own stock.
    """
    import_rows: List[Dict[str, Any]] = []
    for advice in advice_rows:
        source = advice.get("_source_product") or {}
        variants = [v for v in (source.get("variants") or []) if isinstance(v, dict)]
        handle = advice.get("handle") or slugify(advice.get("product_title") or "")
        title = advice.get("product_title") or ""
        images = source.get("images") or []
        if advice.get("image_url") and advice["image_url"] not in images:
            images = [advice["image_url"]] + images
        tags = ", ".join(source.get("tags") or [])

        if not variants:
            variants = [{
                "title": "Default Title", "sku": advice.get("sku") or "",
                "barcode": advice.get("gtin") or "",
                "price": advice.get("price_usd"), "compare_at_price": None,
                "currency": "USD", "available": None, "options": {},
            }]

        for v_idx, var in enumerate(variants):
            options = var.get("options") if isinstance(var.get("options"), dict) else {}
            opt_items = list(options.items())[:3]
            row = {col: "" for col in SHOPIFY_IMPORT_COLUMNS}
            row.update({
                "Handle": handle,
                "Title": title if v_idx == 0 else "",
                "Body (HTML)": source.get("description") or "" if v_idx == 0 else "",
                "Vendor": advice.get("brand") or "",
                "Product Category": advice.get("canonical_category") or "",
                "Type": advice.get("canonical_category") or "",
                "Tags": tags if v_idx == 0 else "",
                "Published": "TRUE",
                "Variant SKU": var.get("sku") or "",
                "Variant Inventory Tracker": "",
                "Variant Inventory Qty": "",
                "Variant Inventory Policy": "deny",
                "Variant Fulfillment Service": "manual",
                "Variant Price": f"{_safe_price(var.get('price')):.2f}" if _safe_price(var.get("price")) is not None else "",
                "Variant Compare At Price": f"{_safe_price(var.get('compare_at_price')):.2f}" if _safe_price(var.get("compare_at_price")) is not None else "",
                "Variant Requires Shipping": "TRUE",
                "Variant Taxable": "TRUE",
                "Variant Barcode": var.get("barcode") or "",
                "Image Src": images[0] if (v_idx == 0 and images) else "",
                "Image Position": "1" if (v_idx == 0 and images) else "",
                "Image Alt Text": title if (v_idx == 0 and images) else "",
                "Variant Weight Unit": "kg",
                "Status": "active",
            })
            for opt_idx, (name, value) in enumerate(opt_items, start=1):
                row[f"Option{opt_idx} Name"] = str(name)
                row[f"Option{opt_idx} Value"] = str(value)
            import_rows.append(row)
    return import_rows


def write_shopify_import_csv(advice_rows: List[Dict[str, Any]], path) -> str:
    rows = build_shopify_import_rows(advice_rows)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=SHOPIFY_IMPORT_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return str(path)


def build_monitoring_dashboard(price_summary, catalog_summary, price_comparisons, potential_catalog_gaps, advice_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Dashboard numbers from THIS run only — no invented baselines.

    Price changes vs a previous run cannot be computed on the first run:
    there is no previous snapshot. The dashboard says that plainly and
    shows the largest current price gaps to watch instead.
    """
    ps = price_summary or {}
    cat = catalog_summary or {}
    price_rows = sorted(
        price_comparisons or [],
        key=lambda r: abs(r.get("absolute_price_diff") or 0),
        reverse=True,
    )[:10]
    largest_gaps = [
        {
            "client_product_title": r.get("client_product_title"),
            "competitor_store": r.get("competitor_store"),
            "competitor_product_title": r.get("competitor_product_title"),
            "client_price": r.get("client_price"),
            "competitor_price": r.get("competitor_price"),
            "currency": r.get("currency"),
            "absolute_price_diff": r.get("absolute_price_diff"),
            "percentage_price_diff": r.get("percentage_price_diff"),
            "price_position": r.get("price_position"),
        }
        for r in price_rows
    ]
    return {
        "price_position": [
            {"position": "Client cheaper", "count": ps.get("client_cheaper_count", 0)},
            {"position": "Competitor cheaper", "count": ps.get("competitor_cheaper_count", 0)},
            {"position": "Same price", "count": ps.get("same_price_count", 0)},
            {"position": "Comparable matched prices (total)", "count": ps.get("comparable_count", 0)},
            {"position": "Not comparable (excluded)", "count": ps.get("not_comparable_count", 0)},
        ],
        "largest_price_gaps": largest_gaps,
        "price_changes_note": (
            "First run — no previous snapshot exists, so price CHANGES vs last week "
            "cannot be shown yet. This run sets the baseline. From the next weekly "
            "run, this table will list products whose matched price moved, with old "
            "vs new price. The rows above are the largest CURRENT price gaps to watch."
        ),
        "new_competitor_products_this_run": len(potential_catalog_gaps or []),
        "new_products_note": (
            "'New' here means found in this run's competitor catalogues and missing "
            "from the client — without a previous snapshot, PriceEye cannot yet say "
            "which of these appeared this week vs earlier. Weekly re-runs diff "
            "against the previous run and will list genuinely new arrivals."
        ),
        "potential_opportunities": cat.get("potential_opportunities_count", 0),
        "top_products_to_add": [
            {
                "rank": r.get("rank"),
                "product_title": r.get("product_title"),
                "brand": r.get("brand"),
                "canonical_category": r.get("canonical_category"),
                "price_usd": r.get("price_usd"),
                "competitor_stores": r.get("competitor_stores"),
                "tier_label": r.get("tier_label"),
            }
            for r in (advice_rows or [])[:5]
        ],
        "onboarding": [
            {"item": "Client store URL (Shopify)", "status": "Needed from client", "notes": "The store PriceEye monitors."},
            {"item": "2–3 competitor store URLs", "status": "Needed from client", "notes": "Named by the client, or proposed by PriceEye and confirmed."},
            {"item": "Contact email (reports + alerts)", "status": "Needed from client", "notes": "Where the monthly and weekly reports are sent."},
            {"item": f"Plan confirmed: {PRICEYE_PLAN_TEXT}", "status": "Needed from client", "notes": "Monthly + weekly reports. First week free, then monthly retainer."},
            {"item": "Client Shopify access (optional, for sales monitoring)", "status": "Optional — ask at onboarding", "notes": SALES_DATA_NOTE},
        ],
        "weekly_cadence": [
            {"check": "Competitor new products", "frequency": "Weekly", "what_happens": "Re-scrape each competitor catalogue; diff vs last run; list genuinely new arrivals missing from the client."},
            {"check": "Price changes on matched products", "frequency": "Weekly", "what_happens": "Re-compare the matched pairs; list moved prices with old vs new price and price position."},
            {"check": "Stock / availability changes", "frequency": "Weekly", "what_happens": "Re-check availability flags visible in public catalog data; note products that went in/out of stock. Real stock levels are not public."},
            {"check": "New catalog gaps / Products To Add", "frequency": "Weekly", "what_happens": "Refresh the Products To Add ranking from the new run and send the updated advice file."},
            {"check": "Monthly intelligence report", "frequency": "Monthly", "what_happens": "Full report: matches, prices, gaps, categories, Products To Add, monitoring dashboard."},
        ],
        "sales_data_note": SALES_DATA_NOTE,
    }


# Keep the plan text in one place for the dashboard / cover sheet.
PRICEYE_PLAN_TEXT = "$100/month — monthly + weekly reports"
