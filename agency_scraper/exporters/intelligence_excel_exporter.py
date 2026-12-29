import logging
import os
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional

import openpyxl
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

import config
from exporters.formatter import ILLEGAL_EXCEL_CHARS_RE
from intelligence.models import IntelligenceResult, StoreJobResult
from intelligence.products_to_add import (
    PRICEYE_PLAN_TEXT,
    RANKING_HONESTY_NOTE,
    SALES_DATA_NOTE,
    SHOPIFY_IMPORT_COLUMNS,
    build_monitoring_dashboard,
    build_products_to_add,
    build_shopify_import_rows,
)

logger = logging.getLogger(__name__)


class IntelligenceExcelExporter:
    """
    Generates the three customer-ready multi-store intelligence Excel workbooks:
      1. Client_Store_Data.xlsx
      2. Competitor_Stores_Data.xlsx
      3. Ecommerce_Intelligence_Report.xlsx
    """

    FONT_NAME = "Calibri"
    AGENCY_NAME = "PriceEye"  # P0 v3: client-facing brand for cover sheets
    PLAN_PRICE_USD = config.PRICEYE_PLAN_PRICE_USD  # $100/month (Umer, 2026-11-26)
    PLAN_TEXT = PRICEYE_PLAN_TEXT
    HEADER_FILL = PatternFill("solid", fgColor="1F3864")
    SECTION_FILL = PatternFill("solid", fgColor="D9E1F2")
    ZEBRA_FILL = PatternFill("solid", fgColor="F7F9FC")
    GREEN_FILL = PatternFill("solid", fgColor="E2EFDA")
    RED_FILL = PatternFill("solid", fgColor="FCE4D6")
    AMBER_FILL = PatternFill("solid", fgColor="FFF2CC")

    HEADER_FONT = Font(name=FONT_NAME, size=11, bold=True, color="FFFFFF")
    TITLE_FONT = Font(name=FONT_NAME, size=14, bold=True, color="1F3864")
    SUBTITLE_FONT = Font(name=FONT_NAME, size=10, italic=True, color="4A5568")
    SECTION_FONT = Font(name=FONT_NAME, size=11, bold=True, color="1F3864")
    BODY_FONT = Font(name=FONT_NAME, size=10, color="1A202C")
    BOLD_FONT = Font(name=FONT_NAME, size=10, bold=True, color="1A202C")
    LINK_FONT = Font(name=FONT_NAME, size=10, color="0563C1", underline="single")

    THIN_SIDE = Side(style="thin", color="D9E1F2")
    CELL_BORDER = Border(
        left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE
    )

    PRICE_COLUMNS = {
        "price",
        "price_usd",
        "compare_at_price",
        "price_min",
        "price_max",
        "variant_price",
        "variant_compare_at_price",
        "client_price",
        "competitor_price",
        "client_compare_at_price",
        "competitor_compare_at_price",
        "client_price_min",
        "client_price_max",
        "competitor_price_min",
        "competitor_price_max",
        "absolute_price_diff",
        "available_price",
    }
    PCT_COLUMNS = {
        "percentage_price_diff",
        "extraction_completion_pct",
        "usable_valid_pct",
        "missing_titles_pct",
        "missing_urls_pct",
        "missing_prices_pct",
        "missing_vendors_pct",
        "missing_images_pct",
        "missing_skus_pct",
        "missing_currencies_pct",
        "with_variants_pct",
        "validated_pct",
        "warning_pct",
        "incomplete_pct",
        "invalid_pct",
    }
    URL_COLUMNS = {
        "product_url",
        "source_url",
        "store_url",
        "competitor_url",
        "client_url",
        "client_product_url",
        "competitor_product_url",
        "main_image",
        "image_url",
    }

    def __init__(self, output_dir=None, package="Starter"):
        self.output_dir = Path(
            config.OUTPUT_DIR if output_dir is None else output_dir
        )
        # PriceEye package (config.PRICEYE_PACKAGES): the cover sheet shows
        # the client's package name + price. Default Starter ($100/month).
        self.package = config.get_priceeye_package(package)

    @staticmethod
    def _clean_text(value: Any) -> Any:
        if value is None:
            return ""
        if isinstance(value, bool):
            return "Yes" if value else "No"
        if isinstance(value, (int, float)):
            if isinstance(value, float) and value != value:
                return ""
            return value
        if isinstance(value, list):
            if not value:
                return ""
            text = " | ".join(str(x) for x in value if x not in (None, ""))
            return ILLEGAL_EXCEL_CHARS_RE.sub("", text)
        text = str(value)
        return ILLEGAL_EXCEL_CHARS_RE.sub("", text)

    @classmethod
    def _is_http_url(cls, val: Any) -> bool:
        return isinstance(val, str) and (
            val.startswith("http://") or val.startswith("https://")
        )

    def _save_workbook_atomic(self, wb: openpyxl.Workbook, filename: str) -> str:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        target = self.output_dir / filename
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.stem}_",
            suffix=".tmp.xlsx",
            dir=str(self.output_dir),
        )
        try:
            os.close(fd)
            wb.save(tmp_name)
            os.replace(tmp_name, target)
        except Exception:
            if os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass
            raise
        logger.info("Generated intelligence workbook: %s", target)
        return str(target)

    def _write_summary_sheet(
        self,
        wb: openpyxl.Workbook,
        sheet_title: str,
        banner_title: str,
        subtitle: str,
        sections: List[tuple],
    ):
        ws = wb.create_sheet(title=sheet_title[:31])
        ws.views.sheetView[0].showGridLines = True

        ws.cell(row=1, column=1, value=banner_title).font = self.TITLE_FONT
        ws.cell(row=2, column=1, value=self._clean_text(subtitle)).font = self.SUBTITLE_FONT

        row_idx = 4
        for section_title, kv_rows in sections:
            hdr = ws.cell(row=row_idx, column=1, value=section_title)
            hdr.font = self.SECTION_FONT
            hdr.fill = self.SECTION_FILL
            hdr2 = ws.cell(row=row_idx, column=2, value="")
            hdr2.fill = self.SECTION_FILL
            row_idx += 1

            for label, val in kv_rows:
                c1 = ws.cell(row=row_idx, column=1, value=self._clean_text(label))
                c1.font = self.BOLD_FONT
                c1.border = self.CELL_BORDER
                cleaned_val = self._clean_text(val)
                c2 = ws.cell(row=row_idx, column=2, value=cleaned_val)
                c2.font = self.BODY_FONT
                c2.border = self.CELL_BORDER
                c2.alignment = Alignment(wrap_text=True, vertical="top")
                if self._is_http_url(cleaned_val):
                    c2.hyperlink = cleaned_val
                    c2.font = self.LINK_FONT
                row_idx += 1
            row_idx += 1

        ws.column_dimensions["A"].width = 38
        ws.column_dimensions["B"].width = 78
        ws.freeze_panes = "A4"
        return ws

    def _write_table_sheet(
        self,
        wb: openpyxl.Workbook,
        sheet_title: str,
        banner_title: str,
        columns: List[tuple],
        rows: List[Dict[str, Any]],
        conditional_diff_col_key: Optional[str] = None,
        empty_note: Optional[str] = None,  # P0 v3: explanation shown when a sheet is legitimately empty
    ):
        """
        columns: list of (key, display_header)
        """
        ws = wb.create_sheet(title=sheet_title[:31])
        ws.views.sheetView[0].showGridLines = True

        ws.cell(row=1, column=1, value=banner_title).font = self.TITLE_FONT
        ws.cell(
            row=2,
            column=1,
            value=f"Records: {len(rows)}",
        ).font = self.SUBTITLE_FONT
        # P0 v3: an empty sheet must explain why instead of looking broken.
        if not rows and empty_note:
            note = ws.cell(row=3, column=1, value=empty_note)
            note.font = self.SUBTITLE_FONT
            note.alignment = Alignment(wrap_text=True, vertical="top")

        header_row = 4
        for col_idx, (key, header) in enumerate(columns, start=1):
            cell = ws.cell(row=header_row, column=col_idx, value=header)
            cell.font = self.HEADER_FONT
            cell.fill = self.HEADER_FILL
            cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            cell.border = self.CELL_BORDER
        ws.row_dimensions[header_row].height = 24

        max_widths = {i: len(hdr) for i, (_, hdr) in enumerate(columns, start=1)}

        for r_offset, item in enumerate(rows, start=1):
            r_num = header_row + r_offset
            use_zebra = (r_offset % 2 == 0)
            for col_idx, (key, _) in enumerate(columns, start=1):
                raw_val = item.get(key)
                val = self._clean_text(raw_val)
                cell = ws.cell(row=r_num, column=col_idx, value=val)
                cell.font = self.BODY_FONT
                cell.border = self.CELL_BORDER
                cell.alignment = Alignment(vertical="top", wrap_text=False)
                if use_zebra:
                    cell.fill = self.ZEBRA_FILL

                if key in self.URL_COLUMNS and self._is_http_url(val):
                    cell.hyperlink = val
                    cell.font = self.LINK_FONT
                elif key in self.PRICE_COLUMNS and isinstance(val, (int, float)):
                    cell.number_format = "#,##0.00"
                    cell.alignment = Alignment(horizontal="right", vertical="top")
                elif key in self.PCT_COLUMNS and isinstance(val, (int, float)):
                    cell.number_format = '0.00"%"'
                    cell.alignment = Alignment(horizontal="right", vertical="top")
                elif isinstance(val, int) and not isinstance(val, bool):
                    cell.number_format = "#,##0"
                    cell.alignment = Alignment(horizontal="right", vertical="top")

                val_len = len(str(val)) if val not in (None, "") else 0
                if val_len > max_widths[col_idx]:
                    max_widths[col_idx] = val_len

        last_col_letter = get_column_letter(max(1, len(columns)))
        last_row = max(header_row, header_row + len(rows))
        ws.freeze_panes = f"A{header_row + 1}"
        ws.auto_filter.ref = f"A{header_row}:{last_col_letter}{last_row}"

        for col_idx in range(1, len(columns) + 1):
            width = min(max(max_widths[col_idx] + 4, 14), 50)
            ws.column_dimensions[get_column_letter(col_idx)].width = width

        if conditional_diff_col_key and rows:
            for col_idx, (key, _) in enumerate(columns, start=1):
                if key == conditional_diff_col_key:
                    col_let = get_column_letter(col_idx)
                    rng = f"{col_let}{header_row + 1}:{col_let}{last_row}"
                    ws.conditional_formatting.add(
                        rng,
                        CellIsRule(
                            operator="lessThan",
                            formula=["0"],
                            fill=self.RED_FILL,
                        ),
                    )
                    ws.conditional_formatting.add(
                        rng,
                        CellIsRule(
                            operator="greaterThan",
                            formula=["0"],
                            fill=self.GREEN_FILL,
                        ),
                    )
                    break

        return ws

    @staticmethod
    def _flatten_variants(products: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for p in products:
            variants = p.get("variants") or []
            for v in variants:
                rows.append(
                    {
                        "store_name": p.get("store_name"),
                        "store_domain": p.get("store_domain"),
                        "product_id": p.get("product_id"),
                        "product_title": p.get("title"),
                        "product_url": p.get("product_url"),
                        "variant_id": v.get("variant_id"),
                        "variant_title": v.get("title"),
                        "sku": v.get("sku"),
                        "barcode": v.get("barcode"),
                        "variant_price": v.get("price"),
                        "variant_compare_at_price": v.get("compare_at_price"),
                        "currency": v.get("currency") or p.get("currency"),
                        "available": v.get("available"),
                        "options": (
                            ", ".join(f"{k}: {val}" for k, val in v["options"].items())
                            if isinstance(v.get("options"), dict) and v["options"]
                            else ""
                        ),
                    }
                )
        return rows

    @staticmethod
    def _quality_report_rows(reports: List[Any]) -> List[Dict[str, Any]]:
        rows = []
        for qr in reports:
            pct = qr.percentages or {}
            rows.append(
                {
                    "store_domain": qr.store_domain,
                    "store_name": qr.store_name,
                    "store_role": qr.store_role,
                    "requested_limit": qr.requested_limit,
                    "products_extracted": qr.products_extracted,
                    "missing_requested_records": qr.missing_requested_records,
                    "extraction_completion_pct": qr.extraction_completion_pct,
                    "unique_products": qr.unique_products,
                    "duplicates_removed": qr.duplicates_removed,
                    "validated_records": qr.validated_records,
                    "warning_records": qr.warning_records,
                    "valid_usable_records": qr.valid_usable_records,
                    "usable_valid_pct": pct.get("usable_valid_pct", 0.0),
                    "incomplete_records": qr.incomplete_records,
                    "invalid_records": qr.invalid_records,
                    "missing_titles": qr.missing_titles,
                    "missing_urls": qr.missing_urls,
                    "missing_prices": qr.missing_prices,
                    "missing_prices_pct": pct.get("missing_prices_pct", 0.0),
                    "missing_vendors": qr.missing_vendors,
                    "missing_vendors_pct": pct.get("missing_vendors_pct", 0.0),
                    "missing_images": qr.missing_images,
                    "missing_images_pct": pct.get("missing_images_pct", 0.0),
                    "missing_skus": qr.missing_skus,
                    "with_variants": qr.with_variants,
                    "with_variants_pct": pct.get("with_variants_pct", 0.0),
                }
            )
        return rows

    @staticmethod
    @staticmethod
    def _report_currencies(result: IntelligenceResult) -> str:
        """Dominant currency per store, e.g. 'packershoes.com: USD; bdgastore.com: USD'."""
        per_store = {}
        client_curr = sorted({(p.get("currency") or "").upper() for p in result.standardized_client_products if p.get("currency")})
        per_store[result.client_store.store_domain] = client_curr or ["unknown"]
        for comp in result.competitor_stores:
            comp_curr = sorted({(p.get("currency") or "").upper() for p in result.standardized_competitor_products if p.get("store_domain") == comp.store_domain and p.get("currency")})
            per_store[comp.store_domain] = comp_curr or ["unknown"]
        return "; ".join(f"{dom}: {', '.join(vals)}" for dom, vals in per_store.items())

    def _write_cover_sheet(self, wb: openpyxl.Workbook, result: IntelligenceResult, workbook_title: str) -> None:
        """P0 v3: client-facing cover sheet on every workbook."""
        cs = result.client_store
        cat = result.catalog_summary
        ps = result.price_summary
        total_unique = len(result.standardized_client_products) + len(result.standardized_competitor_products)
        valid_usable = sum(
            qr.valid_usable_records for qr in result.quality_reports.values()
        )
        sections = [
            (
                "Prepared By",
                [
                    ("Agency", self.AGENCY_NAME),
                    ("Prepared For (Client)", f"{cs.store_name} ({cs.store_domain})"),
                    ("Report Date (UTC)", result.generated_at),
                    ("Workbook", workbook_title),
                ],
            ),
            (
                "PriceEye Plan",
                [
                    ("Package", f"{self.package['name']} — {self.package['price_text']}"),
                    ("Plan", f"{self.package['name']} package — {self.package['price_text']}"),
                    ("Price", f"${self.PLAN_PRICE_USD}/month" if self.package["price_usd_per_month"] else self.package["price_text"]),
                    ("What's Included", "; ".join(self.package["services"])),
                    ("Ad Spend", config.PRICEYE_AD_SPEND_RULE),
                ],
            ),
            (
                "Scope",
                [
                    ("Client Store", f"{cs.store_name} — {cs.store_url}"),
                    ("Competitor Stores", ", ".join(c.store_domain for c in result.competitor_stores) or "None"),
                    ("Requested Product Limit Per Store", str(cs.requested_limit)),
                    ("Currencies Observed (Pinned: USD)", self._report_currencies(result)),
                    ("Data Source", "Public Shopify storefront catalog data (products.json), collected at the client's request for competitive analysis."),
                ],
            ),
            (
                "Headline Results",
                [
                    ("Total Unique Products Analyzed", total_unique),
                    ("Exact Matches", cat.get("exact_matches", 0)),
                    ("Probable Matches (Review)", cat.get("probable_matches", 0)),
                    ("Possible Matches (Review)", cat.get("possible_matches", 0)),
                    ("Comparable Matched Prices", ps.get("comparable_count", 0)),
                    ("Valid Usable Records", valid_usable),
                    ("Currency Mismatch", "YES — see Executive Summary / review warnings" if cat.get("currency_mismatch") else "No"),
                ],
            ),
            (
                "How To Read This Report",
                [
                    ("Matched Products", "Exact and Probable matches are the reliable pairs; Possible matches need human review before any client decision."),
                    ("Price Differences", "Only matched pairs with positive prices in the SAME currency are compared. Different currencies are never converted or guessed."),
                    ("Catalog Opportunities", "Competitor-only products are review candidates, not proven demand — they do not measure sales, revenue, or customer demand."),
                    ("Categories", "Category comparisons use canonical categories mapped from raw store labels; label differences are not assortment gaps by themselves."),
                ],
            ),
        ]
        self._write_summary_sheet(
            wb,
            "Cover",
            f"{workbook_title} — {self.AGENCY_NAME}",
            f"Prepared for {cs.store_name} ({cs.store_domain}) | Generated: {result.generated_at}",
            sections,
        )

    # ------------------------------------------------------------------
    # PriceEye features (2026-11-26): Products To Add + Monitoring Dashboard
    # ------------------------------------------------------------------
    def _advice_rows(self, result: IntelligenceResult) -> List[Dict[str, Any]]:
        rows = getattr(result, "products_to_add", None)
        if rows:
            return rows
        return build_products_to_add(
            result.potential_opportunities,
            result.standardized_client_products,
            result.standardized_competitor_products,
        )

    def _dashboard(self, result: IntelligenceResult, advice_rows) -> Dict[str, Any]:
        dash = getattr(result, "monitoring_dashboard", None)
        if dash:
            return dash
        return build_monitoring_dashboard(
            result.price_summary,
            result.catalog_summary,
            result.price_comparisons,
            result.potential_catalog_gaps,
            advice_rows,
        )

    def export_products_to_add_workbook(
        self,
        result: IntelligenceResult,
        filename: str = "Products_To_Add_Advice.xlsx",
    ) -> str:
        """Separate advice file: proxy-ranked products the client could add.

        Built ONLY from real competitor data in this run. No sales figures
        exist in public Shopify data, so none are claimed — see the ranking
        note on every sheet.
        """
        advice = self._advice_rows(result)
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        self._write_cover_sheet(wb, result, "Products To Add — Advice")

        how_sections = [
            (
                "What This File Is",
                [
                    ("Purpose", "Products your competitors sell that you do not — ranked so you can decide what to add next."),
                    ("Ranking", RANKING_HONESTY_NOTE),
                    ("Products Listed", f"Top {len(advice)} of {len(result.potential_opportunities or [])} vetted competitor-only products in this run."),
                    ("Plan", f"{self.PLAN_TEXT} — this advice file is included with each monthly report."),
                ],
            ),
            (
                "One-Click Upload — How To Add These Products",
                [
                    ("Step 1", "Open the companion file Products_To_Add_Advice.csv (same folder as this workbook)."),
                    ("Step 2", "In Shopify Admin go to Products, then Import."),
                    ("Step 3", "Upload Products_To_Add_Advice.csv. Shopify creates one product per Handle, with its real variants, prices and images."),
                    ("Step 4 — IMPORTANT", "Set your own stock quantities and check each Handle before importing — stock quantities are left BLANK in the CSV on purpose and Handles are the competitors' Handles. Review prices and margins first."),
                    ("What Is In The CSV", "Real competitor data only: Handle, Title, Vendor, Type, Tags, variant SKUs, variant prices, barcodes and image URLs. Nothing is invented."),
                ],
            ),
        ]
        self._write_summary_sheet(
            wb,
            "How To Use",
            "Products To Add — Advice",
            f"Client: {result.client_store.store_domain} | Generated: {result.generated_at}",
            how_sections,
        )

        advice_cols = [
            ("rank", "Rank"),
            ("tier_label", "Recommendation Tier"),
            ("product_title", "Product Title"),
            ("brand", "Brand"),
            ("canonical_category", "Category"),
            ("price_usd", "Price (USD)"),
            ("price_range", "Price Across Competitors"),
            ("currency", "Currency"),
            ("competitor_stores", "Sold By (Competitors)"),
            ("competitor_count", "Competitor Count"),
            ("availability", "Availability"),
            ("why_recommended", "Why Recommended"),
            ("ai_advice", "AI Advice (Gemini — grounded in this row's real data)"),
            ("ai_advice_source", "AI Advice Source"),
            ("product_url", "Competitor Product URL"),
            ("image_url", "Image URL"),
            ("handle", "Shopify Handle (for CSV import)"),
            ("sku", "SKU"),
            ("gtin", "GTIN / Barcode"),
        ]
        self._write_table_sheet(
            wb,
            "Products To Add",
            "Products To Add — Ranked Advice (Proxy Ranking, Not Sales Data)",
            advice_cols,
            [{k: r.get(k) for k, _ in advice_cols} for r in advice],
            empty_note=(
                "No vetted competitor-only products were found in this run, so "
                "there is nothing to recommend adding. See the Product Opportunity "
                "Analysis sheet in the Intelligence Report."
            ),
        )

        method_sections = [
            (
                "Ranking Method",
                [
                    ("Tier 1", "Same product (same brand + same normalised title) sold by 2+ competitors and missing from the client — strongest signal public catalog data can give."),
                    ("Tier 2", "Sold by 1 competitor in a canonical category the client already sells."),
                    ("Tier 3", "Sold by 1 competitor in an adjacent category — review fit before adding."),
                    ("Within a tier", "In-stock products first, then alphabetical by title. Price is NOT used to rank — a higher price does not mean higher demand."),
                ],
            ),
            (
                "Honest Limits — Read Before Acting",
                [
                    ("No sales data", SALES_DATA_NOTE),
                    ("Not demand proof", "A competitor stocking a product does not prove customers buy it. Check margin, supplier cost and demand before adding."),
                    ("Catalogue cap", f"Each store was extracted up to its requested limit ({result.client_store.requested_limit} products). Products beyond the cap are not in this advice."),
                    ("Human review", "Probable/Possible matches were excluded from matching, but every advised product still needs a human to confirm it is really missing from the client catalogue."),
                ],
            ),
        ]
        self._write_summary_sheet(
            wb,
            "Ranking Method & Limits",
            "Ranking Method & Limits",
            "How the ranking works — and what it cannot prove.",
            method_sections,
        )
        return self._save_workbook_atomic(wb, filename)

    def export_products_to_add_csv(
        self,
        result: IntelligenceResult,
        filename: str = "Products_To_Add_Advice.csv",
    ) -> str:
        """Shopify-ready import CSV, one row per real variant. No invented fields."""
        import csv as _csv

        advice = self._advice_rows(result)
        rows = build_shopify_import_rows(advice)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        target = self.output_dir / filename
        with open(target, "w", newline="", encoding="utf-8-sig") as fh:
            writer = _csv.DictWriter(fh, fieldnames=SHOPIFY_IMPORT_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        logger.info("Generated Products To Add import CSV: %s", target)
        return str(target)

    def _write_monitoring_dashboard_sheet(self, wb: openpyxl.Workbook, result: IntelligenceResult) -> None:
        advice = self._advice_rows(result)
        dash = self._dashboard(result, advice)
        sections = [
            (
                "Client Onboarding Checklist",
                [
                    (item["item"], f"{item['status']} — {item['notes']}")
                    for item in dash["onboarding"]
                ],
            ),
            (
                "Weekly Monitoring Cadence",
                [
                    (item["check"], f"{item['frequency']} — {item['what_happens']}")
                    for item in dash["weekly_cadence"]
                ],
            ),
            (
                "Dashboard Numbers (This Run)",
                [
                    ("Competitor-only products found this run", dash["new_competitor_products_this_run"]),
                    ("Potential catalog opportunities (review)", dash["potential_opportunities"]),
                    ("Top Products To Add listed", len(dash["top_products_to_add"])),
                    ("New products note", dash["new_products_note"]),
                    ("Price changes note", dash["price_changes_note"]),
                ],
            ),
            (
                "Sales Data — Honest Note",
                [("Sales monitoring", dash["sales_data_note"])],
            ),
        ]
        self._write_summary_sheet(
            wb,
            "Monitoring Dashboard",
            "Monitoring Dashboard — Onboarding, Weekly Checks & Results",
            f"Client: {result.client_store.store_domain} | Plan: {self.PLAN_TEXT} | Generated: {result.generated_at}",
            sections,
        )

        pos_cols = [("position", "Price Position"), ("count", "Matched Products")]
        self._write_table_sheet(
            wb, "Price Position", "Matched-Product Price Position (This Run)",
            pos_cols, dash["price_position"],
        )

        gap_cols = [
            ("client_product_title", "Client Product Title"),
            ("competitor_store", "Competitor Store"),
            ("competitor_product_title", "Competitor Product Title"),
            ("client_price", "Client Price"),
            ("competitor_price", "Competitor Price"),
            ("currency", "Currency"),
            ("absolute_price_diff", "Price Gap (Abs)"),
            ("percentage_price_diff", "% Diff (vs Client)"),
            ("price_position", "Price Position"),
        ]
        self._write_table_sheet(
            wb, "Largest Price Gaps", "Largest Current Price Gaps To Watch (Top 10)",
            gap_cols, dash["largest_price_gaps"],
            conditional_diff_col_key="absolute_price_diff",
            empty_note=dash["price_changes_note"],
        )

        top_cols = [
            ("rank", "Rank"),
            ("product_title", "Product Title"),
            ("brand", "Brand"),
            ("canonical_category", "Category"),
            ("price_usd", "Price (USD)"),
            ("competitor_stores", "Sold By"),
            ("tier_label", "Tier"),
        ]
        self._write_table_sheet(
            wb, "Top Products To Add", "Top 5 Products To Add (See Full Advice File)",
            top_cols, dash["top_products_to_add"],
        )

    @staticmethod
    def _metadata_rows(store_results: List[StoreJobResult]) -> List[Dict[str, Any]]:
        rows = []
        for s in store_results:
            rows.append(
                {
                    "store_id": s.store_id,
                    "store_name": s.store_name,
                    "store_domain": s.store_domain,
                    "store_url": s.store_url,
                    "store_role": s.store_role,
                    "platform_detected": s.platform_detected,
                    "requested_limit": s.requested_limit,
                    "extracted_count": s.extracted_count,
                    "status": s.status,
                    "rate_limited": s.rate_limited,
                    "access_restricted": s.access_restricted,
                    "retry_after": s.retry_after,
                    "error_count": s.error_count,
                    "duration_seconds": s.duration_seconds,
                    "started_at": s.started_at,
                    "completed_at": s.completed_at,
                    "resume_job_name": s.resume_job_name,
                    # P0 v3: never leak a server-internal path into a client file;
                    # record only the bare file name.
                    "output_location": Path(s.output_location).name if s.output_location else "",
                    "error_message": s.error_message,
                }
            )
        return rows

    # ------------------------------------------------------------------
    # WORKBOOK 1: Client_Store_Data.xlsx
    # ------------------------------------------------------------------
    def export_client_workbook(
        self, result: IntelligenceResult, filename: str = "Client_Store_Data.xlsx"
    ) -> str:
        wb = openpyxl.Workbook()
        wb.remove(wb.active)

        cs = result.client_store
        c_prods = result.standardized_client_products
        c_qr = result.quality_reports[cs.store_id]

        self._write_cover_sheet(wb, result, "Client Store Data")

        # 1. Executive Summary
        summary_sections = [
            (
                "Store Overview",
                [
                    ("Store Name", cs.store_name),
                    ("Store Domain", cs.store_domain),
                    ("Store URL", cs.store_url),
                    ("Extraction Date (UTC)", result.generated_at),
                    ("Platform Detected", cs.platform_detected),
                    ("Extraction Status", cs.status),
                ],
            ),
            (
                "Catalog, Completeness & Quality Metrics",
                [
                    ("Requested Product Limit", cs.requested_limit),
                    ("Actual Extracted Products", c_qr.products_extracted),
                    ("Missing Requested Records", c_qr.missing_requested_records),
                    ("Extraction Completion %", f"{c_qr.extraction_completion_pct:.2f}%"),
                    ("Unique Products", c_qr.unique_products),
                    ("Valid Usable Records (Validated + Warnings)", c_qr.valid_usable_records),
                    ("Usable Record Rate %", f"{(c_qr.percentages or {}).get('usable_valid_pct', 0.0):.2f}%"),
                    ("Products with Prices", c_qr.unique_products - c_qr.missing_prices),
                    ("Products with Images", c_qr.unique_products - c_qr.missing_images),
                    ("Products with Variants", c_qr.with_variants),
                    ("Validated Records", c_qr.validated_records),
                    ("Valid with Warnings", c_qr.warning_records),
                    ("Incomplete Records", c_qr.incomplete_records),
                    ("Invalid Records", c_qr.invalid_records),
                ],
            ),
            (
                "Important Warnings",
                [
                    (
                        "Review Notice",
                        "; ".join(
                            w for w in result.review_warnings if cs.store_domain in w
                        )
                        or (
                            f"{c_qr.warning_records + c_qr.incomplete_records + c_qr.invalid_records} "
                            "record(s) have warnings or missing optional/price fields."
                            if (c_qr.warning_records + c_qr.incomplete_records + c_qr.invalid_records) > 0
                            else "No critical extraction warnings recorded."
                        ),
                    )
                ],
            ),
        ]
        self._write_summary_sheet(
            wb,
            "Executive Summary",
            f"Client Store Data — {cs.store_name}",
            f"Store: {cs.store_domain} | Generated: {result.generated_at}",
            summary_sections,
        )

        # 2. All Products
        all_prod_cols = [
            ("product_id", "Product ID"),
            ("title", "Product Title"),
            ("vendor", "Vendor"),
            ("product_type", "Category"),
            ("price", "Price"),
            ("compare_at_price", "Compare-at Price"),
            ("price_min", "Min Variant Price"),
            ("price_max", "Max Variant Price"),
            ("currency", "Currency"),
            ("sku", "SKU"),
            ("gtin", "GTIN / Barcode"),
            ("availability", "Availability"),
            ("variant_count", "Variant Count"),
            ("validation_status", "Validation Status"),
            ("product_url", "Product URL"),
            ("main_image", "Main Image URL"),
        ]
        self._write_table_sheet(
            wb, "All Products", f"All Client Products — {cs.store_domain}", all_prod_cols, c_prods
        )

        # 3. Product Variants
        var_cols = [
            ("product_id", "Product ID"),
            ("product_title", "Product Title"),
            ("variant_id", "Variant ID"),
            ("variant_title", "Variant Title"),
            ("sku", "Variant SKU"),
            ("barcode", "Barcode / GTIN"),
            ("variant_price", "Variant Price"),
            ("variant_compare_at_price", "Variant Compare-at Price"),
            ("currency", "Currency"),
            ("available", "Available"),
            ("options", "Options"),
            ("product_url", "Product URL"),
        ]
        self._write_table_sheet(
            wb,
            "Product Variants",
            f"Client Product Variants — {cs.store_domain}",
            var_cols,
            self._flatten_variants(c_prods),
        )

        # 4. Product Details
        detail_cols = [
            ("product_id", "Product ID"),
            ("title", "Product Title"),
            ("handle", "Handle"),
            ("vendor", "Vendor"),
            ("product_type", "Category"),
            ("tags", "Tags"),
            ("description", "Description"),
            ("images", "All Image URLs"),
            ("product_url", "Product URL"),
            ("source_url", "Source URL"),
            ("scraped_at", "Scraped At (UTC)"),
        ]
        self._write_table_sheet(
            wb,
            "Product Details",
            f"Client Product Details — {cs.store_domain}",
            detail_cols,
            c_prods,
        )

        # 5. Data Quality Report
        qr_cols = [
            ("store_domain", "Store Domain"),
            ("requested_limit", "Requested Limit"),
            ("products_extracted", "Extracted"),
            ("missing_requested_records", "Missing Requested"),
            ("extraction_completion_pct", "Extraction Completion %"),
            ("unique_products", "Unique"),
            ("duplicates_removed", "Duplicates Removed"),
            ("validated_records", "Validated"),
            ("warning_records", "Valid With Warnings"),
            ("valid_usable_records", "Valid Usable Records"),
            ("usable_valid_pct", "Usable Valid %"),
            ("incomplete_records", "Incomplete"),
            ("invalid_records", "Invalid"),
            ("missing_titles", "Missing Titles"),
            ("missing_urls", "Missing URLs"),
            ("missing_prices", "Missing Prices"),
            ("missing_prices_pct", "Missing Prices %"),
            ("missing_vendors", "Missing Vendors"),
            ("missing_vendors_pct", "Missing Vendors %"),
            ("missing_images", "Missing Images"),
            ("missing_images_pct", "Missing Images %"),
            ("missing_skus", "Missing SKUs"),
            ("with_variants", "With Variants"),
            ("with_variants_pct", "With Variants %"),
        ]
        self._write_table_sheet(
            wb,
            "Data Quality Report",
            f"Client Data Quality Report — {cs.store_domain}",
            qr_cols,
            self._quality_report_rows([c_qr]),
        )

        # 6. Validation Errors
        err_cols = [
            ("product_id", "Product ID"),
            ("title", "Product Title"),
            ("validation_status", "Status"),
            ("errors", "Validation Errors"),
            ("warnings", "Validation Warnings"),
            ("product_url", "Product URL"),
        ]
        self._write_table_sheet(
            wb,
            "Validation Errors",
            f"Client Validation Errors & Warnings — {cs.store_domain}",
            err_cols,
            c_qr.issues,
        )

        # 7. Extraction Metadata
        meta_cols = [
            ("store_id", "Store ID"),
            ("store_name", "Store Name"),
            ("store_domain", "Store Domain"),
            ("store_url", "Store URL"),
            ("platform_detected", "Platform"),
            ("requested_limit", "Requested Limit"),
            ("extracted_count", "Extracted Count"),
            ("status", "Job Status"),
            ("rate_limited", "Rate Limited"),
            ("access_restricted", "Access Restricted"),
            ("retry_after", "Retry-After (s)"),
            ("error_count", "Error Count"),
            ("duration_seconds", "Duration (s)"),
            ("started_at", "Started At (UTC)"),
            ("completed_at", "Completed At (UTC)"),
            ("resume_job_name", "Checkpoint Job Name"),
            ("output_location", "Raw CSV File"),
            ("error_message", "Notes / Errors"),
        ]
        self._write_table_sheet(
            wb,
            "Extraction Metadata",
            f"Client Extraction Metadata — {cs.store_domain}",
            meta_cols,
            self._metadata_rows([cs]),
        )

        return self._save_workbook_atomic(wb, filename)

    # ------------------------------------------------------------------
    # WORKBOOK 2: Competitor_Stores_Data.xlsx
    # ------------------------------------------------------------------
    def export_competitor_workbook(
        self,
        result: IntelligenceResult,
        filename: str = "Competitor_Stores_Data.xlsx",
    ) -> str:
        wb = openpyxl.Workbook()
        wb.remove(wb.active)

        comps = result.competitor_stores
        comp_prods = result.standardized_competitor_products
        comp_qrs = [result.quality_reports[c.store_id] for c in comps]

        self._write_cover_sheet(wb, result, "Competitor Stores Data")

        # 1. Competitor Summary
        comp_summary_cols = [
            ("competitor_name", "Competitor Name"),
            ("competitor_domain", "Competitor Domain"),
            ("competitor_url", "Store URL"),
            ("platform_detected", "Platform"),
            ("requested_limit", "Requested Limit"),
            ("products_extracted", "Extracted"),
            ("missing_requested_records", "Missing Requested"),
            ("extraction_completion_pct", "Extraction Completion %"),
            ("unique_products", "Unique Products"),
            ("valid_usable_records", "Valid Usable Records"),
            ("extraction_status", "Status"),
            ("exact_matches", "Exact Matches"),
            ("probable_matches", "Probable Matches"),
            ("potential_catalog_gaps", "Competitor-Only Products"),
            ("potential_opportunities_count", "Opportunities (Review)"),
            ("missing_prices", "Missing Prices"),
            ("missing_images", "Missing Images"),
            ("error_message", "Warnings / Errors"),
        ]
        self._write_table_sheet(
            wb,
            "Competitor Summary",
            f"Competitor Stores Summary | Generated: {result.generated_at}",
            comp_summary_cols,
            result.competitor_summaries,
        )

        # 2. All Competitor Products
        all_comp_cols = [
            ("store_name", "Competitor Store"),
            ("store_domain", "Competitor Domain"),
            ("product_id", "Product ID"),
            ("title", "Product Title"),
            ("vendor", "Vendor"),
            ("product_type", "Category"),
            ("price", "Price"),
            ("compare_at_price", "Compare-at Price"),
            ("price_min", "Min Variant Price"),
            ("price_max", "Max Variant Price"),
            ("currency", "Currency"),
            ("sku", "SKU"),
            ("gtin", "GTIN / Barcode"),
            ("availability", "Availability"),
            ("variant_count", "Variant Count"),
            ("validation_status", "Validation Status"),
            ("product_url", "Product URL"),
            ("main_image", "Main Image URL"),
        ]
        self._write_table_sheet(
            wb,
            "All Competitor Products",
            "All Extracted Competitor Products (Retaining Original Store Identity)",
            all_comp_cols,
            comp_prods,
        )

        # 3. Product Variants
        comp_var_cols = [
            ("store_name", "Competitor Store"),
            ("store_domain", "Competitor Domain"),
            ("product_id", "Product ID"),
            ("product_title", "Product Title"),
            ("variant_id", "Variant ID"),
            ("variant_title", "Variant Title"),
            ("sku", "Variant SKU"),
            ("barcode", "Barcode / GTIN"),
            ("variant_price", "Variant Price"),
            ("variant_compare_at_price", "Variant Compare-at Price"),
            ("currency", "Currency"),
            ("available", "Available"),
            ("options", "Options"),
            ("product_url", "Product URL"),
        ]
        self._write_table_sheet(
            wb,
            "Product Variants",
            "Competitor Product Variants",
            comp_var_cols,
            self._flatten_variants(comp_prods),
        )

        # 4. Store-Wise Product Data (sorted by store_domain then title for clean filtering)
        sorted_store_wise = sorted(
            comp_prods,
            key=lambda p: (
                str(p.get("store_domain") or ""),
                str(p.get("title") or ""),
            ),
        )
        store_wise_cols = [
            ("store_domain", "Competitor Domain"),
            ("store_id", "Store ID"),
            ("product_id", "Product ID"),
            ("title", "Product Title"),
            ("vendor", "Vendor"),
            ("product_type", "Category"),
            ("price", "Price"),
            ("currency", "Currency"),
            ("availability", "Availability"),
            ("variant_count", "Variant Count"),
            ("validation_status", "Validation Status"),
            ("product_url", "Product URL"),
        ]
        self._write_table_sheet(
            wb,
            "Store-Wise Product Data",
            "Store-Wise Filterable Competitor Product Catalogs",
            store_wise_cols,
            sorted_store_wise,
        )

        # 5. Data Quality Report
        qr_cols = [
            ("store_domain", "Competitor Domain"),
            ("store_name", "Competitor Name"),
            ("requested_limit", "Requested Limit"),
            ("products_extracted", "Extracted"),
            ("missing_requested_records", "Missing Requested"),
            ("extraction_completion_pct", "Extraction Completion %"),
            ("unique_products", "Unique"),
            ("duplicates_removed", "Duplicates Removed"),
            ("validated_records", "Validated"),
            ("warning_records", "Valid With Warnings"),
            ("valid_usable_records", "Valid Usable Records"),
            ("usable_valid_pct", "Usable Valid %"),
            ("incomplete_records", "Incomplete"),
            ("invalid_records", "Invalid"),
            ("missing_titles", "Missing Titles"),
            ("missing_urls", "Missing URLs"),
            ("missing_prices", "Missing Prices"),
            ("missing_prices_pct", "Missing Prices %"),
            ("missing_vendors", "Missing Vendors"),
            ("missing_vendors_pct", "Missing Vendors %"),
            ("missing_images", "Missing Images"),
            ("missing_images_pct", "Missing Images %"),
            ("missing_skus", "Missing SKUs"),
            ("with_variants", "With Variants"),
            ("with_variants_pct", "With Variants %"),
        ]
        self._write_table_sheet(
            wb,
            "Data Quality Report",
            "Per-Competitor Data Quality Report",
            qr_cols,
            self._quality_report_rows(comp_qrs),
        )

        # 6. Validation Errors
        comp_issues = []
        for qr in comp_qrs:
            comp_issues.extend(qr.issues)
        err_cols = [
            ("store_domain", "Competitor Domain"),
            ("product_id", "Product ID"),
            ("title", "Product Title"),
            ("validation_status", "Status"),
            ("errors", "Validation Errors"),
            ("warnings", "Validation Warnings"),
            ("product_url", "Product URL"),
        ]
        self._write_table_sheet(
            wb,
            "Validation Errors",
            "Competitor Validation Errors & Warnings",
            err_cols,
            comp_issues,
        )

        # 7. Extraction Metadata
        meta_cols = [
            ("store_id", "Store ID"),
            ("store_name", "Store Name"),
            ("store_domain", "Competitor Domain"),
            ("store_url", "Store URL"),
            ("platform_detected", "Platform"),
            ("requested_limit", "Requested Limit"),
            ("extracted_count", "Extracted Count"),
            ("status", "Job Status"),
            ("rate_limited", "Rate Limited"),
            ("access_restricted", "Access Restricted"),
            ("retry_after", "Retry-After (s)"),
            ("error_count", "Error Count"),
            ("duration_seconds", "Duration (s)"),
            ("started_at", "Started At (UTC)"),
            ("completed_at", "Completed At (UTC)"),
            ("resume_job_name", "Checkpoint Job Name"),
            ("output_location", "Raw CSV File"),
            ("error_message", "Notes / Errors"),
        ]
        self._write_table_sheet(
            wb,
            "Extraction Metadata",
            "Competitor Extraction Metadata",
            meta_cols,
            self._metadata_rows(comps),
        )

        return self._save_workbook_atomic(wb, filename)

    # ------------------------------------------------------------------
    # WORKBOOK 3: Ecommerce_Intelligence_Report.xlsx
    # ------------------------------------------------------------------
    def export_intelligence_workbook(
        self,
        result: IntelligenceResult,
        filename: str = "Ecommerce_Intelligence_Report.xlsx",
    ) -> str:
        wb = openpyxl.Workbook()
        wb.remove(wb.active)

        cs = result.client_store
        ps = result.price_summary
        cat = result.catalog_summary

        self._write_cover_sheet(wb, result, "E-Commerce Intelligence Report")

        # 1. Executive Summary
        summary_sections = [
            (
                "Analysis Scope",
                [
                    ("Client Store", f"{cs.store_name} ({cs.store_domain})"),
                    ("Client Store URL", cs.store_url),
                    (
                        "Competitor Stores",
                        ", ".join(c.store_domain for c in result.competitor_stores),
                    ),
                    ("Report Generated (UTC)", result.generated_at),
                    (
                        "Total Unique Products Analyzed",
                        len(result.standardized_client_products)
                        + len(result.standardized_competitor_products),
                    ),
                ],
            ),
            (
                "Matching & Price Summary",
                [
                    ("Exact Matches", cat.get("exact_matches", 0)),
                    ("Probable Matches (Review)", cat.get("probable_matches", 0)),
                    ("Possible Matches (Review)", cat.get("possible_matches", 0)),
                    ("Comparable Matched Prices", ps.get("comparable_count", 0)),
                    ("Competitor Cheaper Count", ps.get("competitor_cheaper_count", 0)),
                    ("Client Cheaper Count", ps.get("client_cheaper_count", 0)),
                    ("Same Price Count", ps.get("same_price_count", 0)),
                    ("Excluded (Not Comparable)", ps.get("not_comparable_count", 0)),
                    ("Competitor-Only Products (Total)", cat.get("potential_catalog_gaps", 0)),
                    (
                        "Potential Catalog Opportunities (Review Required)",
                        cat.get("potential_opportunities_count", 0),
                    ),
                    (
                        "Excluded Non-Opportunities (Utility / Incomplete / Out-of-Scope)",
                        cat.get("excluded_competitor_only_count", 0),
                    ),
                    ("Client-Only Catalog Products", cat.get("client_only_products", 0)),
                    ("Named Categories Analyzed", cat.get("total_named_categories", 0)),
                    (
                        "Competitor-Only Categories Count",
                        len(cat.get("competitor_only_categories", [])),
                    ),
                    (
                        "Competitor-Only Categories (Sample)",
                        ", ".join(cat.get("competitor_only_categories", [])[:12]) or "None",
                    ),
                    (
                        "Client-Only Categories Count",
                        len(cat.get("client_only_categories", [])),
                    ),
                    (
                        "Client-Only Categories (Sample)",
                        ", ".join(cat.get("client_only_categories", [])[:12]) or "None",
                    ),
                ],
            ),
            (
                "Evidence-Based Observations",
                [
                    (f"Finding {idx}", text)
                    for idx, text in enumerate(result.executive_findings, start=1)
                ],
            ),
            (
                "Human Quality Review Checklist",
                [
                    (f"Warning {idx}", w)
                    for idx, w in enumerate(result.review_warnings, start=1)
                ]
                or [("Status", "No extraction or review warnings flagged.")],
            ),
        ]
        self._write_summary_sheet(
            wb,
            "Executive Summary",
            f"E-Commerce Intelligence Report — {cs.store_name}",
            f"Client: {cs.store_domain} | Competitors: {len(result.competitor_stores)} | Generated: {result.generated_at}",
            summary_sections,
        )

        # 2. Store Comparison
        store_comp_cols = [
            ("store_name", "Store Name"),
            ("store_domain", "Store Domain"),
            ("store_role", "Role"),
            ("platform_detected", "Platform"),
            ("requested_limit", "Requested Limit"),
            ("products_extracted", "Extracted"),
            ("missing_requested_records", "Missing Requested"),
            ("extraction_completion_pct", "Extraction Completion %"),
            ("unique_products", "Unique Products"),
            ("valid_usable_records", "Valid Usable Records"),
            ("invalid_records", "Invalid Records"),
            ("usable_valid_pct", "Usable Valid %"),
            ("products_with_prices", "With Prices"),
            ("products_with_images", "With Images"),
            ("categories_count", "Category Count"),
            ("matched_products", "Reliable Matches"),
            ("unmatched_products", "Unmatched"),
            ("extraction_status", "Status"),
            ("data_quality_warnings", "Quality Warnings"),
            ("store_url", "Store URL"),
        ]
        self._write_table_sheet(
            wb,
            "Store Comparison",
            "Client vs Competitor Store Comparison",
            store_comp_cols,
            result.store_comparisons,
        )

        # 3. Matched Products
        match_cols = [
            ("match_id", "Match ID"),
            ("classification", "Classification"),
            ("method", "Matching Method"),
            ("confidence", "Confidence"),
            ("needs_human_review", "Needs Human Review"),
            ("category_compatibility", "Category Compatibility"),
            ("client_title", "Client Product Title"),
            ("competitor_store_domain", "Competitor Store"),
            ("competitor_title", "Competitor Product Title"),
            ("client_vendor", "Client Vendor"),
            ("competitor_vendor", "Competitor Vendor"),
            ("client_sku", "Client SKU"),
            ("competitor_sku", "Competitor SKU"),
            ("client_price", "Client Price"),
            ("competitor_price", "Competitor Price"),
            ("client_currency", "Client Currency"),
            ("competitor_currency", "Competitor Currency"),
            ("evidence", "Matching Evidence"),
            ("client_url", "Client Product URL"),
            ("competitor_url", "Competitor Product URL"),
        ]
        self._write_table_sheet(
            wb,
            "Matched Products",
            "Cross-Store Matched Products (Exact, Probable & Possible Candidates)",
            match_cols,
            result.matches,
            empty_note=(
                "No overlapping products were found between the client and competitor catalogs in this run. "
                "This usually means the stores sell different brands / assortments. See Catalog Gaps and Category Analysis."
            ),
        )

        # 4. Price Differences
        price_cols = [
            ("match_id", "Match ID"),
            ("matching_classification", "Match Classification"),
            ("client_product_title", "Client Product Title"),
            ("competitor_store", "Competitor Store"),
            ("competitor_product_title", "Competitor Product Title"),
            ("client_price", "Client Price"),
            ("competitor_price", "Competitor Price"),
            ("currency", "Currency"),
            ("absolute_price_diff", "Diff (Competitor - Client)"),
            ("percentage_price_diff", "% Diff (vs Client)"),
            ("price_position", "Price Position"),
            ("client_compare_at_price", "Client Compare-at"),
            ("competitor_compare_at_price", "Competitor Compare-at"),
            ("matching_method", "Matching Method"),
            ("confidence", "Confidence"),
            ("note", "Comparison Note"),
            ("client_product_url", "Client URL"),
            ("competitor_product_url", "Competitor URL"),
        ]
        self._write_table_sheet(
            wb,
            "Price Differences",
            "Matched Product Price Comparisons (Comparable Currencies Only)",
            price_cols,
            result.price_comparisons,
            conditional_diff_col_key="absolute_price_diff",
            empty_note=(
                "No matched product pairs had comparable positive prices in the same currency in this run. "
                "Check the currency check in the Executive Summary — different currencies are never converted or guessed."
            ),
        )

        # 5. Products Missing From Client Store (tab name <=31 chars)
        gap_cols = [
            ("competitor_store", "Competitor Store"),
            ("product_title", "Competitor Product Title"),
            ("vendor", "Vendor"),
            ("product_category", "Category"),
            ("price", "Price"),
            ("currency", "Currency"),
            ("availability", "Availability"),
            ("matching_status", "Matching Status"),
            ("opportunity_classification", "Opportunity Classification"),
            ("opportunity_note", "Opportunity Review Note"),
            ("closest_client_candidate", "Closest Client Candidate"),
            ("closest_confidence", "Closest Confidence"),
            ("reason", "Unmatched Reason"),
            ("product_url", "Competitor Product URL"),
            ("image_url", "Image URL"),
        ]
        self._write_table_sheet(
            wb,
            "Missing From Client Store",
            "Products Missing From Client Store (All Competitor-Only Products)",
            gap_cols,
            result.potential_catalog_gaps,
        )

        # 6. Products Missing From Competitor Stores (tab name <=31 chars)
        client_only_cols = [
            ("client_store", "Client Store"),
            ("product_title", "Client Product Title"),
            ("vendor", "Vendor"),
            ("product_category", "Category"),
            ("price", "Price"),
            ("currency", "Currency"),
            ("availability", "Availability"),
            ("matching_status", "Matching Status"),
            ("reason", "Unmatched Reason"),
            ("scope_note", "Comparison Scope"),
            ("product_url", "Client Product URL"),
            ("image_url", "Image URL"),
        ]
        self._write_table_sheet(
            wb,
            "Missing From Competitor Stores",
            "Products Missing From Competitor Stores (Client-Only in Examined Set)",
            client_only_cols,
            result.client_only_products,
        )

        # 7. Unmatched Products (Needs investigation / manual review)
        unmatched_combined = []
        for item in result.unmatched_client_products:
            unmatched_combined.append(
                {
                    "store_role": "client",
                    "store_domain": item.get("store_domain"),
                    "product_id": item.get("product_id"),
                    "title": item.get("title"),
                    "vendor": item.get("vendor"),
                    "product_type": item.get("product_type"),
                    "price": item.get("price"),
                    "currency": item.get("currency"),
                    "matching_status": item.get("matching_status"),
                    "closest_candidate_title": item.get("closest_candidate_title"),
                    "closest_confidence": item.get("closest_confidence"),
                    "unmatched_reason": item.get("unmatched_reason"),
                    "product_url": item.get("product_url"),
                }
            )
        for item in result.unmatched_competitor_products:
            unmatched_combined.append(
                {
                    "store_role": "competitor",
                    "store_domain": item.get("store_domain"),
                    "product_id": item.get("product_id"),
                    "title": item.get("title"),
                    "vendor": item.get("vendor"),
                    "product_type": item.get("product_type"),
                    "price": item.get("price"),
                    "currency": item.get("currency"),
                    "matching_status": item.get("matching_status"),
                    "closest_candidate_title": item.get("closest_candidate_title"),
                    "closest_confidence": item.get("closest_confidence"),
                    "unmatched_reason": item.get("unmatched_reason"),
                    "product_url": item.get("product_url"),
                }
            )
        unmatched_cols = [
            ("store_role", "Store Role"),
            ("store_domain", "Store Domain"),
            ("product_id", "Product ID"),
            ("title", "Product Title"),
            ("vendor", "Vendor"),
            ("product_type", "Category"),
            ("price", "Price"),
            ("currency", "Currency"),
            ("matching_status", "Match Status"),
            ("closest_candidate_title", "Closest Candidate"),
            ("closest_confidence", "Closest Confidence"),
            ("unmatched_reason", "Investigation Note"),
            ("product_url", "Product URL"),
        ]
        self._write_table_sheet(
            wb,
            "Unmatched Products",
            "Unmatched Products Requiring Investigation / Manual Review",
            unmatched_cols,
            unmatched_combined,
        )

        # 8. Competitor-Wise Analysis
        comp_wise_cols = [
            ("competitor_name", "Competitor Name"),
            ("competitor_domain", "Competitor Domain"),
            ("extraction_status", "Extraction Status"),
            ("requested_limit", "Requested Limit"),
            ("products_extracted", "Extracted"),
            ("missing_requested_records", "Missing Requested"),
            ("extraction_completion_pct", "Extraction Completion %"),
            ("unique_products", "Unique Products"),
            ("valid_usable_records", "Valid Usable Records"),
            ("exact_matches", "Exact Matches"),
            ("probable_matches", "Probable Matches"),
            ("possible_matches", "Possible Matches"),
            ("comparable_prices", "Comparable Prices"),
            ("competitor_cheaper_count", "Competitor Cheaper"),
            ("client_cheaper_count", "Client Cheaper"),
            ("same_price_count", "Same Price"),
            ("potential_catalog_gaps", "Competitor-Only Products"),
            ("potential_opportunities_count", "Opportunities (Review)"),
            ("missing_prices", "Missing Prices"),
            ("error_message", "Status Notes"),
            ("competitor_url", "Store URL"),
        ]
        self._write_table_sheet(
            wb,
            "Competitor-Wise Analysis",
            "Competitor-Wise Catalog & Pricing Comparison",
            comp_wise_cols,
            result.competitor_summaries,
        )

        # 9. Product Opportunity Analysis (Only vetted catalog opportunities requiring manual review)
        opp_source = (
            result.potential_opportunities
            if result.potential_opportunities is not None
            else []
        )
        opp_rows = []
        for g in opp_source:
            opp_rows.append(
                {
                    "observation_type": g.get("opportunity_classification")
                    or "Potential Catalog Opportunity (Review Required)",
                    "competitor_store": g.get("competitor_store"),
                    "product_category": g.get("product_category") or "Uncategorized",
                    "product_title": g.get("product_title"),
                    "vendor": g.get("vendor"),
                    "price": g.get("price"),
                    "currency": g.get("currency"),
                    "availability": g.get("availability"),
                    "opportunity_note": g.get("opportunity_note"),
                    "evidence_basis": g.get("reason"),
                    "product_url": g.get("product_url"),
                }
            )
        opp_cols = [
            ("observation_type", "Opportunity Classification"),
            ("competitor_store", "Competitor Store"),
            ("product_category", "Category"),
            ("product_title", "Product Title"),
            ("vendor", "Vendor"),
            ("price", "Displayed Price"),
            ("currency", "Currency"),
            ("availability", "Availability"),
            ("opportunity_note", "Review Scope & Rationale"),
            ("evidence_basis", "Unmatched Basis"),
            ("product_url", "Source Product URL"),
        ]
        self._write_table_sheet(
            wb,
            "Product Opportunity Analysis",
            "Vetted Potential Catalog Opportunities Requiring Review (Not Demand/Sales Guarantees)",
            opp_cols,
            opp_rows,
        )

        # 10. Category Analysis (SRS 9.3 Category-level differences)
        cat_cols = [
            ("category", "Canonical Category"),
            ("raw_category_labels", "Raw Store Labels (Sample)"),
            ("representation", "Representation"),
            ("client_product_count", "Client Product Count"),
            ("competitor_product_count", "Competitor Product Count"),
            ("difference_comp_minus_client", "Diff (Competitor - Client)"),
            ("competitor_breakdown", "Competitor Store Breakdown"),
        ]
        self._write_table_sheet(
            wb,
            "Category Analysis",
            "Category-Level Catalog Coverage (Client vs Competitor Stores)",
            cat_cols,
            result.category_differences,
        )

        # 10b. Monitoring Dashboard (PriceEye, 2026-11-26): onboarding,
        # weekly cadence, price position, largest gaps, top Products To Add.
        self._write_monitoring_dashboard_sheet(wb, result)

        # 11. Data Quality Summary (Per-store quality + completeness)
        all_qrs = [result.quality_reports[cs.store_id]] + [
            result.quality_reports[c.store_id] for c in result.competitor_stores
        ]
        dq_cols = [
            ("store_domain", "Store Domain"),
            ("store_role", "Role"),
            ("requested_limit", "Requested Limit"),
            ("products_extracted", "Extracted"),
            ("missing_requested_records", "Missing Requested"),
            ("extraction_completion_pct", "Extraction Completion %"),
            ("unique_products", "Unique"),
            ("duplicates_removed", "Duplicates Removed"),
            ("validated_records", "Validated"),
            ("warning_records", "Valid With Warnings"),
            ("valid_usable_records", "Valid Usable Records"),
            ("usable_valid_pct", "Usable Valid %"),
            ("incomplete_records", "Incomplete"),
            ("invalid_records", "Invalid"),
            ("missing_prices", "Missing Prices"),
            ("missing_prices_pct", "Missing Prices %"),
            ("missing_vendors", "Missing Vendors"),
            ("missing_vendors_pct", "Missing Vendors %"),
            ("missing_images", "Missing Images"),
            ("missing_images_pct", "Missing Images %"),
            ("with_variants", "With Variants"),
            ("with_variants_pct", "With Variants %"),
        ]
        self._write_table_sheet(
            wb,
            "Data Quality Summary",
            "Extraction Completeness vs Record Quality Summary",
            dq_cols,
            self._quality_report_rows(all_qrs),
        )

        return self._save_workbook_atomic(wb, filename)

    def export_all(
        self,
        result: IntelligenceResult,
        output_dir=None,
    ) -> Dict[str, str]:
        if output_dir is not None:
            self.output_dir = Path(output_dir)

        client_path = self.export_client_workbook(result)
        competitor_path = self.export_competitor_workbook(result)
        intelligence_path = self.export_intelligence_workbook(result)
        advice_path = self.export_products_to_add_workbook(result)
        advice_csv_path = self.export_products_to_add_csv(result)
        return {
            "client_workbook": client_path,
            "competitor_workbook": competitor_path,
            "intelligence_workbook": intelligence_path,
            "products_to_add_workbook": advice_path,
            "products_to_add_csv": advice_csv_path,
        }
