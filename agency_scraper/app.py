from io import BytesIO
import logging
from urllib.parse import urlparse

import pandas as pd
import streamlit as st

from exporters.formatter import prepare_export_dataframe
from main import AgencyScraper

logger = logging.getLogger(__name__)


# --------------------------------------------------
# PAGE CONFIGURATION
# --------------------------------------------------

st.set_page_config(
    page_title="Agency Data Scraper",
    page_icon="🔎",
    layout="wide",
)

st.title("Agency Data Scraper")

st.caption(
    "Extract, clean, validate, and export structured website data."
)


# --------------------------------------------------
# HELPER FUNCTIONS
# --------------------------------------------------

def validate_url(url):
    if not url:
        return False

    try:
        parsed = urlparse(url.strip())
        return (
            parsed.scheme in ("http", "https")
            and bool(parsed.netloc)
        )
    except Exception:
        return False


def create_download_files(records):
    dataframe = prepare_export_dataframe(records)

    csv_data = dataframe.to_csv(
        index=False,
        encoding="utf-8-sig",
    ).encode("utf-8-sig")

    excel_buffer = BytesIO()
    with pd.ExcelWriter(excel_buffer, engine="openpyxl") as writer:
        dataframe.to_excel(
            writer,
            index=False,
            sheet_name="Extracted Data",
        )
    excel_data = excel_buffer.getvalue()

    return dataframe, csv_data, excel_data


def display_stats(stats):
    if not stats:
        return

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Discovered", int(stats.get("discovered", 0)))
    col2.metric("Extracted", int(stats.get("extracted", 0)))
    col3.metric("Skipped", int(stats.get("skipped", 0)))
    col4.metric("Failed", int(stats.get("failed", 0)))

    if stats.get("rate_limited"):
        retry_after = stats.get("retry_after")
        retry_note = (
            f" (server Retry-After: {retry_after:.0f}s)"
            if retry_after is not None
            else ""
        )
        st.warning(
            f"Rate limit (HTTP 429) encountered{retry_note}. "
            "Extraction paused safely and preserved already extracted data. "
            "You can resume this job later."
        )

    if stats.get("access_restricted"):
        st.warning(
            "Target website restricted access (HTTP 401/403). "
            "Partial results (if any) were preserved."
        )

    source_diag = stats.get("source_diagnostics")
    if isinstance(source_diag, dict) and source_diag:
        with st.expander("Extraction Source Diagnostics"):
            for source_name, outcome in source_diag.items():
                st.write(f"**{source_name}**: {outcome}")


def display_results(records, filename, stats=None):
    display_stats(stats)

    if not records:
        st.warning("No records were extracted.")
        return

    dataframe, csv_data, excel_data = create_download_files(records)

    st.success(f"Extraction completed: {len(records)} records.")

    st.subheader("Extracted Data")

    st.dataframe(dataframe, use_container_width=True)

    col1, col2 = st.columns(2)

    with col1:
        st.download_button(
            label="Download CSV",
            data=csv_data,
            file_name=f"{filename}.csv",
            mime="text/csv",
            use_container_width=True,
        )

    with col2:
        st.download_button(
            label="Download Excel",
            data=excel_data,
            file_name=f"{filename}.xlsx",
            mime=(
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            use_container_width=True,
        )


# --------------------------------------------------
# SIDEBAR
# --------------------------------------------------

st.sidebar.header("Extraction Settings")

scrape_type = st.sidebar.selectbox(
    "Select extraction type",
    [
        "Shopify Products",
        "Multi-Store Intelligence",
        "E-commerce Products",
        "Business Listings",
    ],
)

if scrape_type == "Multi-Store Intelligence":
    from multi_store_ui import render_multi_store_intelligence_ui

    render_multi_store_intelligence_ui()
    st.stop()


# --------------------------------------------------
# COMMON SETTINGS
# --------------------------------------------------

url = st.text_input(
    "Website URL",
    placeholder="https://example.com",
)

use_browser = False
selectors = {}
job_name = "shopify_extraction"
resume = True
max_products = 250
max_records = 250
platform = "Auto Detect"


# --------------------------------------------------
# SHOPIFY SETTINGS
# --------------------------------------------------

if scrape_type == "Shopify Products":

    st.subheader("Shopify Extraction Settings")

    max_products = st.number_input(
        "Maximum products",
        min_value=1,
        max_value=10000,
        value=250,
        step=50,
    )

    job_name = st.text_input(
        "Job name",
        value="shopify_extraction",
    )

    extraction_mode = st.radio(
        "Extraction mode",
        [
            "Start fresh extraction",
            "Resume previous extraction",
        ],
    )

    resume = extraction_mode == "Resume previous extraction"

    use_browser = st.checkbox(
        "Use browser rendering (Playwright) for public HTML pages"
    )


# --------------------------------------------------
# GENERAL E-COMMERCE SETTINGS
# --------------------------------------------------

elif scrape_type == "E-commerce Products":

    st.subheader("E-commerce Extraction Settings")

    max_products = st.number_input(
        "Maximum products",
        min_value=1,
        max_value=10000,
        value=250,
        step=50,
    )

    platform = st.selectbox(
        "E-commerce platform",
        [
            "Auto Detect",
            "Shopify",
            "WooCommerce",
            "Magento",
            "BigCommerce",
            "Generic",
        ],
    )

    use_browser = st.checkbox(
        "Use browser rendering (Playwright)"
    )

    col_j1, col_j2 = st.columns(2)
    with col_j1:
        job_name = st.text_input(
            "Job name (for checkpoint/resume)",
            value="ecommerce_extraction",
        )
    with col_j2:
        ecom_mode = st.radio(
            "Extraction mode",
            [
                "Start fresh extraction",
                "Resume previous extraction",
            ],
            horizontal=True,
        )
        resume = ecom_mode == "Resume previous extraction"

    st.markdown("### Product CSS Selectors (Optional)")

    st.caption(
        "Enter CSS selectors only if you want custom DOM extraction. "
        "Leave Product container selector empty for automatic platform extraction."
    )

    selectors["product_container"] = st.text_input(
        "Product container selector",
        placeholder=".product-card",
    )

    selector_fields = {
        "product_name": ("Product name", ".product-title"),
        "product_url": ("Product URL", "a"),
        "price": ("Price", ".price"),
        "compare_at_price": ("Compare-at price", ".old-price"),
        "image": ("Product image", "img"),
        "sku": ("SKU", ".sku"),
        "description": ("Description", ".description"),
        "next_page": ("Next page selector (optional)", ""),
    }

    for field, (label, default_value) in selector_fields.items():
        selectors[field] = st.text_input(
            label,
            value=default_value,
        )


# --------------------------------------------------
# BUSINESS LISTINGS SETTINGS
# --------------------------------------------------

elif scrape_type == "Business Listings":

    st.subheader("Business Listing Extraction Settings")

    col_b1, col_b2 = st.columns(2)
    with col_b1:
        max_records = st.number_input(
            "Maximum business records",
            min_value=1,
            max_value=10000,
            value=250,
            step=25,
        )
    with col_b2:
        use_browser = st.checkbox(
            "Use browser rendering (Playwright)"
        )

    st.markdown("### Business CSS Selectors")

    st.caption(
        "Configure the listing container and fields. "
        "Supports text and HTML attributes such as href, src, content, and data-*."
    )

    selectors["business_container"] = st.text_input(
        "Business container selector",
        placeholder=".business-card",
    )

    selectors["next_page"] = st.text_input(
        "Next page selector (optional)",
        placeholder="a.next",
    )

    business_fields = {
        "name": ("Business name", ".business-name", ""),
        "website": ("Website", "a.website", "href"),
        "email": ("Email", ".email", ""),
        "phone": ("Phone", ".phone", ""),
        "address": ("Address", ".address", ""),
        "category": ("Category", ".category", ""),
        "description": ("Description", ".description", ""),
        "business_url": ("Business profile URL", "a", "href"),
    }

    selectors["fields"] = {}

    for field, (label, default_selector, default_attribute) in business_fields.items():
        with st.expander(label):
            css_selector = st.text_input(
                f"{label} CSS selector",
                value=default_selector,
                key=f"business_selector_{field}",
            )

            attribute = st.text_input(
                f"{label} HTML attribute (optional)",
                value=default_attribute,
                key=f"business_attribute_{field}",
            )

            if css_selector.strip():
                field_config = {"selector": css_selector.strip()}
                if attribute.strip():
                    field_config["attribute"] = attribute.strip()
                selectors["fields"][field] = field_config

    with st.expander("Additional Custom Fields"):
        custom_field_count = st.number_input(
            "Number of custom fields",
            min_value=0,
            max_value=10,
            value=0,
            step=1,
        )
        for idx in range(int(custom_field_count)):
            c1, c2, c3 = st.columns(3)
            with c1:
                c_name = st.text_input(
                    f"Custom field {idx + 1} name",
                    key=f"custom_field_name_{idx}",
                    placeholder="rating",
                )
            with c2:
                c_sel = st.text_input(
                    f"Custom field {idx + 1} CSS selector",
                    key=f"custom_field_sel_{idx}",
                    placeholder=".rating",
                )
            with c3:
                c_attr = st.text_input(
                    f"Custom field {idx + 1} attribute (optional)",
                    key=f"custom_field_attr_{idx}",
                    placeholder="data-rating",
                )
            if c_name.strip() and c_sel.strip():
                cfg = {"selector": c_sel.strip()}
                if c_attr.strip():
                    cfg["attribute"] = c_attr.strip()
                selectors["fields"][c_name.strip()] = cfg


# --------------------------------------------------
# EXTRACTION BUTTON
# --------------------------------------------------

st.divider()

if st.button(
    "Start Extraction",
    type="primary",
    use_container_width=True,
):

    if not validate_url(url):
        st.error(
            "Enter a valid website URL starting with "
            "http:// or https://."
        )

    elif scrape_type == "Shopify Products" and not job_name.strip():
        st.error("Enter a valid job name.")

    elif (
        scrape_type == "E-commerce Products"
        and selectors.get("product_container", "").strip()
        and not any(
            selectors.get(field, "").strip()
            for field in (
                "product_name",
                "product_url",
                "price",
                "image",
                "sku",
                "description",
            )
        )
    ):
        st.error(
            "Provide at least one product field selector "
            "or clear the product container selector "
            "to use automatic extraction."
        )

    elif (
        scrape_type == "Business Listings"
        and (
            not selectors["business_container"].strip()
            or not selectors["fields"]
        )
    ):
        st.error(
            "Business extraction requires a business "
            "container selector and at least one field selector."
        )

    else:
        scraper = None
        progress_bar = st.progress(0)
        status_text = st.empty()

        def on_progress(current, total, message=""):
            if total and total > 0:
                pct = min(max(int((current / total) * 100), 0), 100)
                progress_bar.progress(pct)
            if message:
                status_text.info(message)

        try:
            scraper = AgencyScraper()
            status_text.info("Starting extraction...")

            # ------------------------------------------
            # SHOPIFY
            # ------------------------------------------
            if scrape_type == "Shopify Products":
                records = scraper.scrape_shopify(
                    url=url.strip(),
                    output_format="csv",
                    max_products=int(max_products),
                    job_name=job_name.strip(),
                    resume=resume,
                    progress_callback=on_progress,
                    use_browser=use_browser,
                )
                if records:
                    scraper.export_data(records, "shopify_products", "xlsx")
                filename = "shopify_products"

            # ------------------------------------------
            # GENERAL E-COMMERCE
            # ------------------------------------------
            elif scrape_type == "E-commerce Products":
                selected_platform = (
                    None
                    if platform == "Auto Detect"
                    else platform.lower()
                )

                custom_selectors = (
                    selectors
                    if selectors["product_container"].strip()
                    else None
                )

                records = scraper.scrape_ecommerce(
                    url=url.strip(),
                    selectors=custom_selectors,
                    use_browser=use_browser,
                    max_products=int(max_products),
                    platform=selected_platform,
                    output_format="csv",
                    filename="ecommerce_products",
                    job_name=job_name.strip() or None,
                    resume=resume,
                    progress_callback=on_progress,
                )
                if records:
                    scraper.export_data(records, "ecommerce_products", "xlsx")
                filename = "ecommerce_products"

            # ------------------------------------------
            # BUSINESS LISTINGS
            # ------------------------------------------
            else:
                raw_records = scraper.scrape_businesses(
                    url=url.strip(),
                    selectors=selectors,
                    use_browser=use_browser,
                    max_records=int(max_records),
                    progress_callback=on_progress,
                )

                records = scraper.process_data(raw_records)
                filename = "business_leads"

                if records:
                    scraper.export_data(records, filename, "csv")
                    scraper.export_data(records, filename, "xlsx")

            progress_bar.progress(100)
            status_text.empty()

            # ------------------------------------------
            # DISPLAY AND DOWNLOAD
            # ------------------------------------------
            if records:
                display_results(
                    records,
                    filename,
                    stats=scraper.last_run_stats,
                )
            else:
                display_stats(scraper.last_run_stats)
                st.warning(
                    "No valid records were returned. "
                    "Check logs/scraper.log and target website response."
                )

        except Exception as error:
            logger.exception("Extraction failed.")
            progress_bar.empty()
            status_text.empty()
            st.error(
                f"Extraction stopped with an error: {error}. "
                "See logs/scraper.log for detailed diagnostics."
            )

        finally:
            if scraper is not None:
                scraper.close()
