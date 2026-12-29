from datetime import datetime, timezone
import logging
from typing import Any, Callable, Dict, List, Optional

from intelligence.catalog_gap import CatalogGapAnalyzer
from intelligence.matching_engine import ProductMatchingEngine
from intelligence.models import DataQualityReport, IntelligenceResult, StoreJobResult
from intelligence.price_comparison import PriceComparisonEngine
from intelligence.products_to_add import (
    build_monitoring_dashboard,
    build_products_to_add,
)
from intelligence.quality_engine import DataQualityEngine
from intelligence.standardizer import DataStandardizer

logger = logging.getLogger(__name__)


def coverage_phrase(store_result, qr) -> str:
    """Client-facing coverage wording (2026-12-10 fix).

    Completion % vs the requested cap misleads when the whole catalogue is
    smaller than the cap (Cocokind: 84/84 extracted but "16.8% completion").
    Say full-catalogue when extraction finished below the cap without
    failures; reserve % wording for genuinely incomplete extraction.
    """
    extracted = qr.products_extracted
    limit = qr.requested_limit or 0
    failed = (store_result.stats or {}).get("failed", 0) if store_result else 0
    if limit and extracted >= limit:
        return f"{extracted} products extracted (hit the {limit}-product cap; catalogue may be truncated)"
    if store_result is not None and store_result.status in ("completed", "partial") and not failed and not store_result.error_message:
        return f"full discovered catalogue extracted ({extracted} products, below the {limit}-product cap; not truncated)"
    return f"{extracted}/{limit} extracted ({qr.extraction_completion_pct:.1f}% of requested limit)"


class IntelligenceEngine:
    """
    Turns validated client and competitor catalogs into traceable, evidence-based
    multi-store intelligence without fabricating sales, demand, or revenue claims.
    """

    def __init__(
        self,
        matcher: Optional[ProductMatchingEngine] = None,
    ):
        self.matcher = matcher or ProductMatchingEngine()

    def analyze(
        self,
        store_results: List[StoreJobResult],
        on_stage: Optional[Callable[[str, int], None]] = None,
    ) -> IntelligenceResult:
        if not store_results:
            raise ValueError("At least one store result is required for analysis.")

        client_results = [r for r in store_results if r.store_role == "client"]
        if not client_results:
            raise ValueError("A client store result is required for analysis.")

        client_store = client_results[0]
        competitor_stores = [r for r in store_results if r.store_role == "competitor"]

        # 1. Standardization & Per-Store Data Quality
        if on_stage:
            on_stage("Standardizing records and computing data quality...", 25)

        quality_reports: Dict[str, DataQualityReport] = {}
        std_client_unique, client_dupes = DataStandardizer.standardize_store_products(
            client_store
        )
        client_classified, client_qr = DataQualityEngine.evaluate_store(
            client_store, std_client_unique, client_dupes
        )
        quality_reports[client_store.store_id] = client_qr

        competitor_classified_all: List[Dict[str, Any]] = []
        competitor_by_store_classified: Dict[str, List[Dict[str, Any]]] = {}

        for comp_res in competitor_stores:
            std_comp_unique, comp_dupes = DataStandardizer.standardize_store_products(
                comp_res
            )
            comp_classified, comp_qr = DataQualityEngine.evaluate_store(
                comp_res, std_comp_unique, comp_dupes
            )
            quality_reports[comp_res.store_id] = comp_qr
            competitor_by_store_classified[comp_res.store_id] = comp_classified
            competitor_classified_all.extend(comp_classified)

        # 2. Cross-Store Product Matching
        if on_stage:
            on_stage("Matching products across client and competitor catalogs...", 55)

        matches, unmatched_client, unmatched_competitor = self.matcher.match_catalogs(
            client_classified, competitor_classified_all
        )

        # 3. Price Comparison (reliable Exact + Probable matches)
        if on_stage:
            on_stage("Comparing comparable product prices...", 75)

        price_comparisons, price_summary = PriceComparisonEngine.compare_all(
            matches, include_possible=False
        )

        # 4. Catalog Gap & Opportunity Classification
        if on_stage:
            on_stage("Analyzing catalog, opportunity, and category gaps...", 88)

        examined_comp_domains = [c.store_domain for c in competitor_stores]
        competitor_only_gaps = CatalogGapAnalyzer.build_potential_gaps(
            unmatched_competitor, client_products=client_classified
        )
        review_opportunities = CatalogGapAnalyzer.build_review_opportunities(
            competitor_only_gaps
        )
        client_only = CatalogGapAnalyzer.build_client_only_products(
            unmatched_client, examined_comp_domains
        )
        category_diffs, category_summary = CatalogGapAnalyzer.summarize_categories(
            client_classified, competitor_classified_all
        )

        # 5. Store-Level Comparison & Competitor-Wise Summaries
        store_comparisons: List[Dict[str, Any]] = []
        competitor_summaries: List[Dict[str, Any]] = []

        reliable_matched_comp_keys = {
            (m["competitor_store_id"], m.get("competitor_product_id") or m.get("competitor_url"))
            for m in matches
            if m["classification"] in (ProductMatchingEngine.EXACT, ProductMatchingEngine.PROBABLE)
        }
        reliable_matched_client_keys = {
            (m.get("client_product_id") or m.get("client_url"))
            for m in matches
            if m["classification"] in (ProductMatchingEngine.EXACT, ProductMatchingEngine.PROBABLE)
        }

        for s_res in [client_store] + competitor_stores:
            qr = quality_reports[s_res.store_id]
            s_prods = (
                client_classified
                if s_res.store_id == client_store.store_id
                else competitor_by_store_classified.get(s_res.store_id, [])
            )
            cats = sorted({p["product_type"] for p in s_prods if p.get("product_type")})
            if s_res.store_role == "client":
                matched_cnt = sum(
                    1
                    for p in s_prods
                    if (p.get("product_id") or p.get("product_url")) in reliable_matched_client_keys
                )
            else:
                matched_cnt = sum(
                    1
                    for p in s_prods
                    if (s_res.store_id, p.get("product_id") or p.get("product_url"))
                    in reliable_matched_comp_keys
                )
            unmatched_cnt = max(0, len(s_prods) - matched_cnt)
            with_prices = len(s_prods) - qr.missing_prices
            with_images = len(s_prods) - qr.missing_images

            warn_notes = []
            if s_res.status != "completed":
                warn_notes.append(f"Extraction status: {s_res.status}")
            # P0 v3: hitting the requested limit means the catalogue may be
            # truncated — say so explicitly, never report 100% as complete.
            if s_res.requested_limit and qr.products_extracted >= s_res.requested_limit:
                warn_notes.append(
                    f"Catalogue truncated at limit ({s_res.requested_limit} products) — "
                    "increase the limit for full coverage; gap analysis may be incomplete."
                )
            if getattr(s_res, "currency_mismatch", False):
                warn_notes.append(
                    f"Currency mismatch: observed {getattr(s_res, 'currency', None)} "
                    "but the pinned currency for this report is USD; "
                    "prices from this store are not comparable."
                )
            if qr.missing_requested_records > 0 and not (
                s_res.status in ("completed", "partial")
                and not (s_res.stats or {}).get("failed", 0)
                and not s_res.error_message
            ):
                warn_notes.append(
                    f"Completion {qr.extraction_completion_pct:.1f}% ({qr.missing_requested_records} short of requested limit)"
                )
            if qr.missing_prices > 0:
                warn_notes.append(f"{qr.missing_prices} missing price(s)")
            if qr.missing_currencies > 0:
                warn_notes.append(f"{qr.missing_currencies} missing currency")
            if qr.invalid_records > 0:
                warn_notes.append(f"{qr.invalid_records} invalid record(s)")

            row_summary = {
                "store_id": s_res.store_id,
                "store_name": s_res.store_name,
                "store_domain": s_res.store_domain,
                "store_url": s_res.store_url,
                "store_role": s_res.store_role,
                "requested_limit": s_res.requested_limit,
                "products_extracted": qr.products_extracted,
                "missing_requested_records": qr.missing_requested_records,
                "extraction_completion_pct": qr.extraction_completion_pct,
                "unique_products": qr.unique_products,
                "valid_usable_records": qr.valid_usable_records,
                "invalid_records": qr.invalid_records,
                "usable_valid_pct": qr.percentages.get("usable_valid_pct", 0.0),
                "products_with_prices": with_prices,
                "products_with_images": with_images,
                "categories_count": len(cats),
                "categories_sample": ", ".join(cats[:10]),
                "matched_products": matched_cnt,
                "unmatched_products": unmatched_cnt,
                "extraction_status": s_res.status,
                "platform_detected": s_res.platform_detected,
                "data_quality_warnings": "; ".join(warn_notes) if warn_notes else "None",
            }
            store_comparisons.append(row_summary)

            if s_res.store_role == "competitor":
                comp_matches = [
                    m for m in matches if m.get("competitor_store_id") == s_res.store_id
                ]
                comp_price_rows = [
                    pr
                    for pr in price_comparisons
                    if pr.get("competitor_store") == s_res.store_domain
                ]
                comp_gaps = [
                    g for g in competitor_only_gaps if g.get("competitor_store") == s_res.store_domain
                ]
                comp_opps = [
                    g for g in review_opportunities if g.get("competitor_store") == s_res.store_domain
                ]
                competitor_summaries.append(
                    {
                        "competitor_store_id": s_res.store_id,
                        "competitor_name": s_res.store_name,
                        "competitor_domain": s_res.store_domain,
                        "competitor_url": s_res.store_url,
                        "requested_limit": s_res.requested_limit,
                        "products_extracted": qr.products_extracted,
                        "missing_requested_records": qr.missing_requested_records,
                        "extraction_completion_pct": qr.extraction_completion_pct,
                        "unique_products": qr.unique_products,
                        "valid_usable_records": qr.valid_usable_records,
                        "invalid_records": qr.invalid_records,
                        "extraction_status": s_res.status,
                        "platform_detected": s_res.platform_detected,
                        "exact_matches": sum(
                            1 for m in comp_matches if m["classification"] == ProductMatchingEngine.EXACT
                        ),
                        "probable_matches": sum(
                            1 for m in comp_matches if m["classification"] == ProductMatchingEngine.PROBABLE
                        ),
                        "possible_matches": sum(
                            1 for m in comp_matches if m["classification"] == ProductMatchingEngine.POSSIBLE
                        ),
                        "comparable_prices": sum(
                            1
                            for pr in comp_price_rows
                            if pr["price_position"]
                            in (
                                PriceComparisonEngine.COMPETITOR_CHEAPER,
                                PriceComparisonEngine.CLIENT_CHEAPER,
                                PriceComparisonEngine.SAME_PRICE,
                            )
                        ),
                        "competitor_cheaper_count": sum(
                            1
                            for pr in comp_price_rows
                            if pr["price_position"] == PriceComparisonEngine.COMPETITOR_CHEAPER
                        ),
                        "client_cheaper_count": sum(
                            1
                            for pr in comp_price_rows
                            if pr["price_position"] == PriceComparisonEngine.CLIENT_CHEAPER
                        ),
                        "same_price_count": sum(
                            1
                            for pr in comp_price_rows
                            if pr["price_position"] == PriceComparisonEngine.SAME_PRICE
                        ),
                        "potential_catalog_gaps": len(comp_gaps),
                        "potential_opportunities_count": len(comp_opps),
                        "missing_prices": qr.missing_prices,
                        "missing_images": qr.missing_images,
                        "error_message": s_res.error_message or "",
                    }
                )

        # 6. Evidence-Based Findings & Review Warnings (zero fabricated claims)
        exact_cnt = sum(1 for m in matches if m["classification"] == ProductMatchingEngine.EXACT)
        probable_cnt = sum(1 for m in matches if m["classification"] == ProductMatchingEngine.PROBABLE)
        possible_cnt = sum(1 for m in matches if m["classification"] == ProductMatchingEngine.POSSIBLE)

        findings: List[str] = [
            f"Client store {client_store.store_domain}: {coverage_phrase(client_store, client_qr)}; {client_qr.unique_products} unique, "
            f"{client_qr.valid_usable_records} valid usable, {client_qr.incomplete_records + client_qr.invalid_records} incomplete/invalid "
            f"(status: {client_store.status})."
        ]

        if competitor_summaries:
            largest_comp = max(
                competitor_summaries, key=lambda c: c["unique_products"]
            )
            findings.append(
                f"Largest extracted competitor catalog in this run: {largest_comp['competitor_domain']} "
                f"with {largest_comp['unique_products']} unique product(s)."
            )

        findings.append(
            f"Cross-store matching identified {exact_cnt} Exact Match(es), {probable_cnt} Probable Match(es), "
            f"and {possible_cnt} Possible Match(es) requiring human review."
        )

        if price_summary["comparable_count"] > 0:
            findings.append(
                f"Across {price_summary['comparable_count']} comparable matched product pair(s) with identical currencies: "
                f"competitor displayed lower price on {price_summary['competitor_cheaper_count']}, "
                f"client displayed lower price on {price_summary['client_cheaper_count']}, "
                f"and prices matched on {price_summary['same_price_count']}."
            )
        else:
            findings.append(
                "No matched product pairs had comparable positive prices in matching currencies."
            )

        excluded_opps = len(competitor_only_gaps) - len(review_opportunities)
        findings.append(
            f"Catalog gap observation: {len(competitor_only_gaps)} competitor-only product(s) were unmatched in "
            f"{client_store.store_domain}, of which {len(review_opportunities)} qualify as Potential Catalog Opportunities "
            f"requiring review ({excluded_opps} excluded as gift cards, replacement parts, incomplete, or out-of-scope); "
            f"{len(client_only)} client-only product(s) had no reliable match across the examined competitor store(s)."
        )
        if category_summary.get("total_named_categories", 0) > 0:
            findings.append(
                f"Category coverage (canonical categories, not raw store labels): {category_summary['total_named_categories']} canonical "
                f"categories observed ({len(category_summary.get('competitor_only_categories', []))} competitor-only, "
                f"{len(category_summary.get('client_only_categories', []))} client-only). "
                "Differences here are category-label differences; they do not by themselves prove assortment gaps."
            )
        # P0 v3: currency consistency check across all stores in this report.
        _curr_by_store = {}
        for _sr in store_results:
            _seen = sorted({(p.get("currency") or "").upper() for p in (
                client_classified if _sr.store_id == client_store.store_id
                else competitor_by_store_classified.get(_sr.store_id, [])
            ) if p.get("currency")})
            _curr_by_store[_sr.store_domain] = _seen
        _all_curr = sorted({c for vals in _curr_by_store.values() for c in vals})
        if len(_all_curr) > 1:
            findings.append(
                f"CURRENCY MISMATCH: stores in this report use different currencies {_all_curr} "
                f"({_curr_by_store}); prices across those stores are NOT comparable and were excluded from price comparison."
            )
        elif _all_curr:
            findings.append(
                f"Currency check: all stores in this report use {_all_curr[0]} (pinned currency); prices are comparable."
            )
        # P0 v3: cap-truncation finding.
        _truncated = [
            s.store_domain for s in store_results
            if s.requested_limit and quality_reports[s.store_id].products_extracted >= s.requested_limit
        ]
        if _truncated:
            findings.append(
                "Catalogue truncated at limit: " + ", ".join(_truncated) +
                " each hit the requested product limit, so their catalogues may be incomplete — "
                "increase the limit for full coverage before treating gap lists as complete."
            )
        findings.append(
            "Scope note: Findings reflect publicly observed catalog pages and displayed prices only; "
            "they do not measure sales volume, revenue, demand, profit margins, or inventory levels."
        )

        review_warnings: List[str] = []
        # P0 v3: currency mismatch is a hard review warning.
        if len(_all_curr) > 1:
            review_warnings.append(
                f"CURRENCY MISMATCH across stores {_curr_by_store}: prices in different currencies are not comparable; "
                "fix the currency pin and re-run before client delivery."
            )
        for s_res in store_results:
            qr = quality_reports[s_res.store_id]
            # P0 v3: extracted == requested limit means truncated catalogue.
            if s_res.requested_limit and qr.products_extracted >= s_res.requested_limit:
                review_warnings.append(
                    f"Store {s_res.store_domain}: catalogue truncated at the requested limit of {s_res.requested_limit} products — "
                    "increase the limit for full coverage; gap analysis may be incomplete."
                )
            if s_res.status != "completed":
                # "partial" only from duplicate discoveries is not a warning
                # when the full discovered catalogue was extracted.
                if not (
                    s_res.status == "partial"
                    and not (s_res.stats or {}).get("failed", 0)
                    and not s_res.error_message
                    and qr.products_extracted < (qr.requested_limit or 10**9)
                ):
                    review_warnings.append(
                        f"Store {s_res.store_domain} finished with status '{s_res.status}' "
                        f"({coverage_phrase(s_res, qr)})"
                        + (f": {s_res.error_message}" if s_res.error_message else ".")
                    )
            elif qr.missing_requested_records > 0 and (
                (s_res.stats or {}).get("failed", 0) or s_res.error_message
            ):
                review_warnings.append(
                    f"Store {s_res.store_domain}: {coverage_phrase(s_res, qr)}."
                )
        if probable_cnt + possible_cnt > 0:
            review_warnings.append(
                f"{probable_cnt} Probable and {possible_cnt} Possible matches require human review before client delivery."
            )
        if price_summary["not_comparable_count"] > 0:
            review_warnings.append(
                f"{price_summary['not_comparable_count']} matched pair(s) were excluded from numeric price comparison "
                "due to currency differences, missing currency, or non-positive prices."
            )
        total_missing_prices = sum(qr.missing_prices for qr in quality_reports.values())
        if total_missing_prices > 0:
            review_warnings.append(
                f"{total_missing_prices} unique product(s) across analyzed stores are missing price data."
            )
        total_missing_images = sum(qr.missing_images for qr in quality_reports.values())
        if total_missing_images > 0:
            review_warnings.append(
                f"{total_missing_images} unique product(s) across analyzed stores are missing product images."
            )
        total_flagged_records = sum(
            qr.warning_records + qr.incomplete_records + qr.invalid_records + qr.unverified_records
            for qr in quality_reports.values()
        )
        if total_flagged_records > 0:
            review_warnings.append(
                f"{total_flagged_records} unique product(s) across analyzed stores have validation warnings or incomplete fields; inspect Validation Errors sheets."
            )

        catalog_summary = {
            "currency_mismatch": len(_all_curr) > 1,
            "currencies_by_store": _curr_by_store,
            "pinned_currency": "USD",
            "exact_matches": exact_cnt,
            "probable_matches": probable_cnt,
            "possible_matches": possible_cnt,
            "potential_catalog_gaps": len(competitor_only_gaps),
            "potential_opportunities_count": len(review_opportunities),
            "excluded_competitor_only_count": excluded_opps,
            "client_only_products": len(client_only),
            **category_summary,
        }

        if on_stage:
            on_stage("Analysis complete.", 95)

        # PriceEye features (2026-11-26): Products To Add (proxy ranking —
        # no sales data exists in public Shopify data) + monitoring dashboard.
        products_to_add = build_products_to_add(
            review_opportunities, client_classified, competitor_classified_all
        )
        monitoring_dashboard = build_monitoring_dashboard(
            price_summary, catalog_summary, price_comparisons,
            competitor_only_gaps, products_to_add,
        )

        return IntelligenceResult(
            generated_at=datetime.now(timezone.utc).isoformat(),
            client_store=client_store,
            competitor_stores=competitor_stores,
            standardized_client_products=client_classified,
            standardized_competitor_products=competitor_classified_all,
            quality_reports=quality_reports,
            matches=matches,
            price_comparisons=price_comparisons,
            potential_catalog_gaps=competitor_only_gaps,
            potential_opportunities=review_opportunities,
            client_only_products=client_only,
            unmatched_client_products=unmatched_client,
            unmatched_competitor_products=unmatched_competitor,
            category_differences=category_diffs,
            store_comparisons=store_comparisons,
            competitor_summaries=competitor_summaries,
            price_summary=price_summary,
            catalog_summary=catalog_summary,
            executive_findings=findings,
            review_warnings=review_warnings,
            products_to_add=products_to_add,
            monitoring_dashboard=monitoring_dashboard,
        )
