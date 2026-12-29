"""Cluster / selective scan (PriceEye, 2026-11-26).

The client picks product types / clusters (canonical categories, e.g.
Footwear, Apparel) and/or a keyword, and the pipeline scans ONLY those
clusters with a per-cluster limit — instead of a full 500-product scan of
every catalogue. The report contains ONLY matching + nearly-matching
products (Exact / Probable / Possible matches plus near-matches), never a
full catalogue dump.

Honesty contract (same as the rest of PriceEye):
- Rows are real products with real prices from this run. No sales,
  revenue, demand or stock figures exist in public Shopify data, so none
  are claimed. "Smart add" is a proxy judgement from cross-competitor
  evidence + title/brand/category similarity, and every row says so.
- Near-matches are found by title similarity + same brand / same
  canonical category — they are "nearly matching", not proven identical
  products, and need human review before the client adds them.
- Recommendations are rule-based unless an AI advice string is attached
  by intelligence.ai_advisor (labelled "AI (Gemini)"); the rule-based
  reason is always kept alongside it.
"""
import re
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

from intelligence.matching_engine import (
    CATEGORY_DOMAIN_KEYWORDS,
    ProductMatchingEngine,
)
from intelligence.price_comparison import PriceComparisonEngine

DEFAULT_PER_CLUSTER_LIMIT = 50
NEAR_MATCH_MIN_SIMILARITY = 0.50

# Display names the client can pick in the dashboard, mapped to the
# canonical domain keys used by ProductMatchingEngine.
CLUSTER_DISPLAY = {
    "footwear": "Footwear",
    "apparel": "Apparel",
    "accessories_bags": "Accessories & Bags",
    "cosmetics_beauty": "Beauty & Cosmetics",
    "electronics": "Electronics",
    "home_kitchen": "Home & Kitchen",
    "food_beverage": "Food & Beverage",
    "pets": "Pets",
    "equipment_gear": "Equipment & Gear",
}


def display_cluster(domain: str) -> str:
    return CLUSTER_DISPLAY.get(domain or "", (domain or "uncategorized").replace("_", " ").title())


def _domain_from_tokens(tokens: set) -> str:
    """Fallback domain lookup using hyphen-normalised keywords (the
    matcher's own keyword table contains entries like "t-shirts" that
    never match after normalize_text turns them into "tshirt")."""
    for domain, keywords in CATEGORY_DOMAIN_KEYWORDS.items():
        norm_kws = {
            ProductMatchingEngine.normalize_text(k) for k in keywords
        }
        if tokens & norm_kws:
            return domain
    return ""


def normalize_cluster_name(name: Optional[str]) -> str:
    """Accept a display name, a raw store label or a domain key and return
    the canonical domain key (or '' when it maps to nothing known)."""
    if not name:
        return ""
    raw = str(name).strip().lower()
    # Direct domain key.
    if raw in CLUSTER_DISPLAY:
        return raw
    # Display name, e.g. "Accessories & Bags".
    for domain, display in CLUSTER_DISPLAY.items():
        if raw == display.lower():
            return domain
    # Raw store label, e.g. "Low Top Sneakers", "FOOTWEAR", "T-Shirts".
    domain = ProductMatchingEngine.normalize_category_domain(name)
    if domain:
        return domain
    # Keyword-style input, e.g. "shoes", "t-shirts", "hoodies".
    norm = ProductMatchingEngine.normalize_text(name)
    tokens = set(norm.split())
    return _domain_from_tokens(tokens)


def canonical_domain_of(product: Dict[str, Any]) -> str:
    dom = ProductMatchingEngine.normalize_category_domain(
        product.get("product_type") or product.get("category") or ""
    )
    if dom:
        return dom
    tokens = set(
        ProductMatchingEngine.normalize_text(
            product.get("product_type") or product.get("category") or ""
        ).split()
    )
    dom = _domain_from_tokens(tokens)
    if dom:
        return dom
    return (
        ProductMatchingEngine.normalize_text(
            product.get("product_type") or product.get("category") or ""
        )
        or "uncategorized"
    )


def list_available_clusters(client_products, competitor_products) -> List[Dict[str, Any]]:
    """Clusters actually present in this run, with per-store counts."""
    counts: Dict[str, Dict[str, int]] = {}
    for p in client_products or []:
        dom = canonical_domain_of(p)
        counts.setdefault(dom, {"client_count": 0, "competitor_count": 0})
        counts[dom]["client_count"] += 1
    for p in competitor_products or []:
        dom = canonical_domain_of(p)
        counts.setdefault(dom, {"client_count": 0, "competitor_count": 0})
        counts[dom]["competitor_count"] += 1
    rows = [
        {
            "cluster": dom,
            "display": display_cluster(dom),
            "client_count": c["client_count"],
            "competitor_count": c["competitor_count"],
        }
        for dom, c in sorted(counts.items(), key=lambda kv: (-kv[1]["competitor_count"], kv[0]))
    ]
    return rows


def _keyword_tokens(keyword: Optional[str]) -> List[str]:
    if not keyword:
        return []
    norm = ProductMatchingEngine.normalize_text(keyword)
    return [t for t in norm.split() if len(t) >= 2]


def _matches_keyword(product: Dict[str, Any], tokens: List[str]) -> bool:
    if not tokens:
        return True
    hay = ProductMatchingEngine.normalize_text(
        " ".join([
            str(product.get("title") or ""),
            str(product.get("vendor") or ""),
            str(product.get("product_type") or ""),
        ])
    )
    return any(tok in hay for tok in tokens)


def filter_products_by_clusters(
    products,
    clusters,
    keyword: Optional[str] = None,
    per_cluster_limit: int = DEFAULT_PER_CLUSTER_LIMIT,
) -> List[Dict[str, Any]]:
    """Keep only products in the selected clusters (and matching the
    keyword, if given), capped per cluster so a scan stays small."""
    wanted = {normalize_cluster_name(c) for c in (clusters or [])}
    wanted.discard("")
    tokens = _keyword_tokens(keyword)
    per_cluster: Dict[str, int] = {}
    kept: List[Dict[str, Any]] = []
    for p in products or []:
        dom = canonical_domain_of(p)
        if wanted and dom not in wanted:
            continue
        if not _matches_keyword(p, tokens):
            continue
        if per_cluster.get(dom, 0) >= per_cluster_limit:
            continue
        per_cluster[dom] = per_cluster.get(dom, 0) + 1
        kept.append(p)
    return kept


def _title_similarity(a: str, b: str) -> float:
    na = ProductMatchingEngine.normalize_text(a)
    nb = ProductMatchingEngine.normalize_text(b)
    if not na or not nb:
        return 0.0
    return SequenceMatcher(None, na, nb).ratio()


def _token_overlap(a: str, b: str) -> float:
    ta = {t for t in ProductMatchingEngine.normalize_text(a).split() if len(t) >= 3}
    tb = {t for t in ProductMatchingEngine.normalize_text(b).split() if len(t) >= 3}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(len(ta), len(tb))


def find_near_matches(
    unmatched_competitor,
    client_products,
    min_similarity: float = NEAR_MATCH_MIN_SIMILARITY,
) -> List[Dict[str, Any]]:
    """Competitor-only products that are NEARLY the same as a client
    product: high title similarity, or same brand + same canonical
    category + strong token overlap. These are candidates, not matches —
    a human must confirm before adding."""
    near: List[Dict[str, Any]] = []
    client_list = list(client_products or [])
    for comp in unmatched_competitor or []:
        comp_title = comp.get("title") or comp.get("product_title") or ""
        comp_brand = ProductMatchingEngine.normalize_brand(
            comp.get("vendor") or ""
        )
        comp_dom = canonical_domain_of(comp)
        best = None
        for cli in client_list:
            cli_title = cli.get("title") or ""
            sim = _title_similarity(comp_title, cli_title)
            overlap = _token_overlap(comp_title, cli_title)
            same_brand = bool(comp_brand) and comp_brand == ProductMatchingEngine.normalize_brand(
                cli.get("vendor") or ""
            )
            same_domain = bool(comp_dom) and comp_dom == canonical_domain_of(cli)
            score = max(sim, overlap if (same_brand or same_domain) else 0.0)
            if score >= min_similarity:
                if best is None or score > best["similarity"]:
                    best = {
                        "similarity": round(score, 2),
                        "client_product": cli,
                        "same_brand": same_brand,
                        "same_domain": same_domain,
                        "title_similarity": round(sim, 2),
                        "token_overlap": round(overlap, 2),
                    }
        if best is None:
            continue
        cli = best["client_product"]
        if best["same_brand"] and best["same_domain"]:
            reason = (
                f"Same brand ({comp_brand}) and same category ({display_cluster(comp_dom)}) "
                f"as client product '{cli.get('title')}', title similarity {best['similarity']:.2f} — "
                "nearly the same product, confirm model/variant before adding."
            )
        elif best["same_brand"]:
            reason = (
                f"Same brand ({comp_brand}) as client product '{cli.get('title')}', "
                f"title similarity {best['similarity']:.2f} — nearly matching, check the model/variant."
            )
        else:
            reason = (
                f"Title similarity {best['similarity']:.2f} to client product '{cli.get('title')}' "
                f"in the same category ({display_cluster(comp_dom)}) — nearly matching, "
                "confirm it is not a different model/colour."
            )
        near.append(
            {
                "competitor_product": comp,
                "client_product": cli,
                "similarity": best["similarity"],
                "similarity_reason": reason,
            }
        )
    near.sort(key=lambda r: (-r["similarity"], (r["competitor_product"].get("title") or "").lower()))
    return near


def _safe_price(value: Any) -> Optional[float]:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    if price != price or price <= 0:
        return None
    return round(price, 2)


def recommend(row: Dict[str, Any]) -> Tuple[str, str]:
    """Rule-based Add / Watch / Skip + reason. AI advice (when present)
    is an extra column, never a replacement for this reason."""
    row_type = row.get("row_type")
    if row_type == "Matched":
        comp_price = row.get("competitor_price")
        cli_price = row.get("client_price")
        if comp_price is not None and cli_price is not None:
            if comp_price < cli_price:
                return (
                    "Watch",
                    f"Already in your catalogue; competitor is cheaper by ${cli_price - comp_price:.2f} — review your price, do not re-add.",
                )
            if comp_price > cli_price:
                return (
                    "Keep",
                    f"Already in your catalogue and you are cheaper by ${comp_price - cli_price:.2f} — no action needed.",
                )
            return ("Keep", "Already in your catalogue at the same price — no action needed.")
        return ("Watch", "Already in your catalogue; price comparison was not possible — check manually.")
    # Near-match (competitor-only, nearly the same as a client product).
    sim = row.get("similarity") or 0.0
    if row.get("same_brand") and row.get("same_domain") and sim >= 0.70:
        return (
            "Add",
            f"Same brand and category as a product you already sell, similarity {sim:.2f} — "
            "strong candidate to add; confirm model/variant and margin first. Proxy signal only, no sales data.",
        )
    if sim >= 0.70:
        return (
            "Add",
            f"Very close to a product you already sell (similarity {sim:.2f}) — candidate to add; "
            "confirm it is really missing from your catalogue and check margin. Proxy signal only.",
        )
    if sim >= 0.60:
        return (
            "Watch",
            f"Nearly matching (similarity {sim:.2f}) but not close enough to add blindly — "
            "watch it, check the exact model/variant and price before deciding.",
        )
    return (
        "Skip",
        f"Only loosely similar (similarity {sim:.2f}) — probably a different product; skip unless the client asks for it.",
    )


def build_cluster_scan(
    client_products,
    competitor_products,
    clusters,
    keyword: Optional[str] = None,
    per_cluster_limit: int = DEFAULT_PER_CLUSTER_LIMIT,
    ai_advise=None,
) -> Dict[str, Any]:
    """Run a selective cluster scan and return matching + near-matching
    rows only. `ai_advise` is an optional callable taking a row dict and
    returning (advice_text, source_label) — see intelligence.ai_advisor."""
    selected = [normalize_cluster_name(c) for c in (clusters or [])]
    selected = [c for c in selected if c]
    filtered_client = filter_products_by_clusters(
        client_products, selected, keyword=keyword, per_cluster_limit=per_cluster_limit
    )
    filtered_comp = filter_products_by_clusters(
        competitor_products, selected, keyword=keyword, per_cluster_limit=per_cluster_limit
    )

    matcher = ProductMatchingEngine()
    matches, unmatched_client, unmatched_comp = matcher.match_catalogs(
        filtered_client, filtered_comp
    )
    price_rows, _price_summary = PriceComparisonEngine.compare_all(
        matches, include_possible=True
    )
    price_by_match = {}
    for pr in price_rows:
        key = (pr.get("client_product_title"), pr.get("competitor_product_title"))
        price_by_match[key] = pr

    rows: List[Dict[str, Any]] = []
    for m in matches:
        cli = m.get("client_product") or {}
        comp = m.get("competitor_product") or {}
        pr = price_by_match.get(
            (m.get("client_title"), m.get("competitor_title")), {}
        )
        cli_price = _safe_price(m.get("client_price"))
        comp_price = _safe_price(m.get("competitor_price"))
        gap = (
            round(comp_price - cli_price, 2)
            if cli_price is not None and comp_price is not None
            else None
        )
        row = {
            "row_type": "Matched",
            "classification": m.get("classification"),
            "similarity": m.get("confidence"),
            "same_brand": ProductMatchingEngine.normalize_brand(cli.get("vendor") or "")
            == ProductMatchingEngine.normalize_brand(comp.get("vendor") or "")
            and bool(cli.get("vendor")),
            "same_domain": canonical_domain_of(cli) == canonical_domain_of(comp),
            "client_title": m.get("client_title"),
            "competitor_title": m.get("competitor_title"),
            "brand": comp.get("vendor") or cli.get("vendor") or "",
            "canonical_category": display_cluster(canonical_domain_of(comp)),
            "client_price": cli_price,
            "competitor_price": comp_price,
            "price_gap_usd": gap,
            "currency": (m.get("currency") or comp.get("currency") or cli.get("currency") or "USD"),
            "competitor_store": m.get("competitor_store_domain"),
            "product_url": comp.get("product_url") or "",
            "similarity_reason": m.get("evidence") or "",
        }
        rec, reason = recommend(row)
        row["recommendation"] = rec
        row["recommendation_reason"] = reason
        rows.append(row)

    # Near-matches: competitor-only products in these clusters that are
    # nearly the same as something the client sells.
    near = find_near_matches(unmatched_comp, filtered_client)
    for n in near:
        comp = n["competitor_product"]
        cli = n["client_product"]
        comp_price = _safe_price(comp.get("price"))
        cli_price = _safe_price(cli.get("price"))
        gap = (
            round(comp_price - cli_price, 2)
            if comp_price is not None and cli_price is not None
            else None
        )
        row = {
            "row_type": "Near-match",
            "classification": "Near-match (not a confirmed match)",
            "similarity": n["similarity"],
            "same_brand": n["similarity_reason"].startswith("Same brand"),
            "same_domain": canonical_domain_of(comp) == canonical_domain_of(cli),
            "client_title": cli.get("title"),
            "competitor_title": comp.get("title"),
            "brand": comp.get("vendor") or "",
            "canonical_category": display_cluster(canonical_domain_of(comp)),
            "client_price": cli_price,
            "competitor_price": comp_price,
            "price_gap_usd": gap,
            "currency": comp.get("currency") or cli.get("currency") or "USD",
            "competitor_store": comp.get("store_domain"),
            "product_url": comp.get("product_url") or "",
            "similarity_reason": n["similarity_reason"],
        }
        # same_brand flag from the structured near-match data, not the text.
        row["same_brand"] = bool(
            ProductMatchingEngine.normalize_brand(comp.get("vendor") or "")
            and ProductMatchingEngine.normalize_brand(comp.get("vendor") or "")
            == ProductMatchingEngine.normalize_brand(cli.get("vendor") or "")
        )
        rec, reason = recommend(row)
        row["recommendation"] = rec
        row["recommendation_reason"] = reason
        rows.append(row)

    # AI advice (optional, top rows only to control cost — caller decides
    # how many; here we advise every row only when a callable is given,
    # and the demo script limits it to the first 20 rows).
    if ai_advise is not None:
        for row in rows:
            try:
                advice, source = ai_advise(row)
            except Exception:
                advice, source = (
                    "AI advice unavailable — see the rule-based recommendation.",
                    "rule-based, AI unavailable",
                )
            row["ai_advice"] = advice or ""
            row["ai_advice_source"] = source or "rule-based, AI unavailable"
    else:
        for row in rows:
            row["ai_advice"] = ""
            row["ai_advice_source"] = "not requested"

    # Matched first (by classification strength), then near-matches by similarity.
    rank = {"Exact Match": 3, "Probable Match": 2, "Possible Match": 1}
    rows.sort(
        key=lambda r: (
            0 if r["row_type"] == "Matched" else 1,
            -rank.get(r["classification"], 0),
            -(r.get("similarity") or 0),
            (r.get("competitor_title") or "").lower(),
        )
    )

    summary = {
        "clusters": [display_cluster(c) for c in selected] or ["(all clusters)"],
        "keyword": keyword or "",
        "per_cluster_limit": per_cluster_limit,
        "client_products_scanned": len(filtered_client),
        "competitor_products_scanned": len(filtered_comp),
        "matched_rows": sum(1 for r in rows if r["row_type"] == "Matched"),
        "near_match_rows": sum(1 for r in rows if r["row_type"] == "Near-match"),
        "total_rows": len(rows),
        "add_count": sum(1 for r in rows if r["recommendation"] == "Add"),
        "watch_count": sum(1 for r in rows if r["recommendation"] == "Watch"),
        "keep_count": sum(1 for r in rows if r["recommendation"] == "Keep"),
        "skip_count": sum(1 for r in rows if r["recommendation"] == "Skip"),
        "note": (
            "Only matching + nearly-matching products are listed — no full catalogue dump. "
            "Near-matches are similarity candidates, not confirmed matches; confirm before adding. "
            "No sales/demand data exists in public Shopify data."
        ),
    }
    return {"rows": rows, "summary": summary}


def search_specialised(keyword: str, competitor_products, limit: int = 10) -> List[Dict[str, Any]]:
    """Help the client search for specialised / nearly-matching products:
    rank competitor products by keyword token overlap + title similarity,
    with a similarity note per result. Purely rule-based and deterministic."""
    tokens = _keyword_tokens(keyword)
    if not tokens:
        return []
    scored = []
    for p in competitor_products or []:
        title = p.get("title") or ""
        hay = ProductMatchingEngine.normalize_text(
            " ".join([title, str(p.get("vendor") or ""), str(p.get("product_type") or "")])
        )
        overlap = len([t for t in tokens if t in hay]) / len(tokens)
        sim = max(
            _title_similarity(keyword, title),
            _token_overlap(keyword, title),
        )
        score = round(0.6 * overlap + 0.4 * sim, 2)
        if score <= 0:
            continue
        scored.append(
            {
                "product_title": title,
                "brand": p.get("vendor") or "",
                "canonical_category": display_cluster(canonical_domain_of(p)),
                "price_usd": _safe_price(p.get("price")),
                "currency": p.get("currency") or "USD",
                "competitor_store": p.get("store_domain"),
                "product_url": p.get("product_url") or "",
                "score": score,
                "similarity_note": (
                    f"Keyword match {overlap:.0%} + title similarity {sim:.2f} "
                    f"for '{keyword}' — {'strong' if score >= 0.7 else 'partial' if score >= 0.4 else 'weak'} "
                    "specialised match. Confirm the exact product before adding."
                ),
            }
        )
    scored.sort(key=lambda r: (-r["score"], (r["product_title"] or "").lower()))
    return scored[:limit]


# ----------------------------------------------------------------------
# Workbook export (Cluster Scan report, matching + near-matching only)
# ----------------------------------------------------------------------
def export_cluster_scan_workbook(scan: Dict[str, Any], output_dir, filename: str = "Cluster_Scan_Report.xlsx") -> str:
    """Write the cluster scan report. Only matching + near-matching rows."""
    import openpyxl
    from openpyxl.styles import Font
    from pathlib import Path

    rows = scan["rows"]
    summary = scan["summary"]
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Cluster Scan"
    ws["A1"] = "PriceEye — Cluster Scan Report (Matching + Nearly-Matching Only)"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = (
        f"Clusters: {', '.join(summary['clusters'])}"
        + (f" | Keyword: {summary['keyword']}" if summary["keyword"] else "")
        + f" | Per-cluster limit: {summary['per_cluster_limit']} | "
        f"Scanned: {summary['client_products_scanned']} client + "
        f"{summary['competitor_products_scanned']} competitor products | "
        f"Rows: {summary['total_rows']} ({summary['matched_rows']} matched, "
        f"{summary['near_match_rows']} near-matches) | "
        f"Add {summary['add_count']} / Watch {summary['watch_count']} / "
        f"Keep {summary['keep_count']} / Skip {summary['skip_count']}"
    )
    ws["A3"] = summary["note"]
    ws["A4"] = (
        "AI advice is grounded in the real product title, brand, price and category "
        "shown in the row. No sales figures exist in public Shopify data, so no AI "
        "advice here claims sales, demand or revenue."
    )
    headers = [
        ("row_type", "Type"),
        ("classification", "Classification"),
        ("similarity", "Similarity / Confidence"),
        ("client_title", "Client Product"),
        ("competitor_title", "Competitor Product"),
        ("brand", "Brand"),
        ("canonical_category", "Category"),
        ("competitor_store", "Competitor Store"),
        ("client_price", "Client Price (USD)"),
        ("competitor_price", "Competitor Price (USD)"),
        ("price_gap_usd", "Price Gap (USD)"),
        ("currency", "Currency"),
        ("recommendation", "Recommendation"),
        ("recommendation_reason", "Why (Rule-Based)"),
        ("ai_advice", "AI Advice (Gemini)"),
        ("ai_advice_source", "AI Advice Source"),
        ("similarity_reason", "Similarity / Match Evidence"),
        ("product_url", "Competitor Product URL"),
    ]
    for col_idx, (_, label) in enumerate(headers, start=1):
        cell = ws.cell(row=6, column=col_idx, value=label)
        cell.font = Font(bold=True)
    for r_idx, row in enumerate(rows, start=7):
        for col_idx, (key, _) in enumerate(headers, start=1):
            ws.cell(row=r_idx, column=col_idx, value=row.get(key))
    for col in ws.columns:
        width = max((len(str(c.value)) for c in col if c.value is not None), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max(width, 12), 60)
    ws.freeze_panes = "A7"
    path = out / filename
    wb.save(path)
    return str(path)
