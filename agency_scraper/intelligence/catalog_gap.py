from collections import Counter
from typing import Any, Dict, List, Tuple


class CatalogGapAnalyzer:
    """
    Identifies potential catalog gaps (competitor items missing from client),
    client-only catalog items (within examined stores), and category-level differences.
    """

    UTILITY_TITLE_PATTERNS = (
        "gift card",
        "e-gift",
        "egift",
        "gift certificate",
        "shipping protection",
        "route package protection",
        "warranty",
        "replacement",
        "spare part",
        "repair kit",
        "donation",
        "sample pack",
        # 2026-12-10 Cocokind audit: junk that reached client-facing
        # opportunity / Products-To-Add lists (GWP, samples, merch, add-ons)
        "gwp",
        "gift with purchase",
        "free sample",
        "deluxe sample",
        "sample hero",
        "gift note",
        "package protection",
        "hair clip",
        "headband",
        "soap dish",
        "drying dish",
        "tube key",
        "travel bag",
        "dopp kit",
    )

    UTILITY_VENDORS = ("giftnote", "corso", "route", "seel", "redo")

    OPPORTUNITY_REVIEW = "Potential Catalog Opportunity (Review Required)"
    COMP_ONLY_UTILITY = "Competitor-Only (Gift Card / Utility / Replacement)"
    COMP_ONLY_INCOMPLETE = "Competitor-Only (Non-Comparable / Incomplete Data)"
    COMP_ONLY_OUT_OF_SCOPE = "Competitor-Only (Incompatible Category Scope)"

    @classmethod
    def _is_utility_or_gift_card(cls, prod: Dict[str, Any]) -> bool:
        title = (prod.get("title") or "").lower()
        cat = (prod.get("product_type") or "").lower()
        vendor = (prod.get("vendor") or "").lower()
        if vendor in cls.UTILITY_VENDORS:
            return True
        # Handle/URL can betray a sample/GWP even when the title is clean
        # (e.g. "Travel Slather..." at /products/slather-50ml-deluxe-sample).
        url = (prod.get("product_url") or "").lower()
        if any(tok in url for tok in ("deluxe-sample", "free-sample", "-sample", "gwp", "gift-with-purchase")):
            return True
        return any(pat in title or pat in cat for pat in cls.UTILITY_TITLE_PATTERNS)

    @classmethod
    def build_potential_gaps(
        cls,
        unmatched_competitor: List[Dict[str, Any]],
        client_products: List[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Return all competitor-only products (unmatched in client catalog) with
        explicit classification distinguishing vetted review opportunities from
        utility/incomplete/incompatible-scope products.
        """
        from intelligence.matching_engine import ProductMatchingEngine

        from intelligence.category_mapping import canonical_category

        client_categories = set()
        client_domains = set()
        for cp in client_products or []:
            cat = (cp.get("product_type") or "").strip()
            client_categories.add(canonical_category(cp.get("title"), cat))
            if cat:
                dom = ProductMatchingEngine.normalize_category_domain(cat)
                if dom:
                    client_domains.add(dom)

        gaps: List[Dict[str, Any]] = []
        for prod in unmatched_competitor:
            title = prod.get("title")
            price = prod.get("price")
            v_status = prod.get("validation_status") or ""
            cat = (prod.get("product_type") or "").strip()
            comp_dom = ProductMatchingEngine.normalize_category_domain(cat)

            if cls._is_utility_or_gift_card(prod):
                opp_class = cls.COMP_ONLY_UTILITY
                opp_note = (
                    "Excluded from product opportunities: utility, gift-card, warranty, or replacement SKU."
                )
            elif v_status in ("Invalid", "Incomplete") or price is None or (isinstance(price, (int, float)) and price <= 0):
                opp_class = cls.COMP_ONLY_INCOMPLETE
                opp_note = (
                    "Excluded from priority opportunities: missing/non-positive price or incomplete product data."
                )
            elif client_domains and comp_dom and comp_dom not in client_domains and not any(
                comp_dom in grp and bool(client_domains & grp)
                for grp in (
                    {"apparel", "accessories_bags", "footwear"},
                    {"accessories_bags", "equipment_gear"},
                )
            ):
                opp_class = cls.COMP_ONLY_OUT_OF_SCOPE
                opp_note = (
                    f"Competitor-only category '{cat or comp_dom}' falls outside client's observed vertical domains; "
                    "verify assortment strategy before treating as an opportunity."
                )
            else:
                opp_class = cls.OPPORTUNITY_REVIEW
                canon = canonical_category(title, cat)
                if canon in client_categories:
                    cat_ctx = f"Shared client category ('{canon}')"
                elif cat:
                    cat_ctx = f"Adjacent/competitor-only category ('{canon}')"
                else:
                    cat_ctx = "Uncategorized catalog item"
                opp_note = (
                    f"{cat_ctx}; unmatched in client catalog. Review relevance and margin fit "
                    "(does not measure customer demand or sales)."
                )

            gaps.append(
                {
                    "competitor_store": prod.get("store_domain"),
                    "competitor_store_name": prod.get("store_name"),
                    "product_id": prod.get("product_id"),
                    "product_title": title,
                    "product_url": prod.get("product_url"),
                    "vendor": prod.get("vendor"),
                    "product_category": prod.get("product_type"),
                    "price": price,
                    "currency": prod.get("currency"),
                    "availability": prod.get("availability"),
                    "validation_status": v_status,
                    "image_url": prod.get("main_image"),
                    "matching_status": prod.get("matching_status") or "Unmatched",
                    "opportunity_classification": opp_class,
                    "opportunity_note": opp_note,
                    "reason": prod.get("unmatched_reason"),
                    "closest_client_candidate": prod.get("closest_candidate_title"),
                    "closest_confidence": prod.get("closest_confidence"),
                }
            )
        return gaps

    @classmethod
    def build_review_opportunities(
        cls, competitor_only_rows: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Return only vetted competitor-only items classified as potential catalog opportunities."""
        return [
            row
            for row in competitor_only_rows
            if row.get("opportunity_classification") == cls.OPPORTUNITY_REVIEW
        ]

    @staticmethod
    def build_client_only_products(
        unmatched_client: List[Dict[str, Any]],
        examined_competitor_domains: List[str],
    ) -> List[Dict[str, Any]]:
        scope_note = (
            "Absent from examined competitor catalogs ("
            + ", ".join(examined_competitor_domains)
            + "); does not assert uniqueness across the entire market."
            if examined_competitor_domains
            else "No competitor catalogs available for comparison."
        )
        rows: List[Dict[str, Any]] = []
        for prod in unmatched_client:
            rows.append(
                {
                    "client_store": prod.get("store_domain"),
                    "product_id": prod.get("product_id"),
                    "product_title": prod.get("title"),
                    "product_url": prod.get("product_url"),
                    "vendor": prod.get("vendor"),
                    "product_category": prod.get("product_type"),
                    "price": prod.get("price"),
                    "currency": prod.get("currency"),
                    "availability": prod.get("availability"),
                    "image_url": prod.get("main_image"),
                    "matching_status": prod.get("matching_status") or "Unmatched",
                    "reason": prod.get("unmatched_reason"),
                    "scope_note": scope_note,
                }
            )
        return rows

    @staticmethod
    def summarize_categories(
        client_products: List[Dict[str, Any]],
        competitor_products: List[Dict[str, Any]],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """P0 v3: compare CANONICAL categories, not raw store labels.

        Raw product_type strings differ wildly between stores
        ("Low Top Sneakers" vs "FOOTWEAR" vs "Footwear"), so comparing
        raw labels inflated "competitor-only categories". Each raw label
        is first mapped to a canonical domain via
        ProductMatchingEngine.normalize_category_domain(); unmapped labels
        fall back to the normalised raw label. Rows therefore describe
        category-LABEL differences, not proven assortment gaps.
        """
        from intelligence.category_mapping import canonical_category

        def canonical(prod) -> str:
            return canonical_category(prod.get("title"), prod.get("product_type"))

        client_counts: Counter = Counter()
        comp_counts: Counter = Counter()
        comp_store_counts: Dict[str, Counter] = {}
        display_names: Dict[str, str] = {}
        raw_labels: Dict[str, set] = {}

        for p in client_products:
            cat = (p.get("product_type") or "").strip()
            key = canonical(p)
            display_names.setdefault(key, key)
            if cat:
                raw_labels.setdefault(key, set()).add(cat)
            client_counts[key] += 1

        for p in competitor_products:
            cat = (p.get("product_type") or "").strip()
            key = canonical(p)
            display_names.setdefault(key, key)
            if cat:
                raw_labels.setdefault(key, set()).add(cat)
            comp_counts[key] += 1
            domain = p.get("store_domain") or "competitor"
            comp_store_counts.setdefault(key, Counter())[domain] += 1

        all_keys = sorted(set(client_counts.keys()) | set(comp_counts.keys()))
        rows: List[Dict[str, Any]] = []
        comp_only_categories: List[str] = []
        client_only_categories: List[str] = []

        for key in all_keys:
            name = display_names[key]
            c_cnt = client_counts[key]
            m_cnt = comp_counts[key]
            if c_cnt == 0 and m_cnt > 0:
                representation = "Competitor-only category"
                comp_only_categories.append(name)
            elif m_cnt == 0 and c_cnt > 0:
                representation = "Client-only category"
                client_only_categories.append(name)
            else:
                representation = "Shared category"

            store_parts = [
                f"{dom} ({cnt})"
                for dom, cnt in sorted(
                    comp_store_counts.get(key, {}).items(),
                    key=lambda kv: (-kv[1], kv[0]),
                )
            ]

            rows.append(
                {
                    "category": name,
                    "raw_category_labels": ", ".join(sorted(raw_labels.get(key, []))[:8]),
                    "client_product_count": c_cnt,
                    "competitor_product_count": m_cnt,
                    "difference_comp_minus_client": m_cnt - c_cnt,
                    "representation": representation,
                    "competitor_breakdown": ", ".join(store_parts),
                }
            )

        rep_order = {
            "Competitor-only category": 0,
            "Shared category": 1,
            "Client-only category": 2,
        }
        rows.sort(
            key=lambda r: (
                rep_order.get(r["representation"], 3),
                -r["competitor_product_count"],
                -r["client_product_count"],
                r["category"].lower(),
            )
        )

        summary = {
            "total_named_categories": len(all_keys),
            "competitor_only_categories": comp_only_categories,
            "client_only_categories": client_only_categories,
            "category_note": (
                "Categories are canonical (mapped from raw store labels); "
                "differences are category-label differences, not proven assortment gaps."
            ),
        }
        return rows, summary
