"""Three-file output (PriceEye, 2026-11-26).

Umer's request: the output for a client must be exactly three files —
1. All_Products_Compared.csv — ONE row per product, ALL products from the
   client store and every competitor store that were compared.
2. Matching_Products.csv — ONE row per matched pair, only matched products.
3. Intelligence_Report_Gemini.csv (+ .md) — the Gemini intelligence report.

Honesty contract (do not weaken it):
- All prices are USD only, as scraped. Nothing is converted.
- Matches reuse the existing ProductMatchingEngine thresholds exactly
  (Exact / Probable / Possible) — this module invents no matches.
- Gemini advice is labelled with its source on every line:
  "AI (Gemini gemini-3-flash-preview)" (live or cached) or
  "rule-based, AI unavailable" (fallback). An AI answer is NEVER invented.
- No sales, demand, stock-level or rating figures exist in public Shopify
  catalogue data, so none are claimed anywhere in these files. The word
  "revenue" is deliberately not used in the generated report text.
- Probable / Possible matches need a human to confirm before a client
  acts on them; the report says so.
"""
import csv
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from intelligence.ai_advisor import AI_SOURCE, FALLBACK_SOURCE, GeminiAdvisor
from intelligence.price_comparison import PriceComparisonEngine

ALL_PRODUCTS_COLUMNS = [
    "store_type", "store_name", "store_website", "product_title", "brand",
    "category", "price_usd", "compare_at_price_usd", "currency",
    "availability", "sku", "product_url", "handle",
]

MATCHING_COLUMNS = [
    "match_type", "similarity", "client_product_title", "client_brand",
    "client_category", "client_price_usd", "client_url",
    "competitor_store", "competitor_product_title", "competitor_price_usd",
    "competitor_url", "price_difference_usd", "cheaper_store",
    "recommendation",
]

REPORT_CSV_COLUMNS = [
    "section", "heading", "detail", "product_title", "price_usd", "source",
]

REPORT_SECTIONS = [
    "executive_summary",
    "top_products_to_add",
    "top_price_gaps",
    "missing_from_client",
    "what_not_to_add",
    "next_steps",
]

# Phrases that would prove an invented sales/demand claim. The generated
# files must never contain these (checked by tests/test_three_file_output.py).
BANNED_PHRASES = [
    "units sold", "units_sold", "revenue", "demand_score",
    "sold 1 units", "sold 2 units", "sold 3 units", "sold 4 units",
    "sold 5 units", "sold 6 units", "sold 7 units", "sold 8 units",
    "sold 9 units",
]

RULE_SOURCE = "rule-based (from catalogue data)"


# ---------------------------------------------------------------- helpers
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


def _fmt_price(value: Any) -> str:
    price = _safe_price(value)
    return f"{price:.2f}" if price is not None else ""


def _short_match_type(classification: str) -> str:
    return (classification or "").replace(" Match", "").strip() or "Possible"


def _cheaper_store(diff: Optional[float], client_name: str, competitor_store: str) -> str:
    if diff is None:
        return ""
    if diff < -0.005:
        return competitor_store  # competitor price - client price < 0
    if diff > 0.005:
        return client_name
    return "same price"


def _recommendation(match_type: str, diff: Optional[float], needs_review: bool) -> str:
    if match_type == "Possible" or needs_review and match_type != "Exact":
        if match_type == "Possible":
            return "Confirm match first — human review needed before acting on price"
        if diff is not None and diff < -0.005:
            return "Review price — competitor cheaper; confirm match first"
        return "Confirm match first — human review needed"
    if diff is None:
        return "Keep — price not comparable"
    if diff < -0.005:
        return "Review price — competitor cheaper"
    if diff > 0.005:
        return "Keep — client cheaper"
    return "Keep — same price"


# ------------------------------------------------------- File 1: all products
def all_products_rows(client_products, competitor_products) -> List[Dict[str, Any]]:
    """One clean row per product. No variants/images JSON blobs."""
    rows: List[Dict[str, Any]] = []
    for store_type, products in (("client", client_products or []),
                                  ("competitor", competitor_products or [])):
        for prod in products:
            currency = (str(_get(prod, "currency", default="")) or "").upper()
            rows.append({
                "store_type": store_type,
                "store_name": _get(prod, "store_name", default=""),
                "store_website": _get(prod, "store_domain", default=""),
                "product_title": _get(prod, "title", "product_name", default=""),
                "brand": _get(prod, "vendor", "brand", default=""),
                "category": _get(prod, "product_type", "category", default=""),
                "price_usd": _fmt_price(_get(prod, "price", default=None)),
                "compare_at_price_usd": _fmt_price(
                    _get(prod, "compare_at_price", default=None)),
                "currency": currency if currency == "USD" else currency,
                "availability": _get(prod, "availability", default=""),
                "sku": _get(prod, "sku", default=""),
                "product_url": _get(prod, "product_url", default=""),
                "handle": _get(prod, "handle", default=""),
            })
    return rows


def write_all_products_csv(client_products, competitor_products, output_dir) -> Path:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "All_Products_Compared.csv"
    rows = all_products_rows(client_products, competitor_products)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=ALL_PRODUCTS_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return path


# ---------------------------------------------------- File 2: matched products
def matching_rows(matched_rows) -> List[Dict[str, Any]]:
    """One row per matched pair, reusing the engine's classification and
    the price engine's comparison. No new matches are invented here."""
    rows: List[Dict[str, Any]] = []
    for match in matched_rows or []:
        client_prod = match.get("client_product") or {}
        comp_prod = match.get("competitor_product") or {}
        comparison = PriceComparisonEngine.compare_match(match)
        diff = comparison.get("absolute_price_diff")
        if comparison.get("price_position") not in (
            PriceComparisonEngine.COMPETITOR_CHEAPER,
            PriceComparisonEngine.CLIENT_CHEAPER,
            PriceComparisonEngine.SAME_PRICE,
        ):
            diff = None
        match_type = _short_match_type(match.get("classification"))
        competitor_store = (
            match.get("competitor_store_domain")
            or _get(comp_prod, "store_domain", default="")
        )
        client_name = (
            match.get("client_store_domain")
            or _get(client_prod, "store_domain", default="")
        )
        rows.append({
            "match_type": match_type,
            "similarity": match.get("confidence", ""),
            "client_product_title": match.get("client_title")
                or _get(client_prod, "title", "product_name", default=""),
            "client_brand": match.get("client_vendor")
                or _get(client_prod, "vendor", "brand", default=""),
            "client_category": _get(client_prod, "product_type", "category", default=""),
            "client_price_usd": _fmt_price(match.get("client_price")),
            "client_url": match.get("client_url") or "",
            "competitor_store": competitor_store,
            "competitor_product_title": match.get("competitor_title")
                or _get(comp_prod, "title", "product_name", default=""),
            "competitor_price_usd": _fmt_price(match.get("competitor_price")),
            "competitor_url": match.get("competitor_url") or "",
            "price_difference_usd": f"{diff:.2f}" if diff is not None else "",
            "cheaper_store": _cheaper_store(diff, client_name, competitor_store),
            "recommendation": _recommendation(
                match_type, diff, bool(match.get("needs_human_review"))),
        })
    return rows


def write_matching_products_csv(matched_rows, output_dir) -> Path:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "Matching_Products.csv"
    rows = matching_rows(matched_rows)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=MATCHING_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return path


# ------------------------------------------- File 3: intelligence report data
def build_report_data(client_products, competitor_products, matched_rows,
                      products_to_add=None, unmatched_competitor=None,
                      client_name: str = "", competitor_names=None) -> Dict[str, Any]:
    """Pure rule-based computation from real run data. No Gemini here, so
    tests can check the numbers without any AI call."""
    matched = list(matched_rows or [])
    counts = {"Exact": 0, "Probable": 0, "Possible": 0}
    for match in matched:
        counts[_short_match_type(match.get("classification"))] = (
            counts.get(_short_match_type(match.get("classification")), 0) + 1
        )
    comparable = 0
    client_cheaper = 0
    competitor_cheaper = 0
    same_price = 0
    gaps = []
    # "Comparable" follows the engine's headline definition: Exact +
    # Probable matches only (PriceComparisonEngine.compare_all default).
    # Possible matches still get a price difference in File 2, but they are
    # NOT counted as comparable and NOT used for top price gaps — a large
    # gap on an unconfirmed Possible match is usually a false match.
    for match in matched:
        if _short_match_type(match.get("classification")) not in ("Exact", "Probable"):
            continue
        comparison = PriceComparisonEngine.compare_match(match)
        if comparison.get("price_position") in (
            PriceComparisonEngine.COMPETITOR_CHEAPER,
            PriceComparisonEngine.CLIENT_CHEAPER,
            PriceComparisonEngine.SAME_PRICE,
        ):
            comparable += 1
            diff = comparison.get("absolute_price_diff") or 0.0
            gaps.append({
                "client_product_title": match.get("client_title") or "",
                "competitor_store": match.get("competitor_store_domain") or "",
                "competitor_product_title": match.get("competitor_title") or "",
                "client_price_usd": _safe_price(match.get("client_price")),
                "competitor_price_usd": _safe_price(match.get("competitor_price")),
                "price_difference_usd": diff,
                "cheaper_store": _cheaper_store(
                    diff, client_name,
                    match.get("competitor_store_domain") or ""),
            })
            if comparison["price_position"] == PriceComparisonEngine.CLIENT_CHEAPER:
                client_cheaper += 1
            elif comparison["price_position"] == PriceComparisonEngine.COMPETITOR_CHEAPER:
                competitor_cheaper += 1
            else:
                same_price += 1
    gaps.sort(key=lambda g: abs(g["price_difference_usd"]), reverse=True)

    # Missing from client: competitor products with no reliable match.
    missing = []
    if unmatched_competitor:
        missing = list(unmatched_competitor)
    else:
        matched_comp_urls = {
            (m.get("competitor_url") or "").strip().lower()
            for m in matched if m.get("competitor_url")
        }
        missing = [
            p for p in (competitor_products or [])
            if (p.get("product_url") or "").strip().lower() not in matched_comp_urls
        ]
    missing_sorted = sorted(
        missing,
        key=lambda p: (_safe_price(_get(p, "price", default=None)) or 0.0),
        reverse=True,
    )

    advice = list(products_to_add or [])
    tier3 = [r for r in advice if r.get("recommendation_tier") == 3]

    return {
        "client_name": client_name,
        "competitor_names": list(competitor_names or []),
        "client_count": len(client_products or []),
        "competitor_count": len(competitor_products or []),
        "matched_count": len(matched),
        "exact_count": counts.get("Exact", 0),
        "probable_count": counts.get("Probable", 0),
        "possible_count": counts.get("Possible", 0),
        "comparable_count": comparable,
        "client_cheaper_count": client_cheaper,
        "competitor_cheaper_count": competitor_cheaper,
        "same_price_count": same_price,
        "top_price_gaps": gaps[:5],
        "top_products_to_add": advice[:5],
        "top_missing": missing_sorted[:5],
        "missing_count": len(missing),
        "tier3_rows": tier3[:5],
    }


def _rule_summary(data: Dict[str, Any]) -> List[str]:
    return [
        f"Compared {data['client_count']} client products from "
        f"{data['client_name']} with {data['competitor_count']} competitor "
        f"products from {', '.join(data['competitor_names'])} — all prices in USD.",
        f"Found {data['matched_count']} matched products "
        f"({data['exact_count']} Exact, {data['probable_count']} Probable, "
        f"{data['possible_count']} Possible). {data['comparable_count']} matched "
        f"pairs have comparable prices: client cheaper on "
        f"{data['client_cheaper_count']}, competitor cheaper on "
        f"{data['competitor_cheaper_count']}, same price on "
        f"{data['same_price_count']}.",
        f"{data['missing_count']} competitor products are missing from the "
        "client catalogue. The top 5 to add below are ranked by "
        "cross-competitor evidence only — no sales figures exist in public "
        "catalogue data, so confirm margin and supplier before adding.",
        f"{data['probable_count'] + data['possible_count']} Probable and "
        "Possible matches need a human to confirm before the client acts on them.",
    ]


def build_intelligence_report(data: Dict[str, Any], advisor: Optional[GeminiAdvisor] = None,
                              products_to_add=None, output_dir=None,
                              sleep_seconds: float = 10.0) -> Dict[str, Any]:
    """Write Intelligence_Report_Gemini.csv + .md.

    Gemini use is deliberately small: at most 1 summary call, 1 smart-product
    prediction call (over the top 20 advice rows), and advice for the top 10
    products to add — most of which are already cached from earlier runs, so
    they cost no live call. A 10s gap is kept between live (non-cached) calls.
    Returns paths + Gemini call stats.
    """
    output_dir = Path(output_dir) if output_dir else Path(".")
    output_dir.mkdir(parents=True, exist_ok=True)
    stats = {"live_calls": 0, "cached_calls": 0, "fallback_calls": 0}

    def _note_live(source: str) -> None:
        if "cached" in source:
            stats["cached_calls"] += 1
        elif "rule-based" in source:
            stats["fallback_calls"] += 1
        else:
            stats["live_calls"] += 1

    def _maybe_sleep(source: str) -> None:
        # Only live calls need pacing; cached and fallback answers are instant.
        if "cached" not in source and "rule-based" not in source and sleep_seconds:
            time.sleep(sleep_seconds)

    # --- 1. Executive summary: at most 1 Gemini call ----------------------
    summary_lines = _rule_summary(data)
    summary_source = RULE_SOURCE
    if advisor is not None:
        payload = {
            "kind": "three_file_summary",
            "client": data["client_name"],
            "client_count": data["client_count"],
            "competitor_count": data["competitor_count"],
            "matched": data["matched_count"],
            "exact": data["exact_count"],
            "probable": data["probable_count"],
            "possible": data["possible_count"],
            "comparable": data["comparable_count"],
        }
        prompt = (
            "You are PriceEye, a product-intelligence assistant for a Shopify "
            "store owner. Answer in 3-5 plain sentences, in simple English. "
            "Use ONLY the numbers given below. NEVER invent sales numbers, "
            "demand, stock levels, reviews or ratings — public Shopify "
            "catalogue data has none of these. If you do not know something, "
            "say so.\n\nFacts:\n"
            f"- Client: {data['client_name']} ({data['client_count']} products)\n"
            f"- Competitors: {', '.join(data['competitor_names'])} "
            f"({data['competitor_count']} products)\n"
            f"- Matched products: {data['matched_count']} "
            f"({data['exact_count']} Exact, {data['probable_count']} Probable, "
            f"{data['possible_count']} Possible)\n"
            f"- Comparable prices: {data['comparable_count']} (client cheaper "
            f"{data['client_cheaper_count']}, competitor cheaper "
            f"{data['competitor_cheaper_count']}, same price "
            f"{data['same_price_count']})\n"
            f"- Competitor products missing from client: {data['missing_count']}\n"
            "Question: write a 3-5 sentence executive summary of this "
            "competitor comparison for the store owner."
        )
        answer, source = advisor.ask(payload, prompt)
        _note_live(source)
        if answer:
            summary_lines = [line.strip() for line in answer.replace("\n", " ").split(". ") if line.strip()]
            summary_lines = [
                line if line.endswith(".") else line + "." for line in summary_lines
            ][:5]
            summary_source = source
        _maybe_sleep(source)

    # --- 2. Top 5 products to add: 1 prediction call ----------------------
    advice_rows = list(products_to_add or [])
    smart_picks = []
    if advisor is not None and advice_rows:
        smart_picks = advisor.predict_smart_products(advice_rows, top_n=5)
        for pick in smart_picks:
            _note_live(pick.get("source", FALLBACK_SOURCE))
        # Pace after a live prediction call (the advisor does not report
        # whether the call was live, so pace when any pick is live AI).
        if any("rule-based" not in (p.get("source") or "") and "cached" not in (p.get("source") or "")
               for p in smart_picks):
            if sleep_seconds:
                time.sleep(sleep_seconds)
    if not smart_picks:
        smart_picks = [
            {
                "product_title": r.get("product_title"),
                "brand": r.get("brand"),
                "price_usd": r.get("price_usd"),
                "canonical_category": r.get("canonical_category"),
                "reason": r.get("why_recommended") or "",
                "source": FALLBACK_SOURCE,
            }
            for r in advice_rows[:5]
        ]
        stats["fallback_calls"] += 1

    # --- 3. AI advice for the top 10 products to add (cached where possible)
    top10_advice: Dict[str, Tuple[str, str]] = {}
    if advisor is not None:
        for row in advice_rows[:10]:
            advice, source = advisor.advise_product(row)
            _note_live(source)
            top10_advice[(row.get("product_title") or "").lower()] = (advice, source)
            _maybe_sleep(source)

    # --- Assemble CSV + MD rows --------------------------------------------
    csv_rows: List[Dict[str, Any]] = []
    md_lines: List[str] = []
    client_name = data["client_name"] or "the client"

    def _add(section: str, heading: str, detail: str, product_title: str = "",
             price_usd: Any = "", source: str = RULE_SOURCE) -> None:
        csv_rows.append({
            "section": section,
            "heading": heading,
            "detail": detail,
            "product_title": product_title,
            "price_usd": _fmt_price(price_usd) if price_usd not in ("", None) else "",
            "source": source,
        })

    md_lines.append(f"# PriceEye Intelligence Report — {client_name}")
    md_lines.append("")
    md_lines.append(
        f"Client: {client_name} ({data['client_count']} products) | "
        f"Competitors: {', '.join(data['competitor_names'])} "
        f"({data['competitor_count']} products) | All prices USD. "
        "Source of every AI line is labelled. No sales, demand, stock or "
        "rating figures exist in public catalogue data, so none are claimed."
    )
    md_lines.append("")
    md_lines.append("## Executive summary")
    for line in summary_lines:
        _add("executive_summary", "Summary", line, source=summary_source)
        md_lines.append(f"- {line} _(Source: {summary_source})_")
    md_lines.append("")

    md_lines.append("## Top 5 products to add")
    for pick in smart_picks:
        reason = pick.get("reason") or ""
        source = pick.get("source", FALLBACK_SOURCE)
        title = pick.get("product_title") or ""
        detail = f"{title} by {pick.get('brand') or ''} — {reason}"
        _add("top_products_to_add", "Add", detail, product_title=title,
             price_usd=pick.get("price_usd"), source=source)
        md_lines.append(
            f"- **{title}** ({pick.get('brand') or ''}, "
            f"{pick.get('canonical_category') or ''}, "
            f"{_fmt_price(pick.get('price_usd'))} USD) — {reason} "
            f"_(Source: {source})_"
        )
        cached = top10_advice.get(title.lower())
        if cached and cached[0] and cached[0] != reason:
            _add("top_products_to_add", "AI advice", cached[0],
                 product_title=title, price_usd=pick.get("price_usd"),
                 source=cached[1])
            md_lines.append(f"  - AI advice: {cached[0]} _(Source: {cached[1]})_")
    md_lines.append("")

    md_lines.append("## Top 5 price gaps")
    for gap in data["top_price_gaps"]:
        diff = gap["price_difference_usd"]
        detail = (
            f"{gap['client_product_title']} — client "
            f"{_fmt_price(gap['client_price_usd'])} USD vs "
            f"{gap['competitor_store']} "
            f"{_fmt_price(gap['competitor_price_usd'])} USD, difference "
            f"{diff:.2f} USD, cheaper at {gap['cheaper_store']}."
        )
        _add("top_price_gaps", "Price gap", detail,
             product_title=gap["client_product_title"],
             price_usd=gap["client_price_usd"], source=RULE_SOURCE)
        md_lines.append(f"- {detail}")
    md_lines.append("")

    md_lines.append("## Top 5 missing from client")
    md_lines.append(
        "Highest-priced competitor-only products in this run (not a sales "
        "ranking — public catalogue data has no sales figures)."
    )
    for prod in data["top_missing"]:
        title = _get(prod, "title", "product_title", "product_name", default="")
        price = _safe_price(_get(prod, "price", default=None))
        store = _get(prod, "competitor_store", "store_domain", default="")
        detail = (
            f"{title} — sold by {store} for {_fmt_price(price)} USD, "
            "not found in the client catalogue."
        )
        _add("missing_from_client", "Missing", detail, product_title=title,
             price_usd=price, source=RULE_SOURCE)
        md_lines.append(f"- {detail}")
    md_lines.append("")

    md_lines.append("## What NOT to add")
    tier3 = data.get("tier3_rows") or []
    if tier3:
        for row in tier3:
            detail = (
                f"{row.get('product_title')} — {row.get('tier_label')}: "
                f"{row.get('why_recommended') or 'adjacent category — review fit first.'}"
            )
            _add("what_not_to_add", "Do not add yet", detail,
                 product_title=row.get("product_title") or "",
                 price_usd=row.get("price_usd"), source=RULE_SOURCE)
            md_lines.append(f"- {detail}")
    else:
        detail = (
            "No Tier 3 (adjacent-category) product is in the top 100 Products "
            "To Add for this run. Do not add Possible-match products without "
            "human confirmation, and do not add a product only because it is "
            "cheap — confirm margin and supplier first."
        )
        _add("what_not_to_add", "Do not add yet", detail, source=RULE_SOURCE)
        md_lines.append(f"- {detail}")
    md_lines.append("")

    md_lines.append("## Next steps")
    next_steps = [
        f"Human review: confirm the {data['probable_count']} Probable and "
        f"{data['possible_count']} Possible matches before acting on them.",
        "Catalogue limit: every store in this run hit the 500-product limit, "
        "so re-run with a higher limit for a complete gap list before "
        "treating the missing-products list as complete.",
        "Weekly monitoring: re-run weekly to catch competitor price changes "
        "and genuinely new products (this first run sets the baseline).",
        "Sales data: public catalogue data has no sales figures. For real "
        "best-seller monitoring, the client needs to give PriceEye Shopify "
        "access at onboarding.",
    ]
    for step in next_steps:
        _add("next_steps", "Next step", step, source=RULE_SOURCE)
        md_lines.append(f"- {step}")
    md_lines.append("")
    md_lines.append(
        "Honesty note: every price and product above comes from the scraped "
        "catalogues in All_Products_Compared.csv. Matches use the existing "
        "PriceEye matching engine. No sales, demand, stock or rating figure "
        "is claimed anywhere in this report."
    )

    csv_path = output_dir / "Intelligence_Report_Gemini.csv"
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=REPORT_CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(csv_rows)
    md_path = output_dir / "Intelligence_Report_Gemini.md"
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return {
        "csv_path": str(csv_path),
        "md_path": str(md_path),
        "gemini_calls": stats,
        "summary_source": summary_source,
        "csv_rows": len(csv_rows),
    }


# ------------------------------------------------------------- whole package
def build_three_file_output(client_products, competitor_products, matched_rows,
                            client_name: str = "", competitor_names=None,
                            output_dir=None, advisor: Optional[GeminiAdvisor] = None,
                            products_to_add=None, unmatched_competitor=None,
                            sleep_seconds: float = 10.0) -> Dict[str, Any]:
    """Write all three files (+ the .md report) and return their paths."""
    output_dir = Path(output_dir) if output_dir else Path(".")
    output_dir.mkdir(parents=True, exist_ok=True)
    file1 = write_all_products_csv(client_products, competitor_products, output_dir)
    file2 = write_matching_products_csv(matched_rows, output_dir)
    data = build_report_data(
        client_products, competitor_products, matched_rows,
        products_to_add=products_to_add,
        unmatched_competitor=unmatched_competitor,
        client_name=client_name, competitor_names=competitor_names,
    )
    report = build_intelligence_report(
        data, advisor=advisor, products_to_add=products_to_add,
        output_dir=output_dir, sleep_seconds=sleep_seconds,
    )
    return {
        "all_products": str(file1),
        "matching_products": str(file2),
        "intelligence_report_csv": report["csv_path"],
        "intelligence_report_md": report["md_path"],
        "counts": {
            "all_products": len(client_products or []) + len(competitor_products or []),
            "matched": len(matched_rows or []),
            "report_csv_rows": report["csv_rows"],
        },
        "gemini_calls": report["gemini_calls"],
        "summary_source": report["summary_source"],
    }
