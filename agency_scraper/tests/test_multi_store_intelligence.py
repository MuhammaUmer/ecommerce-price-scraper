from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Thread
from unittest.mock import patch

import openpyxl
import pytest

import config
from exporters.intelligence_excel_exporter import IntelligenceExcelExporter
from intelligence.intelligence_engine import IntelligenceEngine
from intelligence.matching_engine import ProductMatchingEngine
from intelligence.models import StoreJobResult
from intelligence.multi_store_manager import MultiStoreJobManager
from intelligence.price_comparison import PriceComparisonEngine
from intelligence.quality_engine import DataQualityEngine
from intelligence.standardizer import DataStandardizer
from intelligence.store_manager import StoreManager
from main import AgencyScraper
from processors.progress_manager import ProgressManager


def _start_multi_server(routes):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path
            # P0 v3: Shopify ignores extra query params, so the pinned
            # ?currency=USD must not break route matching in these mocks.
            from urllib.parse import parse_qsl, urlencode
            if "?" in path:
                _qs = [(k, v) for k, v in parse_qsl(path.split("?", 1)[1]) if k != "currency"]
                _norm = path.split("?", 1)[0] + (("?" + urlencode(_qs)) if _qs else "")
            else:
                _norm = path
            item = routes.get(path) or routes.get(_norm) or routes.get(path.split("?")[0])
            if item is None:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Not found")
                return
            status, content_type, body = item
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else str(body).encode("utf-8"))

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def _shopify_html(currency="USD"):
    return (
        f'<html><head><meta property="og:price:currency" content="{currency}" /></head>'
        f'<body><script src="https://cdn.shopify.com/s/theme.js"></script></body></html>'
    )


def _sample_product(
    pid,
    title,
    handle,
    vendor="EcoBrand",
    category="Apparel",
    price="50.00",
    cmp_price="65.00",
    sku="SKU-1",
    barcode=None,
    variants=None,
):
    if variants is None:
        variants = [
            {
                "id": pid * 10 + 1,
                "title": "Default",
                "sku": sku,
                "barcode": barcode,
                "price": price,
                "compare_at_price": cmp_price,
                "available": True,
                "option1": "Default",
            }
        ]
    return {
        "id": pid,
        "title": title,
        "handle": handle,
        "vendor": vendor,
        "product_type": category,
        "body_html": f"<p>{title} description</p>",
        "tags": ["eco", category.lower()],
        "options": [{"name": "Size", "values": ["Default"]}],
        "images": [{"src": f"https://cdn.shopify.com/s/files/1/{handle}.jpg"}],
        "variants": variants,
    }


# --------------------------------------------------
# 1. STORE VALIDATION, DUPLICATES, NON-SHOPIFY CHECK
# --------------------------------------------------

def test_store_manager_validation_and_duplicate_prevention():
    configs, errors = StoreManager.build_store_configs(
        client_url="https://www.tentree.com/",
        client_limit=500,
        competitors=[
            {"url": "https://tentree.com", "limit": 250},  # Duplicate canonical host!
            {"url": "ftp://invalid.com", "limit": 250},
            {"url": "https://competitor-a.com", "limit": 300},
        ],
    )
    assert len(configs) == 2
    assert any("Duplicate store domain" in e for e in errors)
    assert any("valid URL" in e for e in errors)
    assert configs[0].store_role == "client"
    assert configs[0].product_limit == 500
    assert configs[1].store_role == "competitor"
    assert configs[1].product_limit == 300


def test_multi_store_skips_non_shopify_and_preserves_partial_success(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROGRESS_DIR", tmp_path)
    client_srv, client_url = _start_multi_server(
        {
            "/": (200, "text/html", _shopify_html("USD")),
            "/products.json?limit=2&page=1": (
                200,
                "application/json",
                json.dumps(
                    {
                        "products": [
                            _sample_product(101, "Alpine Fleece Jacket", "alpine-fleece", price="120.00", sku="AF-100"),
                            _sample_product(102, "Client Unique Cap", "client-cap", price="28.00", sku="CC-200"),
                        ]
                    }
                ),
            ),
        }
    )
    comp_a_srv, comp_a_url = _start_multi_server(
        {
            "/": (200, "text/html", _shopify_html("USD")),
            "/products.json?limit=3&page=1": (
                200,
                "application/json",
                json.dumps(
                    {
                        "products": [
                            _sample_product(201, "Alpine Fleece Jacket", "alpine-fleece", price="100.00", sku="AF-100"),
                            _sample_product(202, "Competitor Trail Backpack", "trail-backpack", category="Bags", price="89.00", sku="TB-1"),
                        ]
                    }
                ),
            ),
        }
    )
    comp_b_srv, comp_b_url = _start_multi_server(
        {
            "/": (
                200,
                "text/html",
                '<html><body class="woocommerce-page"><link href="/wp-content/plugins/woocommerce/style.css"/></body></html>',
            )
        }
    )
    comp_c_srv, comp_c_url = _start_multi_server(
        {
            "/": (429, "application/json", '{"errors":"Too Many Requests"}'),
        }
    )

    def factory():
        s = AgencyScraper()
        s.requests_engine.delay = 0
        s.requests_engine.max_429_retries = 0
        s.csv_exporter.output_dir = tmp_path
        s.excel_exporter.output_dir = tmp_path
        return s

    try:
        configs, errs = StoreManager.build_store_configs(
            client_url=client_url,
            client_limit=2,
            competitors=[
                {"url": comp_a_url, "limit": 3},
                {"url": comp_b_url, "limit": 2},
                {"url": comp_c_url, "limit": 2},
            ],
            job_prefix="multi_test",
            resume=False,
        )
        assert not errs

        mgr = MultiStoreJobManager(scraper_factory=factory)
        results = mgr.run_stores(configs)
        assert len(results) == 4

        by_url = {r.store_url: r for r in results}
        assert by_url[client_url].status == "completed"
        assert by_url[client_url].extracted_count == 2
        assert by_url[comp_a_url].status == "completed"
        assert by_url[comp_a_url].extracted_count == 2  # store has fewer than limit=3; no fake rows
        assert by_url[comp_b_url].status == "non_shopify"
        assert by_url[comp_b_url].platform_detected == "woocommerce"
        assert by_url[comp_c_url].status == "rate_limited"
        assert by_url[comp_c_url].rate_limited is True
    finally:
        for srv in (client_srv, comp_a_srv, comp_b_srv, comp_c_srv):
            srv.shutdown()
            srv.server_close()


def test_resume_checkpoint_guards_against_store_mismatch(tmp_path):
    pm = ProgressManager(progress_dir=tmp_path)
    state = pm.load_progress("shared_job")
    state["store_url"] = "https://store-a.example"
    state["products"] = [{"product_name": "Old Store A Product", "product_url": "https://store-a.example/products/a"}]
    state["completed_urls"] = ["https://store-a.example/products/a"]
    pm.save_progress("shared_job", state)

    srv, base_url = _start_multi_server(
        {
            "/": (200, "text/html", _shopify_html("USD")),
            "/products.json?limit=2&page=1": (
                200,
                "application/json",
                json.dumps({"products": [_sample_product(501, "Store B Hat", "store-b-hat")]}),
            ),
        }
    )
    from engines.requests_engine import RequestsEngine
    from extractors.shopify import ShopifyExtractor

    eng = RequestsEngine(delay=0)
    try:
        ext = ShopifyExtractor(eng, progress_manager=pm)
        prods = ext.extract(base_url, max_products=2, job_name="shared_job", resume=True)
        assert len(prods) == 1
        assert prods[0]["product_name"] == "Store B Hat"
    finally:
        eng.close()
        srv.shutdown()
        srv.server_close()


# --------------------------------------------------
# 2. STANDARDIZATION & DATA QUALITY ENGINE TESTS
# --------------------------------------------------

def test_standardizer_variant_min_max_currency_and_sku_guard():
    store_res = StoreJobResult(
        store_id="client_test",
        store_url="https://client.example",
        store_domain="client.example",
        store_name="Client",
        store_role="client",
        requested_limit=10,
        records=[
            {
                "product_id": "999999999999",
                "product_name": "Multi-Variant Jacket",
                "product_url": "https://client.example/products/jacket",
                "vendor": "NorthPeak",
                "price": 25.0,
                "price_min": 25.0,  # broken upstream min==max
                "price_max": 25.0,
                "currency": "USD",
                "sku": "999999999999",  # misplaced numeric product_id!
                "variants": [
                    {"variant_id": "1", "title": "XS", "sku": "999999999999", "price": 25.0},
                    {"variant_id": "2", "title": "S", "sku": "JK-S", "price": 50.0},
                    {"variant_id": "3", "title": "M", "sku": "JK-M", "price": 75.0},
                    {"variant_id": "4", "title": "L", "sku": "JK-L", "price": 120.0},
                    {"variant_id": "5", "title": "XL", "sku": "JK-XL", "price": 160.0},
                    {"variant_id": "6", "title": "XXL", "sku": "JK-XXL", "price": 200.0},
                ],
                "images": ["https://cdn.example/jacket.jpg"],
            },
            {
                "product_id": "888888",
                "product_name": "Mixed Currency Item",
                "product_url": "https://client.example/products/mixed",
                "price": 30.0,
                "variants": [
                    {"variant_id": "10", "title": "US", "price": 30.0, "currency": "USD"},
                    {"variant_id": "11", "title": "EU", "price": 28.0, "currency": "EUR"},
                ],
            },
        ],
    )
    unique, dupes = DataStandardizer.standardize_store_products(store_res)
    assert len(unique) == 2
    assert len(dupes) == 0

    jacket = unique[0]
    assert jacket["price_min"] == 25.0
    assert jacket["price_max"] == 200.0
    assert jacket["variants"][0]["sku"] is None  # misplaced product_id cleared
    assert jacket["sku"] == "JK-S"  # falls back to genuine variant SKU

    mixed = unique[1]
    assert mixed["mixed_currencies"] is True
    assert mixed["price_min"] is None
    assert mixed["price_max"] is None

    classified, qr = DataQualityEngine.evaluate_store(store_res, unique, dupes)
    assert classified[0]["validation_status"] == DataQualityEngine.VALIDATED
    assert classified[1]["validation_status"] == DataQualityEngine.VALID_WITH_WARNINGS
    assert qr.unique_products == 2
    assert qr.with_variants == 2
    assert qr.percentages["with_variants_pct"] == 100.0


def test_quality_engine_all_classifications():
    store_res = StoreJobResult(
        store_id="c1",
        store_url="https://c1.example",
        store_domain="c1.example",
        store_name="C1",
        store_role="client",
        requested_limit=10,
        records=[
            {
                "product_id": "1",
                "product_name": "Complete Shoe",
                "product_url": "https://c1.example/products/shoe",
                "vendor": "BrandA",
                "price": 90.0,
                "currency": "USD",
                "sku": "SH-1",
                "variants": [{"variant_id": "11", "price": 90.0}],
                "images": ["https://c1.example/1.jpg"],
            },
            {
                "product_id": "2",
                "product_name": "No Vendor Hat",
                "product_url": "https://c1.example/products/hat",
                "price": 25.0,
                "currency": "USD",
            },
            {
                "product_id": "3",
                "product_name": "Missing Price Bag",
                "product_url": "https://c1.example/products/bag",
                "price": None,
            },
            {
                "product_id": "4",
                "product_name": "Bad Price Item",
                "product_url": "not-a-valid-url",
                "price": -10.0,
            },
            {
                "product_id": "5",
                "product_name": "Fallback Item",
                "product_url": "https://c1.example/products/fb",
                "price": 15.0,
                "validation_status": "unverified",
            },
        ],
    )
    unique, dupes = DataStandardizer.standardize_store_products(store_res)
    classified, qr = DataQualityEngine.evaluate_store(store_res, unique, dupes)
    statuses = [p["validation_status"] for p in classified]
    assert statuses == [
        DataQualityEngine.VALIDATED,
        DataQualityEngine.VALID_WITH_WARNINGS,
        DataQualityEngine.INCOMPLETE,
        DataQualityEngine.INVALID,
        DataQualityEngine.UNVERIFIED,
    ]
    assert qr.missing_prices == 1
    assert qr.invalid_records == 1
    assert qr.unverified_records == 1


# --------------------------------------------------
# 3. PRODUCT MATCHING ENGINE TESTS
# --------------------------------------------------

def test_product_matching_precision_and_no_false_exact_matches():
    matcher = ProductMatchingEngine()

    def mk(title, vendor=None, sku=None, gtin=None):
        return {
            "title": title,
            "vendor": vendor,
            "sku": sku,
            "gtin": gtin,
            "variants": [],
        }

    # Identical brand + title -> Exact
    r1 = matcher.score_pair(mk("Alpine Trail Jacket", "Summit"), mk("Alpine Trail Jacket", "Summit"))
    assert r1["classification"] == ProductMatchingEngine.EXACT

    # Slightly different word order / separator -> Probable (or Exact via GTIN)
    r2 = matcher.score_pair(
        mk("Summit Trail Jacket - Men's", "Summit"),
        mk("Men's Summit Trail Jacket", "Summit"),
    )
    assert r2["classification"] in (ProductMatchingEngine.PROBABLE, ProductMatchingEngine.EXACT)

    # Same brand, different model numbers -> MUST be Unmatched (never Exact!)
    r3 = matcher.score_pair(mk("Acme Runner Pro 100", "Acme"), mk("Acme Runner Pro 200", "Acme"))
    assert r3["classification"] == ProductMatchingEngine.UNMATCHED

    # Different product types with similar words -> Unmatched
    r4 = matcher.score_pair(mk("Organic Cotton Crew T-Shirt", "Eco"), mk("Organic Cotton Hoodie", "Eco"))
    assert r4["classification"] == ProductMatchingEngine.UNMATCHED

    # Different color in title -> Possible (needs human review), never Exact!
    r5 = matcher.score_pair(mk("Merino Wool Tee Black", "Peak"), mk("Merino Wool Tee Blue", "Peak"))
    assert r5["classification"] == ProductMatchingEngine.POSSIBLE
    assert r5["needs_human_review"] is True

    # Genuine GTIN match -> Exact
    r6 = matcher.score_pair(
        mk("Trail Bottle", "Hydro", gtin="012345678905"),
        mk("Hydro Insulated Trail Bottle", "Hydro", gtin="012345678905"),
    )
    assert r6["classification"] == ProductMatchingEngine.EXACT
    assert r6["method"] == "gtin_barcode"


# --------------------------------------------------
# 4. PRICE COMPARISON ENGINE TESTS
# --------------------------------------------------

def test_price_comparison_math_and_currency_guards():
    cases = [
        # Competitor cheaper: (80 - 100) / 100 = -20.0%
        {
            "match_id": "M1",
            "classification": "Exact Match",
            "client_price": 100.0,
            "competitor_price": 80.0,
            "client_currency": "USD",
            "competitor_currency": "USD",
        },
        # Client cheaper: (125 - 100) / 100 = +25.0%
        {
            "match_id": "M2",
            "classification": "Exact Match",
            "client_price": 100.0,
            "competitor_price": 125.0,
            "client_currency": "USD",
            "competitor_currency": "USD",
        },
        # Same price
        {
            "match_id": "M3",
            "classification": "Probable Match",
            "client_price": 50.0,
            "competitor_price": 50.0,
            "client_currency": "USD",
            "competitor_currency": "USD",
        },
        # Currency mismatch -> Not comparable (no assumed FX rate)
        {
            "match_id": "M4",
            "classification": "Exact Match",
            "client_price": 50.0,
            "competitor_price": 65.0,
            "client_currency": "USD",
            "competitor_currency": "CAD",
        },
        # Missing price -> Price unavailable
        {
            "match_id": "M5",
            "classification": "Exact Match",
            "client_price": 50.0,
            "competitor_price": None,
            "client_currency": "USD",
            "competitor_currency": "USD",
        },
        # Zero price -> Not comparable
        {
            "match_id": "M6",
            "classification": "Exact Match",
            "client_price": 0.0,
            "competitor_price": 25.0,
            "client_currency": "USD",
            "competitor_currency": "USD",
        },
    ]
    rows, summary = PriceComparisonEngine.compare_all(cases)
    assert len(rows) == 6
    assert rows[0]["absolute_price_diff"] == -20.0
    assert rows[0]["percentage_price_diff"] == -20.0
    assert rows[0]["price_position"] == PriceComparisonEngine.COMPETITOR_CHEAPER

    assert rows[1]["absolute_price_diff"] == 25.0
    assert rows[1]["percentage_price_diff"] == 25.0
    assert rows[1]["price_position"] == PriceComparisonEngine.CLIENT_CHEAPER

    assert rows[2]["price_position"] == PriceComparisonEngine.SAME_PRICE
    assert rows[3]["price_position"] == PriceComparisonEngine.NOT_COMPARABLE
    assert rows[4]["price_position"] == PriceComparisonEngine.PRICE_UNAVAILABLE
    assert rows[5]["price_position"] == PriceComparisonEngine.NOT_COMPARABLE

    assert summary["comparable_count"] == 3
    assert summary["not_comparable_count"] == 2
    assert summary["price_unavailable_count"] == 1


# --------------------------------------------------
# 5. END-TO-END INTELLIGENCE & 3 EXCEL WORKBOOKS TEST
# --------------------------------------------------

def test_end_to_end_multi_store_intelligence_and_three_excel_workbooks(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROGRESS_DIR", tmp_path)
    client_srv, client_url = _start_multi_server(
        {
            "/": (200, "text/html", _shopify_html("USD")),
            "/products.json?limit=5&page=1": (
                200,
                "application/json",
                json.dumps(
                    {
                        "products": [
                            _sample_product(
                                1,
                                "Summit Insulated Puffer",
                                "summit-insulated-puffer",
                                vendor="NorthWear",
                                category="Outerwear",
                                price="200.00",
                                sku="SIP-1",
                                barcode="840000000001",
                                variants=[
                                    {"id": 11, "title": "S", "sku": "SIP-S", "barcode": "840000000001", "price": "180.00", "available": True},
                                    {"id": 12, "title": "L", "sku": "SIP-L", "barcode": "840000000002", "price": "220.00", "available": True},
                                ],
                            ),
                            _sample_product(
                                2,
                                "Client Exclusive Merino Scarf",
                                "client-merino-scarf",
                                vendor="NorthWear",
                                category="Accessories",
                                price="45.00",
                                sku="CMS-1",
                            ),
                        ]
                    }
                ),
            ),
        }
    )
    comp_srv, comp_url = _start_multi_server(
        {
            "/": (200, "text/html", _shopify_html("USD")),
            "/products.json?limit=5&page=1": (
                200,
                "application/json",
                json.dumps(
                    {
                        "products": [
                            _sample_product(
                                10,
                                "Summit Insulated Puffer",
                                "summit-insulated-puffer",
                                vendor="NorthWear",
                                category="Outerwear",
                                price="160.00",
                                sku="SIP-1",
                                barcode="840000000001",
                            ),
                            _sample_product(
                                11,
                                "Competitor Canvas Tote",
                                "competitor-canvas-tote",
                                vendor="GearCo",
                                category="Bags",
                                price="35.00",
                                sku="CCT-1",
                            ),
                        ]
                    }
                ),
            ),
        }
    )

    def factory():
        s = AgencyScraper()
        s.requests_engine.delay = 0
        s.csv_exporter.output_dir = tmp_path
        s.excel_exporter.output_dir = tmp_path
        return s

    try:
        runner = AgencyScraper()
        runner.requests_engine.delay = 0
        runner.csv_exporter.output_dir = tmp_path
        runner.excel_exporter.output_dir = tmp_path

        # Patch factory usage cleanly via MultiStoreJobManager test or monkeypatch
        with patch("intelligence.multi_store_manager.AgencyScraper", side_effect=factory):
            intel_res, paths = runner.run_multi_store_intelligence(
                client_url=client_url,
                competitors=[{"url": comp_url, "limit": 5}],
                client_limit=5,
                job_prefix="e2e_intel",
                resume=False,
                output_dir=tmp_path,
            )

        assert len(intel_res.standardized_client_products) == 2
        assert len(intel_res.standardized_competitor_products) == 2
        assert len(intel_res.matches) == 1
        assert intel_res.matches[0]["classification"] == ProductMatchingEngine.EXACT
        assert len(intel_res.potential_catalog_gaps) == 1
        assert intel_res.potential_catalog_gaps[0]["product_title"] == "Competitor Canvas Tote"
        assert len(intel_res.client_only_products) == 1
        assert intel_res.client_only_products[0]["product_title"] == "Client Exclusive Merino Scarf"
        assert intel_res.price_comparisons[0]["absolute_price_diff"] == -20.0  # 160 - 180 min variant price

        wb1 = openpyxl.load_workbook(paths["client_workbook"])
        assert wb1.sheetnames == [
            "Cover",
            "Executive Summary",
            "All Products",
            "Product Variants",
            "Product Details",
            "Data Quality Report",
            "Validation Errors",
            "Extraction Metadata",
        ]
        assert wb1["All Products"].max_row == 6  # header at row 4 + 2 rows
        assert wb1["Product Variants"].max_row == 7  # 2 variants + 1 default variant

        wb2 = openpyxl.load_workbook(paths["competitor_workbook"])
        assert wb2.sheetnames == [
            "Cover",
            "Competitor Summary",
            "All Competitor Products",
            "Product Variants",
            "Store-Wise Product Data",
            "Data Quality Report",
            "Validation Errors",
            "Extraction Metadata",
        ]
        assert wb2["All Competitor Products"].max_row == 6

        wb3 = openpyxl.load_workbook(paths["intelligence_workbook"])
        assert wb3.sheetnames == [
            "Cover",
            "Executive Summary",
            "Store Comparison",
            "Matched Products",
            "Price Differences",
            "Missing From Client Store",
            "Missing From Competitor Stores",
            "Unmatched Products",
            "Competitor-Wise Analysis",
            "Product Opportunity Analysis",
            "Category Analysis",
            # PriceEye features (2026-11-26): monitoring dashboard sheets.
            "Monitoring Dashboard",
            "Price Position",
            "Largest Price Gaps",
            "Top Products To Add",
            "Data Quality Summary",
        ]
        assert all(len(name) <= 31 for name in wb3.sheetnames)
        assert wb3["Matched Products"].max_row == 5  # 1 match
        assert wb3["Price Differences"].max_row == 5
        assert wb3["Missing From Client Store"].max_row == 5
        assert wb3["Missing From Competitor Stores"].max_row == 5
        # P0 v3: canonical categories merge raw labels — "Bags" and
        # "Accessories" both map to "Accessories Bags", and "Outerwear"
        # maps to "Apparel", so both canonical categories are Shared:
        # header at row 4 + 2 rows, no competitor-only canonical category.
        assert wb3["Category Analysis"].max_row == 6
        assert wb3["Category Analysis"].cell(row=5, column=1).value == "Accessories Bags"
        assert "Bags" in (wb3["Category Analysis"].cell(row=5, column=2).value or "")
        assert wb3["Category Analysis"].cell(row=5, column=3).value == "Shared category"
        assert wb3["Category Analysis"].cell(row=6, column=1).value == "Apparel"
        assert wb3["Category Analysis"].cell(row=6, column=3).value == "Shared category"
        assert intel_res.client_store.output_location != intel_res.competitor_stores[0].output_location
    finally:
        client_srv.shutdown()
        client_srv.server_close()
        comp_srv.shutdown()
        comp_srv.server_close()


# --------------------------------------------------
# 6. STREAMLIT MULTI-STORE INTELLIGENCE UI TEST
# --------------------------------------------------

def test_streamlit_multi_store_intelligence_mode(tmp_path):
    from streamlit.testing.v1 import AppTest

    fake_client = StoreJobResult(
        store_id="client_c",
        store_url="https://client.example",
        store_domain="client.example",
        store_name="Client",
        store_role="client",
        requested_limit=250,
        extracted_count=1,
        status="completed",
        platform_detected="shopify",
        records=[_sample_product(1, "Demo Product", "demo-product", price="50.00")],
    )
    fake_comp = StoreJobResult(
        store_id="comp_1",
        store_url="https://comp.example",
        store_domain="comp.example",
        store_name="Comp",
        store_role="competitor",
        requested_limit=250,
        extracted_count=1,
        status="completed",
        platform_detected="shopify",
        records=[_sample_product(2, "Demo Product", "demo-product", price="45.00")],
    )
    fake_res = IntelligenceEngine().analyze([fake_client, fake_comp])
    fake_paths = IntelligenceExcelExporter(output_dir=tmp_path).export_all(fake_res)

    app_path = str(config.BASE_DIR / "app.py")
    with patch(
        "main.AgencyScraper.run_multi_store_intelligence",
        return_value=(fake_res, fake_paths),
    ):
        at = AppTest.from_file(app_path, default_timeout=15)
        at.run()
        at.sidebar.selectbox[0].set_value("Multi-Store Intelligence").run()
        # Client URL + Competitor 1 URL
        at.text_input(key="intel_client_url").set_value("https://client.example").run()
        at.text_input(key="intel_comp_url_0").set_value("https://comp.example").run()
        at.button(key="intel_start_btn").click().run()
        assert not at.exception
        assert len(at.dataframe) >= 1


# --------------------------------------------------
# 7. ITERATION ONE DATA ACCURACY & INTELLIGENCE TESTS
# --------------------------------------------------

def test_matching_category_compatibility_prevents_cosmetics_vs_clothing_false_match():
    matcher = ProductMatchingEngine()

    def mk(title, vendor=None, sku=None, gtin=None, category=None):
        return {
            "title": title,
            "vendor": vendor,
            "sku": sku,
            "gtin": gtin,
            "product_type": category,
            "variants": [],
        }

    # Cosmetics serum vs Clothing jacket with identical marketing phrase/SKU must NOT match
    r_cosmetic_vs_apparel = matcher.score_pair(
        mk("Glow Essentials Jacket", vendor="PureLife", sku="GLW-10", category="Clothing"),
        mk("Glow Essentials Jacket Lip Balm Cream", vendor="PureLife", sku="GLW-10", category="Cosmetics"),
    )
    assert r_cosmetic_vs_apparel["classification"] == ProductMatchingEngine.UNMATCHED
    assert r_cosmetic_vs_apparel["category_compatibility"].startswith("Incompatible")

    # Identical SKU across incompatible domains (electronics vs skincare) rejected cleanly
    r_sku_conflict = matcher.score_pair(
        mk("Daily Hydrating Moisturizer", vendor="Aura", sku="UNIV-99", category="Skincare"),
        mk("Daily Wireless Headphones", vendor="Aura", sku="UNIV-99", category="Electronics"),
    )
    assert r_sku_conflict["classification"] == ProductMatchingEngine.UNMATCHED
    assert r_sku_conflict["method"] == "sku_category_conflict"

    # GTIN match with domain conflict is downgraded to Probable Match needing manual review
    r_gtin_conflict = matcher.score_pair(
        mk("Eco Trail Cap", vendor="BrandX", gtin="123456789012", category="Apparel"),
        mk("Eco Trail Supplement", vendor="BrandX", gtin="123456789012", category="Health Supplement"),
    )
    assert r_gtin_conflict["classification"] == ProductMatchingEngine.PROBABLE
    assert r_gtin_conflict["needs_human_review"] is True


def test_catalog_gap_distinguishes_competitor_only_vs_review_opportunities():
    from intelligence.catalog_gap import CatalogGapAnalyzer

    client_products = [
        {"title": "TreeFleece Hoodie", "product_type": "Hoodies & Sweatshirts", "price": 78.0}
    ]
    unmatched_comp = [
        {
            "store_domain": "comp.example",
            "store_name": "Comp",
            "product_id": "1",
            "title": "Digital Gift Card",
            "product_url": "https://comp.example/products/gift-card",
            "product_type": "Gift Cards",
            "price": 50.0,
            "currency": "USD",
            "validation_status": "Validated",
        },
        {
            "store_domain": "comp.example",
            "store_name": "Comp",
            "product_id": "2",
            "title": "Replacement Zipper Pull Kit",
            "product_url": "https://comp.example/products/zipper-kit",
            "product_type": "Repair Accessories",
            "price": 0.0,
            "currency": "USD",
            "validation_status": "Valid with Warnings",
        },
        {
            "store_domain": "comp.example",
            "store_name": "Comp",
            "product_id": "3",
            "title": "Organic Lip Gloss",
            "product_url": "https://comp.example/products/lip-gloss",
            "product_type": "Cosmetics",
            "price": 18.0,
            "currency": "USD",
            "validation_status": "Validated",
        },
        {
            "store_domain": "comp.example",
            "store_name": "Comp",
            "product_id": "4",
            "title": "Recycled Fleece Vest",
            "product_url": "https://comp.example/products/fleece-vest",
            "product_type": "Outerwear",
            "price": 95.0,
            "currency": "USD",
            "validation_status": "Validated",
        },
    ]
    all_gaps = CatalogGapAnalyzer.build_potential_gaps(unmatched_comp, client_products=client_products)
    assert len(all_gaps) == 4
    by_title = {r["product_title"]: r for r in all_gaps}
    assert by_title["Digital Gift Card"]["opportunity_classification"] == CatalogGapAnalyzer.COMP_ONLY_UTILITY
    assert by_title["Replacement Zipper Pull Kit"]["opportunity_classification"] == CatalogGapAnalyzer.COMP_ONLY_UTILITY
    assert by_title["Organic Lip Gloss"]["opportunity_classification"] == CatalogGapAnalyzer.COMP_ONLY_OUT_OF_SCOPE
    assert by_title["Recycled Fleece Vest"]["opportunity_classification"] == CatalogGapAnalyzer.OPPORTUNITY_REVIEW
    assert "does not measure customer demand" in by_title["Recycled Fleece Vest"]["opportunity_note"].lower()

    vetted = CatalogGapAnalyzer.build_review_opportunities(all_gaps)
    assert [v["product_title"] for v in vetted] == ["Recycled Fleece Vest"]


def test_quality_vs_extraction_completeness_metrics():
    # Exact Master Instruction numeric scenario: requested=500, extracted=420, validated=410, invalid=10
    records = [
        {
            "product_id": f"ok-{i}",
            "product_name": f"Valid Shirt {i}",
            "product_url": f"https://c.example/products/shirt-{i}",
            "vendor": "Brand",
            "price": 30.0,
            "currency": "USD",
            "sku": f"SH-{i}",
            "variants": [{"variant_id": f"v-{i}", "price": 30.0}],
            "images": [f"https://c.example/img/{i}.jpg"],
        }
        for i in range(410)
    ] + [
        {
            "product_id": f"bad-{i}",
            "product_name": f"Broken Item {i}",
            "product_url": "not-a-url",
            "price": -5.0,
        }
        for i in range(10)
    ]
    store_res = StoreJobResult(
        store_id="client_500",
        store_url="https://c.example",
        store_domain="c.example",
        store_name="C",
        store_role="client",
        requested_limit=500,
        extracted_count=420,
        status="completed",
        records=records,
    )
    unique, dupes = DataStandardizer.standardize_store_products(store_res)
    classified, qr = DataQualityEngine.evaluate_store(store_res, unique, dupes)
    assert len(classified) == 420
    assert qr.requested_limit == 500
    assert qr.products_extracted == 420
    assert qr.missing_requested_records == 80
    assert qr.extraction_completion_pct == 84.0
    assert qr.valid_usable_records == 410
    assert qr.invalid_records == 10


def test_standardizer_deduplicates_variants_and_clears_invalid_compare_at_price():
    store_res = StoreJobResult(
        store_id="c_var",
        store_url="https://c.example",
        store_domain="c.example",
        store_name="C",
        store_role="client",
        requested_limit=5,
        records=[
            {
                "product_id": "77",
                "product_name": "Merino Tee",
                "product_url": "https://c.example/products/merino-tee",
                "vendor": "Eco",
                "price": 50.0,
                "compare_at_price": 40.0,  # invalid compare_at < price
                "currency": "USD",
                "variants": [
                    {"variant_id": "771", "title": "S", "sku": "MT-S", "price": 50.0, "compare_at_price": 45.0},
                    {"variant_id": "771", "title": "S", "sku": "MT-S", "price": 50.0, "compare_at_price": 45.0},
                    {"variant_id": "772", "title": "M", "sku": "MT-M", "price": 55.0, "compare_at_price": 70.0},
                ],
                "images": ["https://c.example/tee.jpg"],
            }
        ],
    )
    unique, _ = DataStandardizer.standardize_store_products(store_res)
    assert len(unique[0]["variants"]) == 2
    assert unique[0]["variants"][0]["compare_at_price"] is None
    assert unique[0]["variants"][1]["compare_at_price"] == 70.0
    assert unique[0]["compare_at_price"] == 70.0

    comp_row = PriceComparisonEngine.compare_match(
        {
            "match_id": "R1",
            "classification": "Exact Match",
            "client_price": 50.0,
            "competitor_price": 45.0,
            "client_currency": "USD",
            "competitor_currency": "USD",
            "client_price_min": 50.0,
            "client_price_max": 55.0,
            "competitor_price_min": 45.0,
            "competitor_price_max": 45.0,
        }
    )
    assert "Client variants range 50.00-55.00" in comp_row["note"]


# --------------------------------------------------
# 8. ITERATION TWO MULTI-STORE RELIABILITY & WORKBOOK TESTS
# --------------------------------------------------

def test_multi_store_empty_catalog_and_cookie_isolation(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROGRESS_DIR", tmp_path)
    seen_cookies = []

    class CookieHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen_cookies.append((self.headers.get("Host"), self.headers.get("Cookie")))
            if self.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Set-Cookie", "store_session=secret123; Path=/")
                self.end_headers()
                self.wfile.write(_shopify_html("USD").encode("utf-8"))
                return
            if self.path.startswith("/products.json"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"products": [_sample_product(1, "Solo Tee", "solo-tee")]}).encode("utf-8"))
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    srv_a = HTTPServer(("127.0.0.1", 0), CookieHandler)
    Thread(target=srv_a.serve_forever, daemon=True).start()
    url_a = f"http://127.0.0.1:{srv_a.server_address[1]}"

    # Store B has 0 products (empty catalog) and captures any leaked Cookie header
    empty_b_cookies = []

    class EmptyHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Cookie"):
                empty_b_cookies.append(self.headers.get("Cookie"))
            if self.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(_shopify_html("USD").encode("utf-8"))
                return
            if self.path.startswith("/products.json"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"products": []}).encode("utf-8"))
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    srv_b = HTTPServer(("127.0.0.1", 0), EmptyHandler)
    Thread(target=srv_b.serve_forever, daemon=True).start()
    url_b = f"http://127.0.0.1:{srv_b.server_address[1]}"

    def factory():
        s = AgencyScraper()
        s.requests_engine.delay = 0
        s.csv_exporter.output_dir = tmp_path
        s.excel_exporter.output_dir = tmp_path
        return s

    try:
        configs, errs = StoreManager.build_store_configs(
            client_url=url_a,
            client_limit=2,
            competitors=[{"url": url_b, "limit": 5}],
            job_prefix="iso_test",
            resume=False,
        )
        assert not errs
        res = MultiStoreJobManager(scraper_factory=factory).run_stores(configs)
        assert len(res) == 2
        assert empty_b_cookies == []  # cookies cleared between stores!
        assert res[0].extracted_count == 1
        assert res[1].status == "completed"
        assert res[1].extracted_count == 0
        assert "0 public products" in (res[1].error_message or "")
    finally:
        for srv in (srv_a, srv_b):
            srv.shutdown()
            srv.server_close()


def test_multi_store_independent_limits_partial_failure_resume_and_workbook_opportunities(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(config, "PROGRESS_DIR", tmp_path)

    client_srv, client_url = _start_multi_server(
        {
            "/": (200, "text/html", _shopify_html("USD")),
            "/products.json?limit=2&page=1": (
                200,
                "application/json",
                json.dumps(
                    {
                        "products": [
                            _sample_product(1, "Eco Trail Hoodie", "eco-trail-hoodie", category="Apparel", price="80.00", sku="ETH-1"),
                            _sample_product(2, "Recycled Cotton Tee", "recycled-tee", category="Apparel", price="35.00", sku="RCT-2"),
                            _sample_product(3, "Extra Client Item Should Cap", "extra-cap", category="Apparel", price="25.00", sku="EC-3"),
                        ]
                    }
                ),
            ),
        }
    )

    # Comp 1 returns 2 items total but has limit=1 -> must enforce independent cap=1
    comp1_srv, comp1_url = _start_multi_server(
        {
            "/": (200, "text/html", _shopify_html("USD")),
            "/products.json?limit=1&page=1": (
                200,
                "application/json",
                json.dumps(
                    {
                        "products": [
                            _sample_product(101, "Eco Trail Hoodie", "eco-trail-hoodie", category="Apparel", price="70.00", sku="ETH-1"),
                        ]
                    }
                ),
            ),
        }
    )

    # Comp 2 succeeds on /products.json (2 items: 1 utility Gift Card, 1 genuine Jacket opportunity),
    # then hits 429 when checking /sitemap.xml for remaining requested item 3;
    # on resume (after unblocking sitemap + product page), fetches item 3 cleanly.
    comp2_state = {"block_sitemap": True}

    class PartialCompHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            host = self.headers.get("Host")
            base = f"http://{host}"
            # P0 v3: the pinned ?currency=USD must not break exact route matching.
            from urllib.parse import parse_qsl, urlencode
            _qs = [(k, v) for k, v in parse_qsl(self.path.split("?", 1)[1]) if k != "currency"] if "?" in self.path else []
            self.path = self.path.split("?", 1)[0] + (("?" + urlencode(_qs)) if _qs else "")
            if self.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(_shopify_html("USD").encode("utf-8"))
                return
            if self.path == "/products.json?limit=3&page=1":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                payload = {
                    "products": [
                        _sample_product(201, "Store Gift Card", "gift-card", category="Gift Card", price="50.00", sku="GC-1"),
                        _sample_product(202, "Alpine Rain Jacket", "alpine-rain-jacket", category="Outerwear", price="140.00", sku="ARJ-2"),
                    ]
                }
                self.wfile.write(json.dumps(payload).encode("utf-8"))
                return
            if self.path == "/sitemap.xml":
                if comp2_state["block_sitemap"]:
                    self.send_response(429)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Retry-After", "120")
                    self.end_headers()
                    self.wfile.write(b'{"errors":"Too Many Requests"}')
                    return
                xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    f"<url><loc>{base}/products/merino-beanie</loc></url>"
                    "</urlset>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.end_headers()
                self.wfile.write(xml.encode("utf-8"))
                return
            if self.path == "/products/merino-beanie.json":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps(
                        {
                            "product": _sample_product(
                                203,
                                "Resumed Merino Beanie",
                                "merino-beanie",
                                category="Accessories",
                                price="32.00",
                                sku="RMB-3",
                            )
                        }
                    ).encode("utf-8")
                )
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    comp2_srv = HTTPServer(("127.0.0.1", 0), PartialCompHandler)
    Thread(target=comp2_srv.serve_forever, daemon=True).start()
    comp2_url = f"http://127.0.0.1:{comp2_srv.server_address[1]}"

    def factory():
        s = AgencyScraper()
        s.requests_engine.delay = 0
        s.requests_engine.max_429_retries = 0
        s.csv_exporter.output_dir = tmp_path
        s.excel_exporter.output_dir = tmp_path
        return s

    try:
        runner = AgencyScraper()
        runner.requests_engine.delay = 0
        runner.csv_exporter.output_dir = tmp_path
        runner.excel_exporter.output_dir = tmp_path

        with patch("intelligence.multi_store_manager.AgencyScraper", side_effect=factory):
            intel1, paths1 = runner.run_multi_store_intelligence(
                client_url=client_url,
                competitors=[
                    {"url": comp1_url, "limit": 1},
                    {"url": comp2_url, "limit": 3},
                ],
                client_limit=2,
                job_prefix="multi_it2",
                resume=False,
                output_dir=tmp_path,
            )

        assert intel1.client_store.extracted_count == 2
        assert intel1.competitor_stores[0].extracted_count == 1
        assert intel1.competitor_stores[0].status == "completed"
        assert intel1.competitor_stores[1].status == "rate_limited"
        assert intel1.competitor_stores[1].extracted_count == 2  # partial preserved!

        # Verify Excel workbooks separate vetted opportunities from Gift Card
        wb3 = openpyxl.load_workbook(paths1["intelligence_workbook"])
        missing_headers = [c.value for c in wb3["Missing From Client Store"][4]]
        assert "Opportunity Classification" in missing_headers
        opp_titles = [
            wb3["Product Opportunity Analysis"].cell(row=r, column=4).value
            for r in range(5, wb3["Product Opportunity Analysis"].max_row + 1)
        ]
        assert "Alpine Rain Jacket" in opp_titles
        assert "Store Gift Card" not in opp_titles

        # Store Comparison includes separated Extraction Completion % and Valid Usable Records
        sc_headers = [c.value for c in wb3["Store Comparison"][4]]
        assert "Extraction Completion %" in sc_headers
        assert "Missing Requested" in sc_headers
        assert "Valid Usable Records" in sc_headers

        # Unblock Comp 2 sitemap and resume -> should gather item 3 via checkpoint
        comp2_state["block_sitemap"] = False
        with patch("intelligence.multi_store_manager.AgencyScraper", side_effect=factory):
            intel2, _ = runner.run_multi_store_intelligence(
                client_url=client_url,
                competitors=[
                    {"url": comp1_url, "limit": 1},
                    {"url": comp2_url, "limit": 3},
                ],
                client_limit=2,
                job_prefix="multi_it2",
                resume=True,
                output_dir=tmp_path,
            )
        assert intel2.competitor_stores[1].status == "completed"
        assert intel2.competitor_stores[1].extracted_count == 3
    finally:
        for srv in (client_srv, comp1_srv, comp2_srv):
            srv.shutdown()
            srv.server_close()


