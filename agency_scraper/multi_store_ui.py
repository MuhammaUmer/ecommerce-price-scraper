import logging
from pathlib import Path

import pandas as pd
import streamlit as st

import config
from intelligence.matching_engine import ProductMatchingEngine
from intelligence.store_manager import StoreManager
from main import AgencyScraper

logger = logging.getLogger(__name__)


def _init_competitor_state():
    if "intel_competitors" not in st.session_state:
        st.session_state["intel_competitors"] = [
            {"url": "", "limit": 500, "resume": True}
        ]


def _render_store_progress_grid(placeholder, store_states):
    with placeholder.container():
        total_requested = sum(s["requested"] for s in store_states.values())
        total_extracted = sum(s["extracted"] for s in store_states.values())
        completed = sum(
            1 for s in store_states.values() if s["status"] == "completed"
        )
        incomplete_or_failed = sum(
            1
            for s in store_states.values()
            if s["status"]
            in ("rate_limited", "restricted", "non_shopify", "failed", "partial")
        )

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Total Extracted", total_extracted)
        m2.metric("Total Requested", total_requested)
        m3.metric("Completed Stores", completed)
        m4.metric("Incomplete / Failed", incomplete_or_failed)

        for sid, info in store_states.items():
            label = f"{info['role'].upper()} — {info['domain'] or info['url']}"
            pct = (
                (info["extracted"] / info["requested"] * 100.0)
                if info.get("requested")
                else 0.0
            )
            st.write(
                f"**{label}** | Extracted: `{info['extracted']} / {info['requested']}` "
                f"(`{pct:.1f}%`) | Status: `{info['status']}`"
            )
            if info.get("message"):
                st.caption(info["message"])


def _render_client_product_research(intel_result, workbook_paths):
    """Client Product Research — Add Your Own Products (PriceEye, 2026-11-26).

    Available on BOTH packages (Starter and Ads Management). The client
    types 1-10 products (name, description, quantity + optional brand /
    price), researches them with Gemini, and pushes the batch instantly
    to a Shopify import CSV. "Instant push" means instant CSV export
    here — direct push into the client's Shopify needs their Shopify
    access, which is NOT connected yet.
    """
    from intelligence.ai_advisor import GeminiAdvisor
    from intelligence.client_product_research import (
        MAX_RESEARCH_PRODUCTS,
        accumulate_pushed,
        research_products,
        researched_to_csv_text,
        validate_research_products,
    )

    st.markdown("### 3. Client Product Research — Add Your Own Products")
    st.caption(
        "Available on both packages — Starter and Ads Management. Type in "
        "products you want to research, let Gemini check them against this "
        "run's catalogue, then push them instantly to a Shopify import CSV."
    )
    st.info(
        "Instant push means instant export to a Shopify import CSV here. "
        "Direct push into your Shopify store needs your Shopify access, "
        "which is NOT connected yet — upload the CSV in Shopify Admin → "
        "Products → Import (one click). The CSV carries the quantity you "
        "typed, so your stock is set on import."
    )
    st.caption(
        "AI research uses the connected Google AI Studio key (Gemini). Every "
        "AI line is labelled with its source; if Gemini is unavailable the "
        "advice falls back to rule-based reasons. Research can take a few "
        "minutes when Gemini is slow — cached products are instant."
    )

    num_products = int(
        st.number_input(
            "How many products do you want to research? (1-10)",
            min_value=1,
            max_value=MAX_RESEARCH_PRODUCTS,
            value=3,
            step=1,
            key="cpr_num_products",
        )
    )
    typed_products = []
    for i in range(num_products):
        st.markdown(f"**Product {i + 1}**")
        name_col, brand_col = st.columns([2, 1])
        with name_col:
            name = st.text_input("Product name *", key=f"cpr_name_{i}")
        with brand_col:
            brand = st.text_input("Brand (optional)", key=f"cpr_brand_{i}")
        description = st.text_area(
            "Description",
            key=f"cpr_desc_{i}",
            help="What the product is — material, use, size, colour. The more detail, the better the AI category and match check.",
        )
        qty_col, price_col = st.columns(2)
        with qty_col:
            quantity = st.number_input(
                "Quantity", min_value=1, value=1, step=1, key=f"cpr_qty_{i}"
            )
        with price_col:
            price = st.number_input(
                "Your price USD (optional)",
                min_value=0.0,
                value=0.0,
                step=0.5,
                key=f"cpr_price_{i}",
            )
        typed_products.append({
            "product_name": name,
            "description": description,
            "brand": brand,
            "quantity": int(quantity),
            "price_usd": float(price) if price else None,
        })

    if st.button("Research with AI (Gemini)", type="primary", key="cpr_research_btn"):
        valid, errors = validate_research_products(typed_products)
        for err in errors:
            st.error(err)
        if not valid:
            st.warning("Fix the errors above, then research again.")
        else:
            with st.spinner(
                "Researching with Gemini — this can take a few minutes if "
                "Gemini is slow (cached products are instant)..."
            ):
                cache_path = Path(workbook_paths["intelligence_workbook"]).parent / "ai_advice_cache.json"
                advisor = GeminiAdvisor(cache_path=cache_path)
                catalogue = {
                    "client_products": getattr(intel_result, "standardized_client_products", []) or [],
                    "competitor_products": getattr(intel_result, "standardized_competitor_products", []) or [],
                }
                researched = research_products(valid, advisor, catalogue, sleep_seconds=10.0)
            st.session_state["cpr_researched"] = researched
            st.success(f"Researched {len(researched)} product(s).")

    researched = st.session_state.get("cpr_researched") or []
    if researched:
        display_rows = []
        for row in researched:
            description = (row.get("description") or "")
            if len(description) > 60:
                description = description[:57] + "…"
            low, high = row.get("suggested_price_low"), row.get("suggested_price_high")
            if low is not None and high is not None:
                price_text = f"{low:.2f}–{high:.2f} USD" if low != high else f"{low:.2f} USD"
            else:
                price_text = "no competitor price found"
            display_rows.append({
                "Product Name": row.get("product_name"),
                "Description": description,
                "Quantity": row.get("quantity"),
                "Suggested Category": row.get("suggested_category"),
                "Suggested Price": price_text,
                "AI Advice": row.get("ai_advice"),
                "AI Source": row.get("ai_source"),
                "Match Found": (
                    f"Yes — {row.get('matched_store')}"
                    if row.get("match_found") else "No"
                ),
            })
        st.dataframe(pd.DataFrame(display_rows), use_container_width=True)

        if st.button("Push Now — Add All To Products To Add", type="primary", key="cpr_push_btn"):
            pushed = accumulate_pushed(st.session_state.get("cpr_pushed") or [], researched)
            st.session_state["cpr_pushed"] = pushed
            csv_text = researched_to_csv_text(pushed)
            st.session_state["cpr_pushed_csv"] = csv_text
            out_path = Path(workbook_paths["intelligence_workbook"]).parent / "Client_Researched_Products.csv"
            out_path.write_text(csv_text, encoding="utf-8-sig")
            st.success(
                f"Pushed {len(pushed)} product(s) in total — CSV ready to upload "
                "in Shopify Admin → Products → Import."
            )

    if st.session_state.get("cpr_pushed_csv"):
        st.download_button(
            label="Download Client_Researched_Products.csv",
            data=st.session_state["cpr_pushed_csv"],
            file_name="Client_Researched_Products.csv",
            mime="text/csv",
            key="cpr_push_download",
        )
    pushed = st.session_state.get("cpr_pushed") or []
    if pushed:
        with st.expander(f"Pushed products so far ({len(pushed)})", expanded=False):
            st.dataframe(
                pd.DataFrame([
                    {
                        "Product Name": p.get("product_name"),
                        "Quantity": p.get("quantity"),
                        "Suggested Category": p.get("suggested_category"),
                        "Suggested Price USD": p.get("suggested_price_usd"),
                        "AI Source": p.get("ai_source"),
                    }
                    for p in pushed
                ]),
                use_container_width=True,
            )


def _render_client_dashboard(intel_result, workbook_paths):
    """Client Dashboard (PriceEye, 2026-11-26): connected client, cluster
    scan picker, add-new-products export, and the Ads section.

    Honest gates, stated in the UI itself:
    - "Add product" exports selected products to a Shopify import CSV the
      client uploads in Shopify Admin. Direct push into the client's
      Shopify needs their Shopify access — NOT connected yet.
    - Meta / ad networks are NOT connected. No ad is posted, no tracking
      runs, until the client provides the access listed in the checklist.
    """
    from intelligence.ai_advisor import GeminiAdvisor
    from intelligence.cluster_scan import (
        build_cluster_scan,
        list_available_clusters,
    )
    from intelligence.products_to_add import build_shopify_import_rows

    st.divider()
    st.header("PriceEye — Client Dashboard")
    cs = intel_result.client_store
    pkg_label = st.session_state.get("dash_package", "Starter")
    st.caption(
        f"Client: **{cs.store_domain}** | Package: **{pkg_label}** | "
        "Standard view — package, cluster scan, your own product research, "
        "add products, ads, and monitoring."
    )
    run_metrics = st.columns(4)
    run_metrics[0].metric("Client products", len(getattr(intel_result, "standardized_client_products", []) or []))
    run_metrics[1].metric("Competitor products", len(getattr(intel_result, "standardized_competitor_products", []) or []))
    run_metrics[2].metric("Matched products", len(getattr(intel_result, "matches", []) or []))
    run_metrics[3].metric(
        "Comparable prices",
        (getattr(intel_result, "price_summary", None) or {}).get("comparable_count", 0),
    )
    st.info(
        "Sales data is NOT available from public Shopify data. The dashboard shows "
        "competitor catalogues and matched-product prices. Real sales / best-seller "
        "monitoring needs the client's Shopify access — ask for it at onboarding."
    )

    # --- 1. PriceEye packages (real gating, not just text) --------------
    st.markdown("### 1. Your PriceEye Package")
    pkg_names = list(config.PRICEYE_PACKAGES.keys())
    chosen_package = st.selectbox(
        "Package",
        options=pkg_names,
        index=pkg_names.index(st.session_state.get("dash_package", "Starter")),
        key="dash_package",
        help="Two packages only. Starter $100/month; Ads Management $200/month (adds Weekly Sales Report, AI advisor, add-from-dashboard and full ads management).",
    )
    pkg = config.get_priceeye_package(chosen_package)
    st.caption(f"**{pkg['name']} — {pkg['price_text']}**")
    for service in pkg["services"]:
        st.write(f"- {service}")
    locked = [
        (name, config.get_priceeye_package(name))
        for name in pkg_names
        if name != chosen_package
    ]
    if locked:
        with st.expander("What other packages add (locked on this package)", expanded=False):
            for name, other in locked:
                st.write(f"**{name} — {other['price_text']}**")
                for service in other["services"]:
                    if service not in pkg["services"] and not service.startswith("Everything in"):
                        st.write(f"- {service}")
    st.caption(
        "The package picked here is shown on the cover sheet of the next report "
        "export. Changing it here does not re-export past reports."
    )
    has_ai = chosen_package == "Ads Management"
    has_dashboard_add = chosen_package == "Ads Management"
    has_ads = chosen_package == "Ads Management"

    # --- 2. Cluster scan picker ---------------------------------------
    st.markdown("### 2. Cluster Scan — Compare Selected Product Types Only")
    st.caption(
        "Pick product types / clusters (and optionally a keyword). The scan covers "
        "ONLY those clusters, with a per-cluster limit — no full 500-product scan. "
        "The report lists ONLY matching + nearly-matching products."
    )
    available = list_available_clusters(
        intel_result.standardized_client_products,
        intel_result.standardized_competitor_products,
    )
    cluster_options = [c["display"] for c in available]
    cluster_labels = {
        c["display"]: f"{c['display']} ({c['client_count']} client / {c['competitor_count']} competitor)"
        for c in available
    }
    picked = st.multiselect(
        "Product types / clusters to compare",
        options=cluster_options,
        default=[d for d in ("Footwear", "Apparel") if d in cluster_options] or cluster_options[:2],
        format_func=lambda d: cluster_labels.get(d, d),
        key="dash_cluster_pick",
    )
    kw_col, lim_col, ai_col = st.columns([2, 1, 1])
    with kw_col:
        keyword = st.text_input(
            "Keyword (optional, e.g. Nike, hoodie)",
            key="dash_cluster_keyword",
        )
    with lim_col:
        per_cluster_limit = int(
            st.number_input(
                "Per-cluster limit", min_value=5, max_value=500, value=50, step=5,
                key="dash_cluster_limit",
            )
        )
    with ai_col:
        use_ai = st.checkbox(
            "Add AI advice (Gemini)", value=False,
            key="dash_cluster_ai",
            disabled=not has_ai,
            help="Ads Management package feature: adds a 1-2 sentence AI explanation per row (first 20 rows). Uses the connected Google AI Studio key; falls back to the rule-based reason if unavailable. Starter does not include AI advice.",
        )
        if not has_ai:
            st.caption("AI advice is an Ads Management feature — not included in Starter.")

    if st.button("Run Cluster Scan", type="primary", key="dash_cluster_run"):
        if not picked:
            st.error("Pick at least one product type / cluster first.")
        else:
            scan = build_cluster_scan(
                intel_result.standardized_client_products,
                intel_result.standardized_competitor_products,
                picked,
                keyword=keyword.strip() or None,
                per_cluster_limit=per_cluster_limit,
            )
            if use_ai:
                cache_path = Path(workbook_paths["intelligence_workbook"]).parent / "ai_advice_cache.json"
                advisor = GeminiAdvisor(cache_path=cache_path)
                for row in scan["rows"][:20]:
                    advice, source = advisor.advise_row(row)
                    row["ai_advice"] = advice
                    row["ai_advice_source"] = source
                st.caption("AI advice added to the first 20 rows (cached per product).")
            st.session_state["dash_cluster_scan"] = scan
            st.success(
                f"Cluster scan done: {scan['summary']['total_rows']} rows "
                f"({scan['summary']['matched_rows']} matched, "
                f"{scan['summary']['near_match_rows']} near-matches) from "
                f"{scan['summary']['client_products_scanned']} client + "
                f"{scan['summary']['competitor_products_scanned']} competitor products scanned."
            )

    scan = st.session_state.get("dash_cluster_scan")
    if scan:
        s = scan["summary"]
        st.caption(s["note"])
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Matched", s["matched_rows"])
        m2.metric("Near-matches", s["near_match_rows"])
        m3.metric("Add", s["add_count"])
        m4.metric("Watch / Keep / Skip", f"{s['watch_count']} / {s['keep_count']} / {s['skip_count']}")
        st.dataframe(pd.DataFrame(scan["rows"]), use_container_width=True)

    # --- 3. Client Product Research --------------------------------
    _render_client_product_research(intel_result, workbook_paths)

    if scan:
        # --- Add new products from the dashboard -----------------------
        st.markdown("### 4. Add New Products From This Dashboard")
        st.caption(
            "Pick products to add. PriceEye exports them as a Shopify import CSV — "
            "upload it in Shopify Admin → Products → Import (one click). Direct push "
            "into the client's Shopify needs their Shopify access, which is NOT "
            "connected yet. Stock quantities are left blank on purpose; set your own."
        )
        add_candidates = [
            r for r in scan["rows"]
            if r["row_type"] == "Near-match" and r["recommendation"] == "Add"
        ]
        if not has_dashboard_add:
            st.info(
                "Add new products from the dashboard is an Ads Management feature — "
                "not included in Starter. Your Starter package includes the full "
                "Products To Add advice file above (Shopify import CSV) instead."
            )
        if not add_candidates:
            st.info("No 'Add' recommendations in this scan yet — run a scan with more clusters or a wider keyword.")
        elif has_dashboard_add:
            options = [r["competitor_title"] for r in add_candidates]
            selected_titles = st.multiselect(
                "Products to add",
                options=options,
                default=options[:5],
                key="dash_add_pick",
            )
            if st.button("Export Selected Products to Shopify CSV", key="dash_add_export"):
                advice_by_title = {
                    (r.get("product_title") or "").strip().lower(): r
                    for r in (getattr(intel_result, "products_to_add", None) or [])
                }
                chosen_advice = [
                    advice_by_title[t.strip().lower()]
                    for t in selected_titles
                    if t.strip().lower() in advice_by_title
                ]
                if not chosen_advice:
                    st.warning(
                        "These near-match products are not in the Products To Add advice list "
                        "(they are nearly the same as a product the client already sells). "
                        "Confirm the exact model first, or pick them from the full Products To Add file."
                    )
                else:
                    out_path = Path(workbook_paths["intelligence_workbook"]).parent / "Dashboard_Selected_Products.csv"
                    import csv as _csv
                    from intelligence.products_to_add import SHOPIFY_IMPORT_COLUMNS

                    rows = build_shopify_import_rows(chosen_advice)
                    with open(out_path, "w", newline="", encoding="utf-8-sig") as fh:
                        writer = _csv.DictWriter(fh, fieldnames=SHOPIFY_IMPORT_COLUMNS)
                        writer.writeheader()
                        writer.writerows(rows)
                    st.success(f"Exported {len(chosen_advice)} product(s) ({len(rows)} variant rows) to Dashboard_Selected_Products.csv.")
                    st.download_button(
                        label="Download Dashboard_Selected_Products.csv",
                        data=out_path.read_bytes(),
                        file_name="Dashboard_Selected_Products.csv",
                        mime="text/csv",
                        key="dash_add_download",
                    )

    # --- Ads section (honestly gated) ------------------------------------
    st.markdown("### 5. Ads — Meta & Other Ad Networks")
    if not has_ads:
        st.info(
            "Ads setup is an Ads Management ($200/month) feature — not included in "
            "Starter. The checklist below shows what the client must provide when they upgrade."
        )
    st.warning(
        "NOT CONNECTED YET — no ad has been posted and no clicks or sales are being "
        "tracked. Connecting a Meta account or an ad network needs the client's access, "
        "listed below. Nothing here calls Meta Ads or posts anything."
    )
    st.success(
        "Who pays for ads: the CUSTOMER connects their own Meta account and other ad "
        "accounts with PriceEye, and when the ad network asks for payment, the CUSTOMER "
        "pays it. PriceEye never pays for ads. PriceEye charges only the plan price "
        "($100/month Starter or $200/month Ads Management)."
    )
    ads_checklist = pd.DataFrame(
        [
            {"What the client must provide": "Meta Business / ad account access", "Status": "Not connected", "Why": "To post ads on Facebook / Instagram as the client's Page."},
            {"What the client must provide": "Other ad network accounts", "Status": "Not connected", "Why": "The client connects each network's own account with PriceEye."},
            {"What the client must provide": "Ad spend payment (client's own billing in their ad account)", "Status": "Client pays", "Why": "When the ad network asks for payment, the customer pays — PriceEye never pays for ads."},
            {"What the client must provide": "Ad video file, OR an AI video API key", "Status": "Not connected", "Why": "If the client has no ad money, PriceEye asks for their AI video API key, makes the prompt and generates the ad video instead."},
            {"What the client must provide": "Daily ad budget", "Status": "Not connected", "Why": "Ads cannot run without a budget the client sets."},
            {"What the client must provide": "Target audience (country, age, interests)", "Status": "Not connected", "Why": "Set together with the client before any ad goes live."},
            {"What the client must provide": "Meta Pixel + UTM links on the store", "Status": "Not connected", "Why": "Without the Pixel, clicks and sales from ads cannot be tracked."},
        ]
    )
    st.dataframe(ads_checklist, use_container_width=True)
    with st.expander("Ad workflow — what happens once the client connects", expanded=False):
        st.markdown(
            "1. **Ask the client for the ad video** (the product / offer to promote).\n"
            "2. **If the client has no money for ads**, ask for their AI video API key instead — PriceEye writes the prompt and generates the ad video.\n"
            "3. **Make the ad** (video + copy + call-to-action) and show it to the client.\n"
            "4. **Set the audience together with the client** (country, age, interests).\n"
            "5. **Post the ad** only after the client approves it.\n"
            "6. **Track clicks and sales** from the ad (Meta Pixel) and from organic traffic (UTM links) — shown separately below once connected."
        )
    st.markdown("#### Track Clicks & Sales — Ads vs Organic")
    st.caption(
        "Needs Meta Pixel + Shopify / UTM setup. Until then, both columns read 'not connected yet' — no numbers are shown or guessed."
    )
    st.dataframe(
        pd.DataFrame(
            [
                {"Channel": "Paid ads (Meta / other networks)", "Clicks": "not connected yet", "Sales": "not connected yet", "Notes": "Needs Meta Pixel + ad account access."},
                {"Channel": "Organic traffic", "Clicks": "not connected yet", "Sales": "not connected yet", "Notes": "Needs UTM links + Shopify access."},
            ]
        ),
        use_container_width=True,
    )


    # --- 6. Monitoring summary -----------------------------------------
    st.markdown("### 6. Monitoring — Weekly Checks (Summary)")
    st.caption(
        "Full monitoring dashboard — onboarding, weekly cadence, price "
        "position and top Products To Add — is shown above in Quality "
        "Review & Intelligence Overview."
    )
    dash_summary = getattr(intel_result, "monitoring_dashboard", None)
    if dash_summary:
        m1, m2, m3 = st.columns(3)
        m1.metric("Competitor-only products (this run)", dash_summary.get("new_competitor_products_this_run", 0))
        m2.metric("Potential opportunities (review)", dash_summary.get("potential_opportunities", 0))
        m3.metric("Top Products To Add listed", len(dash_summary.get("top_products_to_add") or []))
    else:
        st.caption("Monitoring figures will appear here once the run's monitoring dashboard is computed.")


def _render_review_and_downloads(intel_result, workbook_paths):
    st.divider()
    st.subheader("Quality Review & Intelligence Overview")
    st.info(
        "Human quality review recommended before client delivery: "
        "verify extraction completion vs record quality, currency exclusions, and Probable/Possible product matches below."
    )

    cs = intel_result.client_store
    all_stores = [cs] + intel_result.competitor_stores
    all_qrs = list(intel_result.quality_reports.values())

    total_requested = sum(q.requested_limit for q in all_qrs)
    total_extracted = sum(q.products_extracted for q in all_qrs)
    overall_comp_pct = (
        round((total_extracted / total_requested) * 100.0, 1)
        if total_requested > 0
        else 0.0
    )
    total_usable = sum(q.valid_usable_records for q in all_qrs)
    total_incomplete_rec = sum(q.incomplete_records for q in all_qrs)
    total_invalid = sum(q.invalid_records for q in all_qrs)
    failed_stores = sum(
        1
        for s in all_stores
        if s.status in ("failed", "restricted", "rate_limited", "non_shopify", "partial")
    )

    exact_cnt = sum(
        1
        for m in intel_result.matches
        if m["classification"] == ProductMatchingEngine.EXACT
    )
    probable_cnt = sum(
        1
        for m in intel_result.matches
        if m["classification"] == ProductMatchingEngine.PROBABLE
    )
    possible_cnt = sum(
        1
        for m in intel_result.matches
        if m["classification"] == ProductMatchingEngine.POSSIBLE
    )
    unmatched_cnt = len(intel_result.unmatched_client_products) + len(
        intel_result.unmatched_competitor_products
    )

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Exact Matches", exact_cnt)
    c2.metric("Probable Matches", probable_cnt)
    c3.metric("Possible Matches", possible_cnt)
    c4.metric("Unmatched Products", unmatched_cnt)

    c5, c6, c7, c8 = st.columns(4)
    c5.metric(
        "Extraction Completion",
        f"{overall_comp_pct:.1f}%",
        delta=f"{total_extracted}/{total_requested} extracted",
    )
    c6.metric(
        "Valid Usable / Issues",
        f"{total_usable} valid / {total_incomplete_rec + total_invalid} issues",
    )
    c7.metric(
        "Opportunities (Review)",
        len(intel_result.potential_opportunities),
        delta=f"{len(intel_result.potential_catalog_gaps)} competitor-only",
    )
    c8.metric(
        "Comparable Prices / Alert Stores",
        f"{intel_result.price_summary.get('comparable_count', 0)} / {failed_stores}",
    )

    if intel_result.review_warnings:
        with st.expander("Review Warnings & Limitations", expanded=True):
            for w in intel_result.review_warnings:
                st.warning(w)

    with st.expander("Store Extraction & Quality Comparison", expanded=True):
        st.dataframe(
            pd.DataFrame(intel_result.store_comparisons),
            use_container_width=True,
        )

    review_matches = [
        {
            "match_id": m["match_id"],
            "classification": m["classification"],
            "confidence": m["confidence"],
            "method": m["method"],
            "category_compatibility": m.get("category_compatibility"),
            "client_title": m["client_title"],
            "competitor_store": m["competitor_store_domain"],
            "competitor_title": m["competitor_title"],
            "client_price": m["client_price"],
            "competitor_price": m["competitor_price"],
            "evidence": m["evidence"],
        }
        for m in intel_result.matches
        if m.get("needs_human_review")
    ]
    if review_matches:
        with st.expander("Probable & Possible Matches Requiring Human Review"):
            st.dataframe(pd.DataFrame(review_matches), use_container_width=True)

    all_issues = []
    for qr in all_qrs:
        all_issues.extend(qr.issues)
    if all_issues:
        with st.expander("Record Validation Warnings & Errors"):
            st.dataframe(pd.DataFrame(all_issues), use_container_width=True)

    if intel_result.price_comparisons:
        with st.expander("Comparable Price Differences Preview"):
            st.dataframe(
                pd.DataFrame(intel_result.price_comparisons),
                use_container_width=True,
            )

    if intel_result.potential_opportunities:
        with st.expander("Vetted Catalog Opportunities (Review Required)"):
            st.dataframe(
                pd.DataFrame(intel_result.potential_opportunities),
                use_container_width=True,
            )

    # PriceEye monitoring dashboard (2026-11-26): onboarding, weekly
    # cadence, price position, top Products To Add. All numbers come from
    # this run; sales data is NOT faked (see the note below).
    from intelligence.products_to_add import (
        PRICEYE_PLAN_TEXT,
        build_monitoring_dashboard,
        build_products_to_add,
    )

    advice_rows = getattr(intel_result, "products_to_add", None) or build_products_to_add(
        intel_result.potential_opportunities,
        intel_result.standardized_client_products,
        intel_result.standardized_competitor_products,
    )
    dash = getattr(intel_result, "monitoring_dashboard", None) or build_monitoring_dashboard(
        intel_result.price_summary,
        intel_result.catalog_summary,
        intel_result.price_comparisons,
        intel_result.potential_catalog_gaps,
        advice_rows,
    )

    st.divider()
    st.subheader("Monitoring Dashboard — Onboarding & Weekly Checks")
    st.caption(f"PriceEye plan: {PRICEYE_PLAN_TEXT}")

    with st.expander("Client Onboarding Checklist", expanded=True):
        st.dataframe(pd.DataFrame(dash["onboarding"]), use_container_width=True)
    with st.expander("Weekly Monitoring Cadence", expanded=True):
        st.dataframe(pd.DataFrame(dash["weekly_cadence"]), use_container_width=True)

    d1, d2, d3 = st.columns(3)
    d1.metric("Competitor-only products (this run)", dash["new_competitor_products_this_run"])
    d2.metric("Potential opportunities (review)", dash["potential_opportunities"])
    d3.metric("Top Products To Add listed", len(dash["top_products_to_add"]))
    st.info(dash["sales_data_note"])
    st.caption(dash["price_changes_note"])
    st.caption(dash["new_products_note"])

    with st.expander("Price Position (matched products, this run)"):
        st.dataframe(pd.DataFrame(dash["price_position"]), use_container_width=True)
    if dash["largest_price_gaps"]:
        with st.expander("Largest Current Price Gaps To Watch"):
            st.dataframe(pd.DataFrame(dash["largest_price_gaps"]), use_container_width=True)
    if dash["top_products_to_add"]:
        with st.expander("Top 5 Products To Add (proxy ranking — no sales data)"):
            st.dataframe(pd.DataFrame(dash["top_products_to_add"]), use_container_width=True)

    if intel_result.potential_catalog_gaps:
        with st.expander("All Competitor-Only Products Preview"):
            st.dataframe(
                pd.DataFrame(intel_result.potential_catalog_gaps),
                use_container_width=True,
            )

    if intel_result.category_differences:
        with st.expander("Category-Level Differences Preview"):
            st.dataframe(
                pd.DataFrame(intel_result.category_differences),
                use_container_width=True,
            )

    st.subheader("Download Customer-Ready Excel Reports")
    d1, d2, d3 = st.columns(3)

    downloads = [
        (d1, "Download Client Store Data (.xlsx)", workbook_paths["client_workbook"], "Client_Store_Data.xlsx"),
        (d2, "Download Competitor Stores Data (.xlsx)", workbook_paths["competitor_workbook"], "Competitor_Stores_Data.xlsx"),
        (d3, "Download Intelligence Report (.xlsx)", workbook_paths["intelligence_workbook"], "Ecommerce_Intelligence_Report.xlsx"),
    ]
    for col, label, path_str, fname in downloads:
        with col:
            file_path = Path(path_str)
            if file_path.exists():
                st.download_button(
                    label=label,
                    data=file_path.read_bytes(),
                    file_name=fname,
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                )

    st.subheader("Download Products To Add — Advice File")
    st.caption(
        "Proxy ranking only — public Shopify data has no sales figures. "
        "Upload the CSV in Shopify Admin → Products → Import. "
        "Set your own stock quantities first; they are left blank on purpose."
    )
    a1, a2 = st.columns(2)
    advice_downloads = [
        (a1, "Download Products To Add — Advice (.xlsx)", workbook_paths.get("products_to_add_workbook"), "Products_To_Add_Advice.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        (a2, "Download Products To Add — Shopify Import (.csv)", workbook_paths.get("products_to_add_csv"), "Products_To_Add_Advice.csv", "text/csv"),
    ]
    for col, label, path_str, fname, mime in advice_downloads:
        with col:
            if not path_str:
                continue
            file_path = Path(path_str)
            if file_path.exists():
                st.download_button(
                    label=label,
                    data=file_path.read_bytes(),
                    file_name=fname,
                    mime=mime,
                    use_container_width=True,
                )

    # Client Dashboard (2026-11-26): cluster scan, add products, ads.
    _render_client_dashboard(intel_result, workbook_paths)


def render_multi_store_intelligence_ui():
    _init_competitor_state()

    st.subheader("Multi-Store Shopify Intelligence")
    st.caption(
        "Coordinate one client Shopify store and multiple competitor Shopify stores "
        "(recommended 250–500 products per store) into three customer-ready Excel workbooks."
    )

    col_c1, col_c2 = st.columns([3, 1])
    with col_c1:
        client_url = st.text_input(
            "Client Shopify Store URL",
            placeholder="https://client-store.com",
            key="intel_client_url",
        )
        if client_url.strip():
            ok_c, _, c_dom, err_c = StoreManager.validate_store_url(client_url)
            if ok_c:
                st.caption(f"Detected client domain: `{c_dom}`")
            else:
                st.error(err_c)
    with col_c2:
        client_limit = st.number_input(
            "Client product limit",
            min_value=1,
            max_value=10000,
            value=500,
            step=50,
            key="intel_client_limit",
        )

    st.markdown("### Competitor Shopify Stores")
    ctrl1, ctrl2 = st.columns([1, 3])
    with ctrl1:
        if st.button("Add Competitor", key="intel_add_comp"):
            st.session_state["intel_competitors"].append(
                {"url": "", "limit": 500, "resume": True}
            )
            st.rerun()

    competitors = st.session_state["intel_competitors"]
    for idx, comp in enumerate(list(competitors)):
        row_c1, row_c2, row_c3 = st.columns([3, 1, 0.8])
        with row_c1:
            new_url = st.text_input(
                f"Competitor {idx + 1} URL",
                value=comp.get("url", ""),
                placeholder="https://competitor-store.com",
                key=f"intel_comp_url_{idx}",
            )
            comp["url"] = new_url
            if new_url.strip():
                ok_m, _, m_dom, err_m = StoreManager.validate_store_url(new_url)
                if ok_m:
                    st.caption(f"Domain: `{m_dom}`")
                else:
                    st.error(err_m)
        with row_c2:
            comp["limit"] = int(
                st.number_input(
                    f"Comp {idx + 1} limit",
                    min_value=1,
                    max_value=10000,
                    value=int(comp.get("limit", 500)),
                    step=50,
                    key=f"intel_comp_limit_{idx}",
                )
            )
        with row_c3:
            st.write("")
            st.write("")
            if st.button(
                "Remove",
                key=f"intel_remove_comp_{idx}",
                disabled=len(competitors) <= 1,
            ):
                competitors.pop(idx)
                st.rerun()

    opt1, opt2, opt3 = st.columns(3)
    with opt1:
        job_prefix = st.text_input(
            "Job batch ID",
            value="multi_intel",
            key="intel_job_prefix",
        )
    with opt2:
        mode = st.radio(
            "Extraction mode",
            ["Start fresh extraction", "Resume previous extraction"],
            key="intel_resume_mode",
        )
        resume = mode == "Resume previous extraction"
    with opt3:
        strict_shopify = st.checkbox(
            "Verify Shopify platform before scraping",
            value=True,
            key="intel_strict_shopify",
        )
        use_browser = st.checkbox(
            "Use browser rendering (Playwright) fallback",
            value=False,
            key="intel_use_browser",
        )

    st.divider()

    if st.button(
        "Start Multi-Store Intelligence",
        type="primary",
        use_container_width=True,
        key="intel_start_btn",
    ):
        configs, validation_errors = StoreManager.build_store_configs(
            client_url=client_url,
            client_limit=int(client_limit),
            competitors=competitors,
            job_prefix=job_prefix,
            resume=resume,
            use_browser=use_browser,
            strict_shopify_check=strict_shopify,
        )

        if validation_errors:
            for err in validation_errors:
                st.error(err)
            return

        overall_bar = st.progress(0)
        stage_text = st.empty()
        stores_placeholder = st.empty()

        store_states = {
            cfg.store_id: {
                "role": cfg.store_role,
                "domain": cfg.store_domain,
                "url": cfg.store_url,
                "requested": cfg.product_limit,
                "extracted": 0,
                "status": "pending",
                "message": "",
            }
            for cfg in configs
        }
        _render_store_progress_grid(stores_placeholder, store_states)

        def on_store_update(job_res, idx, total):
            store_states[job_res.store_id] = {
                "role": job_res.store_role,
                "domain": job_res.store_domain,
                "url": job_res.store_url,
                "requested": job_res.requested_limit,
                "extracted": job_res.extracted_count,
                "status": job_res.status,
                "message": job_res.error_message or "",
            }
            _render_store_progress_grid(stores_placeholder, store_states)
            if total > 0:
                pct = min(max(int((idx / total) * 60), 5), 65)
                overall_bar.progress(pct)

        def on_product_progress(cfg, current, total, message):
            st_info = store_states.get(cfg.store_id)
            if st_info:
                st_info["extracted"] = current
                st_info["status"] = "running"
                st_info["message"] = message
                _render_store_progress_grid(stores_placeholder, store_states)

        def on_stage(msg, pct):
            stage_text.info(msg)
            overall_bar.progress(min(max(int(pct), 0), 100))

        runner = AgencyScraper()
        try:
            intel_result, workbook_paths = runner.run_multi_store_intelligence(
                client_url=client_url,
                competitors=competitors,
                client_limit=int(client_limit),
                job_prefix=job_prefix,
                resume=resume,
                use_browser=use_browser,
                strict_shopify_check=strict_shopify,
                on_store_update=on_store_update,
                on_product_progress=on_product_progress,
                on_stage=on_stage,
            )
            st.session_state["intel_last_run"] = {
                "result": intel_result,
                "paths": workbook_paths,
            }
            overall_bar.progress(100)
            stage_text.success("Multi-store intelligence run complete.")
        except Exception as exc:
            logger.exception("Multi-store intelligence job failed.")
            stage_text.error(f"Multi-store extraction failed: {exc}")
        finally:
            runner.close()

    last_run = st.session_state.get("intel_last_run")
    if last_run:
        _render_review_and_downloads(last_run["result"], last_run["paths"])
