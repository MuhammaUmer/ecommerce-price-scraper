"""PriceEye features (Umer, 2026-11-26):
1. $100/month plan (monthly + weekly reports) on every Cover sheet.
2. Products To Add advice file + Shopify import CSV — proxy ranking only,
   built from real competitor data, no invented sales figures.
3. Monitoring Dashboard — onboarding checklist, weekly cadence, price
   position, top Products To Add; sales data honestly marked unavailable.
"""
import csv

import openpyxl
import pytest

import config
from exporters.intelligence_excel_exporter import IntelligenceExcelExporter
from intelligence.intelligence_engine import IntelligenceEngine
from intelligence.models import StoreJobResult
from intelligence.products_to_add import (
    PRICEYE_PLAN_TEXT,
    SHOPIFY_IMPORT_COLUMNS,
    build_monitoring_dashboard,
    build_products_to_add,
    build_shopify_import_rows,
)


def _prod(pid, title, vendor="Nike", category="Footwear", price="100.00",
          currency="USD", domain="x.example", handle=None, availability="in_stock"):
    return {
        "product_id": str(pid), "title": title, "vendor": vendor,
        "product_type": category, "product_url": f"https://{domain}/products/{pid}",
        "price": float(price), "price_min": float(price), "price_max": float(price),
        "currency": currency, "sku": f"SKU-{pid}", "gtin": None,
        "compare_at_price": None, "store_domain": domain, "store_id": "s",
        "variants": [{"variant_id": f"v{pid}", "title": "Default Title",
                     "sku": f"SKU-{pid}", "barcode": None, "price": float(price),
                     "compare_at_price": None, "currency": currency,
                     "available": True, "options": {}}],
        "validation_status": "Validated", "handle": handle or f"product-{pid}",
        "availability": availability, "main_image": None, "tags": [],
        "description": "", "images": [],
    }


def _job(store_id, domain, role, products, limit=250):
    return StoreJobResult(
        store_id=store_id, store_url=f"https://{domain}", store_domain=domain,
        store_name=domain.split(".")[0].title(), store_role=role,
        requested_limit=limit, extracted_count=len(products), status="completed",
        platform_detected="shopify", records=products,
    )


def _demo_result():
    # Client sells Air Force 1 (Footwear). Both competitors sell the same
    # "Air Jordan 1 Retro" (unmatched in client) -> Tier 1. Bodega alone
    # sells "Nike Dunk Low" (Footwear, shared category) -> Tier 2.
    client = _job("c", "client.example", "client",
                  [_prod(1, "Air Force 1", domain="client.example")])
    comp1 = _job("m1", "bodega.example", "competitor", [
        _prod(2, "Air Jordan 1 Retro", vendor="Jordan", domain="bodega.example"),
        _prod(3, "Nike Dunk Low", domain="bodega.example"),
    ])
    comp2 = _job("m2", "extra.example", "competitor", [
        _prod(4, "Air Jordan 1 Retro", vendor="Jordan", domain="extra.example"),
    ])
    return IntelligenceEngine().analyze([client, comp1, comp2])


# --- 1. Price on the cover ----------------------------------------------

def test_plan_price_on_every_cover(tmp_path):
    assert config.PRICEYE_PLAN_PRICE_USD == 100
    result = _demo_result()
    paths = IntelligenceExcelExporter(output_dir=tmp_path).export_all(result)
    assert set(paths) >= {
        "client_workbook", "competitor_workbook", "intelligence_workbook",
        "products_to_add_workbook", "products_to_add_csv",
    }
    for key in ("client_workbook", "competitor_workbook", "intelligence_workbook",
                "products_to_add_workbook"):
        wb = openpyxl.load_workbook(paths[key])
        cover = wb["Cover"]
        text = " ".join(str(c.value) for row in cover.iter_rows() for c in row if c.value)
        assert "PriceEye" in text
        assert "$100/month" in text, text
        assert "monthly" in text.lower()
        assert "weekly" in text.lower()


# --- 2. Products To Add ranking (proxy, real data only) ------------------

def test_products_to_add_tiers_and_real_prices():
    result = _demo_result()
    advice = result.products_to_add
    assert advice, "expected advice rows"
    by_title = {r["product_title"]: r for r in advice}
    assert "Air Jordan 1 Retro" in by_title
    jordan = by_title["Air Jordan 1 Retro"]
    assert jordan["recommendation_tier"] == 1
    assert jordan["competitor_count"] == 2
    assert jordan["price_usd"] == 100.00
    assert jordan["currency"] == "USD"
    dunk = by_title["Nike Dunk Low"]
    assert dunk["recommendation_tier"] == 2
    assert dunk["competitor_count"] == 1
    # Tier 1 must rank above Tier 2.
    assert advice[0]["product_title"] == "Air Jordan 1 Retro"
    # No invented sales figures anywhere.
    for row in advice:
        assert "units_sold" not in row and "sales" not in row
        assert "revenue" not in row and "demand_score" not in row


def test_products_to_add_advice_file_rows_are_real(tmp_path):
    result = _demo_result()
    exporter = IntelligenceExcelExporter(output_dir=tmp_path)
    path = exporter.export_products_to_add_workbook(result)
    wb = openpyxl.load_workbook(path)
    assert "Cover" in wb.sheetnames
    assert "Products To Add" in wb.sheetnames
    ws = wb["Products To Add"]
    rows = list(ws.iter_rows(values_only=True))
    header = rows[3]
    assert "Product Title" in header and "Price (USD)" in header
    data = [r for r in rows[4:] if r[0] is not None]
    assert len(data) == len(result.products_to_add)
    titles = {r[header.index("Product Title")] for r in data}
    assert "Air Jordan 1 Retro" in titles
    prices = {r[header.index("Price (USD)")] for r in data}
    assert prices == {100.0}
    # Honesty note present in the workbook.
    all_text = " ".join(
        str(c.value) for w in wb.worksheets for row in w.iter_rows() for c in row if c.value
    )
    assert "NO sales" in all_text or "no sales figures" in all_text.lower()


def test_shopify_import_csv_columns_and_real_values(tmp_path):
    result = _demo_result()
    exporter = IntelligenceExcelExporter(output_dir=tmp_path)
    csv_path = exporter.export_products_to_add_csv(result)
    with open(csv_path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == SHOPIFY_IMPORT_COLUMNS
        rows = list(reader)
    assert rows, "CSV must not be empty"
    for col in ("Handle", "Title", "Vendor", "Type", "Variant Price", "Variant SKU", "Status"):
        assert col in reader.fieldnames
    jordan_rows = [r for r in rows if r["Title"] == "Air Jordan 1 Retro"]
    assert jordan_rows, rows
    assert jordan_rows[0]["Variant Price"] == "100.00"
    assert jordan_rows[0]["Vendor"] == "Jordan"
    assert jordan_rows[0]["Status"] == "active"
    # Stock quantities are deliberately blank — never invented.
    assert all(r["Variant Inventory Qty"] == "" for r in rows)
    # Every row has a real handle and a price or an explicit blank.
    assert all(r["Handle"] for r in rows)


# --- 3. Monitoring dashboard --------------------------------------------

def test_monitoring_dashboard_numbers_come_from_the_run():
    result = _demo_result()
    dash = result.monitoring_dashboard
    assert dash["price_position"], dash
    total = next(
        r["count"] for r in dash["price_position"]
        if r["position"] == "Comparable matched prices (total)"
    )
    assert total == result.price_summary.get("comparable_count", 0)
    assert dash["new_competitor_products_this_run"] == len(result.potential_catalog_gaps)
    assert len(dash["top_products_to_add"]) <= 5
    assert dash["top_products_to_add"][0]["product_title"] == "Air Jordan 1 Retro"
    # Onboarding + cadence present, sales honestly marked unavailable.
    assert len(dash["onboarding"]) >= 4
    assert any("Shopify access" in item["item"] for item in dash["onboarding"])
    assert len(dash["weekly_cadence"]) >= 4
    assert "NOT available" in dash["sales_data_note"]
    assert "no previous snapshot" in dash["price_changes_note"]


def test_monitoring_dashboard_sheet_in_intelligence_workbook(tmp_path):
    result = _demo_result()
    path = IntelligenceExcelExporter(output_dir=tmp_path).export_intelligence_workbook(result)
    wb = openpyxl.load_workbook(path)
    assert "Monitoring Dashboard" in wb.sheetnames
    assert "Price Position" in wb.sheetnames
    assert "Top Products To Add" in wb.sheetnames
    text = " ".join(
        str(c.value) for row in wb["Monitoring Dashboard"].iter_rows() for c in row if c.value
    )
    assert "$100/month" in text
    assert "Onboarding" in text
