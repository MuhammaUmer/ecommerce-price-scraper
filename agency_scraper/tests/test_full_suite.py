import compileall
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib
import json
from pathlib import Path
from threading import Thread
from unittest.mock import Mock, patch

import openpyxl
import pandas as pd
import pytest
import requests

import config
from engines.exceptions import (
    AccessRestrictedError,
    NetworkTimeoutError,
    NotFoundError,
    RateLimitError,
    ServerError,
)
import engines.requests_engine as request_module
from engines.requests_engine import RequestsEngine
from exporters.csv_exporter import CSVExporter
from exporters.excel_exporter import ExcelExporter
from extractors.business import BusinessExtractor
from extractors.ecommerce import EcommerceExtractor
from extractors.ecommerce_normalizer import EcommerceNormalizer
from extractors.platform_detector import PlatformDetector
from extractors.shopify import ShopifyExtractor
from main import AgencyScraper
from processors.progress_manager import ProgressManager


def _start_server(routes):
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
            if isinstance(body, bytes):
                self.wfile.write(body)
            else:
                self.wfile.write(str(body).encode("utf-8"))

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


# --------------------------------------------------
# A. PROJECT INTEGRITY
# --------------------------------------------------

def test_project_integrity_imports_and_compile():
    modules = [
        "config",
        "main",
        "engines.exceptions",
        "engines.requests_engine",
        "engines.playwright_engine",
        "extractors.base_extractor",
        "extractors.ecommerce_discovery",
        "extractors.ecommerce_normalizer",
        "extractors.ecommerce_parser",
        "extractors.platform_detector",
        "extractors.shopify",
        "extractors.ecommerce",
        "extractors.business",
        "extractors.platforms.woocommerce",
        "extractors.platforms.magento",
        "extractors.platforms.bigcommerce",
        "extractors.platforms.generic",
        "processors.cleaner",
        "processors.deduplicator",
        "processors.validator",
        "processors.progress_manager",
        "exporters.formatter",
        "exporters.csv_exporter",
        "exporters.excel_exporter",
    ]
    for mod in modules:
        importlib.import_module(mod)

    compiled = compileall.compile_dir(str(config.BASE_DIR), quiet=1)
    assert compiled is True


# --------------------------------------------------
# B. REQUEST ENGINE TESTS
# --------------------------------------------------

def test_request_engine_status_classifications():
    engine = RequestsEngine(delay=0, max_retries=2, backoff_factor=1.0)
    orig_sleep = request_module.time.sleep
    request_module.time.sleep = Mock()

    try:
        # 200 OK
        r_ok = Mock(status_code=200, text="<html>ok</html>")
        r_ok.raise_for_status.return_value = None
        engine.session.get = Mock(return_value=r_ok)
        assert engine.get_html("https://example.com") == "<html>ok</html>"

        # 404 Not Found
        r_404 = Mock(status_code=404)
        engine.session.get = Mock(return_value=r_404)
        with pytest.raises(NotFoundError):
            engine.get_html("https://example.com/missing")

        # 403 Forbidden
        r_403 = Mock(status_code=403)
        engine.session.get = Mock(return_value=r_403)
        with pytest.raises(AccessRestrictedError):
            engine.get_html("https://example.com/blocked")

        # 503 Temporary server failure -> recovers on retry 2
        r_503 = Mock(status_code=503)
        engine.session.get = Mock(side_effect=[r_503, r_ok])
        assert engine.get_html("https://example.com/flaky") == "<html>ok</html>"
        assert engine.session.get.call_count == 2

        # Persistent 503 -> ServerError
        engine.session.get = Mock(return_value=r_503)
        with pytest.raises(ServerError):
            engine.get_html("https://example.com/down")

        # Timeout -> NetworkTimeoutError
        engine.session.get = Mock(side_effect=requests.Timeout("timed out"))
        with pytest.raises(NetworkTimeoutError):
            engine.get_html("https://example.com/slow")
    finally:
        request_module.time.sleep = orig_sleep
        engine.close()


# --------------------------------------------------
# C. SHOPIFY TESTS
# --------------------------------------------------

def test_shopify_json_pagination_variants_images_and_no_invented_currency(tmp_path):
    routes = {
        "/": (200, "text/html", "<html><head></head><body>Store</body></html>"),
        "/products.json?limit=5&page=1": (
            200,
            "application/json",
            json.dumps(
                {
                    "products": [
                        {
                            "id": 101,
                            "title": "Merino Tee",
                            "handle": "merino-tee",
                            "vendor": "NorthPeak",
                            "product_type": "Apparel",
                            "body_html": "<p>Soft <b>merino</b> wool tee.</p>",
                            "tags": ["wool", "summer"],
                            "options": [{"name": "Size", "values": ["S", "M"]}],
                            "images": [
                                {"src": "https://cdn.shopify.com/s/files/1/tee1.jpg"},
                                {"src": "//cdn.shopify.com/s/files/1/tee2.jpg"},
                            ],
                            "variants": [
                                {
                                    "id": 1001,
                                    "title": "S",
                                    "sku": "MT-S",
                                    "price": "45.00",
                                    "compare_at_price": "55.00",
                                    "available": True,
                                    "option1": "S",
                                },
                                {
                                    "id": 1002,
                                    "title": "M",
                                    "sku": "MT-M",
                                    "price": "48.00",
                                    "compare_at_price": None,
                                    "available": False,
                                    "option1": "M",
                                },
                            ],
                        }
                    ]
                }
            ),
        ),
    }

    server, base_url = _start_server(routes)
    engine = RequestsEngine(delay=0)
    pm = ProgressManager(progress_dir=tmp_path)
    try:
        extractor = ShopifyExtractor(engine, progress_manager=pm)
        products = extractor.extract(
            base_url, max_products=5, job_name="shopify_unit", resume=False
        )
        assert len(products) == 1
        p = products[0]
        for field in EcommerceNormalizer.SCHEMA_FIELDS:
            assert field in p
        assert p["product_name"] == "Merino Tee"
        assert p["brand"] == "NorthPeak"
        assert p["vendor"] == "NorthPeak"
        assert p["category"] == "Apparel"
        assert p["description"] == "Soft merino wool tee."
        assert p["price"] == 45.0
        assert p["price_min"] == 45.0
        assert p["price_max"] == 48.0
        assert p["compare_at_price"] == 55.0
        assert p["currency"] is None  # Must NOT invent missing currency
        assert p["variant_count"] == 2
        assert p["variants"][0]["options"] == {"Size": "S"}
        assert len(p["images"]) == 2
        assert p["images"][1].startswith("http")
        assert p["availability"] == "in_stock"
    finally:
        engine.close()
        server.shutdown()
        server.server_close()


def test_shopify_sitemap_and_js_cents_and_html_jsonld_fallback(tmp_path):
    sitemap_index = """<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex>
      <sitemap><loc>{base}/sitemap_products_1.xml</loc></sitemap>
    </sitemapindex>"""

    sitemap_products = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset>
      <url><loc>{base}/products/cents-hat</loc></url>
      <url><loc>{base}/products/ld-bag</loc></url>
    </urlset>"""

    cents_hat_js = json.dumps(
        {
            "id": 202,
            "title": "Cents Hat",
            "handle": "cents-hat",
            "vendor": "CapCo",
            "type": "Hats",
            "description": "<p>Warm hat</p>",
            "price": 2999,
            "compare_at_price": 3999,
            "available": True,
            "images": ["//cdn.shopify.com/hat.jpg"],
            "variants": [
                {
                    "id": 2001,
                    "title": "Default",
                    "sku": "HAT-1",
                    "price": 2999,
                    "compare_at_price": 3999,
                    "available": True,
                }
            ],
        }
    )

    ld_bag_html = """<html><head>
    <script type="application/ld+json">
    {
      "@context": "https://schema.org/",
      "@type": "Product",
      "name": "Canvas Bag",
      "sku": "BAG-9",
      "description": "Durable bag",
      "brand": {"@type": "Brand", "name": "CarryAll"},
      "offers": {"@type": "Offer", "price": "79.50", "priceCurrency": "EUR", "availability": "https://schema.org/InStock"}
    }
    </script></head><body><h1>Canvas Bag</h1></body></html>"""

    # Start server first to get dynamic port for sitemap URLs
    routes = {}
    server, base_url = _start_server(routes)
    routes.update(
        {
            "/": (200, "text/html", "<html><body>Shopify</body></html>"),
            "/sitemap.xml": (200, "application/xml", sitemap_index.format(base=base_url)),
            "/sitemap_products_1.xml": (
                200,
                "application/xml",
                sitemap_products.format(base=base_url),
            ),
            "/products/cents-hat.js": (200, "application/json", cents_hat_js),
            "/products/ld-bag": (200, "text/html", ld_bag_html),
        }
    )

    engine = RequestsEngine(delay=0)
    pm = ProgressManager(progress_dir=tmp_path)
    try:
        extractor = ShopifyExtractor(engine, progress_manager=pm)
        products = extractor.extract(
            base_url, max_products=5, job_name="shopify_fallback", resume=False
        )
        assert len(products) == 2
        hat = next(p for p in products if p["handle"] == "cents-hat")
        bag = next(p for p in products if p["handle"] == "ld-bag")
        assert hat["price"] == 29.99
        assert hat["compare_at_price"] == 39.99
        assert bag["product_name"] == "Canvas Bag"
        assert bag["price"] == 79.50
        assert bag["currency"] == "EUR"
        assert extractor.last_stats["discovered"] == 2
        assert extractor.last_stats["extracted"] == 2
    finally:
        engine.close()
        server.shutdown()
        server.server_close()


def test_shopify_rate_limit_preserves_partial_and_resumes(tmp_path):
    engine = RequestsEngine(delay=0, max_429_retries=0)
    pm = ProgressManager(progress_dir=tmp_path)
    extractor = ShopifyExtractor(engine, progress_manager=pm)

    sitemap_xml = """<urlset>
      <url><loc>https://shop.example/products/one</loc></url>
      <url><loc>https://shop.example/products/two</loc></url>
    </urlset>"""

    p1_json = {
        "product": {
            "id": 1,
            "title": "Item One",
            "handle": "one",
            "variants": [{"id": 11, "price": "19.00", "available": True}],
        }
    }
    p2_json = {
        "product": {
            "id": 2,
            "title": "Item Two",
            "handle": "two",
            "variants": [{"id": 22, "price": "29.00", "available": True}],
        }
    }

    def fake_get_html(url):
        if url.endswith("/sitemap.xml"):
            return sitemap_xml
        if url == "https://shop.example":
            return "<html><body>Shop</body></html>"
        raise NotFoundError("404", url=url, status_code=404)

    def fake_get_json_first_run(url):
        if "/products.json" in url:
            raise NotFoundError("404", url=url, status_code=404)
        if url.endswith("/products/one.json"):
            return p1_json
        if url.endswith("/products/two.json"):
            raise RateLimitError("429", url=url, status_code=429, retry_after=30)
        raise NotFoundError("404", url=url, status_code=404)

    engine.get_html = fake_get_html
    engine.get_json = fake_get_json_first_run

    partial = extractor.extract(
        "https://shop.example", max_products=5, job_name="rl_job", resume=False
    )
    assert len(partial) == 1
    assert partial[0]["product_name"] == "Item One"
    assert extractor.last_stats["rate_limited"] is True
    assert "https://shop.example/products/two" in extractor.last_stats["failed_urls"]

    # Now resume when rate limit clears
    def fake_get_json_resumed(url):
        if "/products.json" in url:
            raise NotFoundError("404", url=url, status_code=404)
        if url.endswith("/products/two.json"):
            return p2_json
        raise AssertionError(f"Should not re-fetch completed URL: {url}")

    engine.get_json = fake_get_json_resumed
    resumed = extractor.extract(
        "https://shop.example", max_products=5, job_name="rl_job", resume=True
    )
    assert len(resumed) == 2
    assert [p["product_name"] for p in resumed] == ["Item One", "Item Two"]
    engine.close()


# --------------------------------------------------
# D. OTHER PLATFORMS & DETECTION
# --------------------------------------------------

def test_platform_detector_all_platforms():
    assert PlatformDetector.detect_from_html('<script src="https://cdn.shopify.com/app.js"></script>') == "shopify"
    assert PlatformDetector.detect_from_html('<link href="/wp-content/plugins/woocommerce/assets/css/wc.css">') == "woocommerce"
    assert PlatformDetector.detect_from_html('<script type="text/x-magento-init">{}</script>') == "magento"
    assert PlatformDetector.detect_from_html('<script src="https://cdn11.bigcommerce.com/s-abc/stencil.js"></script>') == "bigcommerce"
    assert PlatformDetector.detect_from_html('<html><body><h1>Plain Store</h1></body></html>') == "generic"


def test_other_ecommerce_adapters():
    # WooCommerce Store API
    wc_routes = {
        "/wp-json/wc/store/v1/products": (
            200,
            "application/json",
            json.dumps(
                [
                    {
                        "id": 55,
                        "name": "WC Mug",
                        "slug": "wc-mug",
                        "permalink": "https://wc.local/product/wc-mug",
                        "sku": "MUG-55",
                        "is_in_stock": True,
                        "prices": {
                            "price": "1599",
                            "regular_price": "1999",
                            "currency_code": "USD",
                            "currency_minor_unit": 2,
                        },
                        "categories": [{"name": "Drinkware"}],
                        "images": [{"src": "https://wc.local/mug.jpg"}],
                    }
                ]
            ),
        )
    }
    wc_srv, wc_url = _start_server(wc_routes)

    # BigCommerce BCData
    bc_html = """<html><head>
    <script>var BCData = {"product_attributes": {"sku": "BC-10", "instock": true, "price": {"without_tax": {"value": 89.0, "currency": "USD"}}}};</script>
    </head><body><h1 class="productView-title">BC Lamp</h1></body></html>"""
    bc_srv, bc_url = _start_server({"/lamp": (200, "text/html", bc_html)})

    # Magento JSON-LD
    mg_html = """<html><head>
    <script type="application/ld+json">{"@type":"Product","name":"Magento Jacket","sku":"MG-99","offers":{"@type":"Offer","price":"120.00","priceCurrency":"USD","availability":"http://schema.org/InStock"}}</script>
    </head><body></body></html>"""
    mg_srv, mg_url = _start_server({"/jacket.html": (200, "text/html", mg_html)})

    # Generic OpenGraph
    gen_html = """<html><head>
    <meta property="og:title" content="Generic Desk" />
    <meta property="product:price:amount" content="249.00" />
    <meta property="product:price:currency" content="GBP" />
    <meta property="og:image" content="https://gen.local/desk.jpg" />
    </head><body></body></html>"""
    gen_srv, gen_url = _start_server({"/desk": (200, "text/html", gen_html)})

    engine = RequestsEngine(delay=0)
    try:
        ext = EcommerceExtractor(engine)

        wc_res = ext.extract(wc_url, max_products=5, platform="woocommerce")
        assert len(wc_res) == 1
        assert wc_res[0]["price"] == 15.99
        assert wc_res[0]["compare_at_price"] == 19.99
        assert wc_res[0]["currency"] == "USD"

        bc_res = ext.extract(f"{bc_url}/lamp", max_products=5, platform="bigcommerce")
        assert len(bc_res) == 1
        assert bc_res[0]["sku"] == "BC-10"
        assert bc_res[0]["price"] == 89.0

        mg_res = ext.extract(f"{mg_url}/jacket.html", max_products=5, platform="magento")
        assert len(mg_res) == 1
        assert mg_res[0]["product_name"] == "Magento Jacket"

        gen_res = ext.extract(f"{gen_url}/desk", max_products=5, platform="generic")
        assert len(gen_res) == 1
        assert gen_res[0]["product_name"] == "Generic Desk"
        assert gen_res[0]["price"] == 249.0
        assert gen_res[0]["currency"] == "GBP"
    finally:
        engine.close()
        for s in (wc_srv, bc_srv, mg_srv, gen_srv):
            s.shutdown()
            s.server_close()


# --------------------------------------------------
# E. BUSINESS EXTRACTOR TESTS
# --------------------------------------------------

def test_business_extractor_attributes_relative_urls_and_missing_fields():
    html = """<html><body>
      <div class="biz" data-tier="gold">
        <h2 class="title">Alpha Agency</h2>
        <a class="web" href="/sites/alpha">Website</a>
        <span class="cat">Marketing</span>
        <meta class="desc" content="B2B growth agency" />
      </div>
      <div class="biz">
        <h2 class="title">Beta Corp</h2>
        <span class="phone">+1-555-0100</span>
      </div>
    </body></html>"""
    srv, base_url = _start_server({"/dir": (200, "text/html", html)})
    engine = RequestsEngine(delay=0)
    try:
        extractor = BusinessExtractor(engine)
        records = extractor.extract(
            f"{base_url}/dir",
            {
                "business_container": ".biz",
                "fields": {
                    "name": {"selector": ".title"},
                    "website": {"selector": "a.web", "attribute": "href"},
                    "email": {"selector": ".email"},
                    "phone": {"selector": ".phone"},
                    "category": {"selector": ".cat"},
                    "description": {"selector": "meta.desc", "attribute": "content"},
                    "tier": {"selector": ":scope", "attribute": "data-tier"},
                },
            },
        )
        assert len(records) == 2
        assert records[0]["website"] == f"{base_url}/sites/alpha"
        assert records[0]["email"] is None  # Never invented
        assert records[0]["category"] == "Marketing"
        assert records[0]["description"] == "B2B growth agency"
        assert records[1]["phone"] == "+1-555-0100"
        assert records[1]["website"] is None
    finally:
        engine.close()
        srv.shutdown()
        srv.server_close()


# --------------------------------------------------
# F. PROGRESS MANAGER CORRUPTION & LIMIT RECOVERY
# --------------------------------------------------

def test_progress_manager_corrupt_recovery(tmp_path):
    pm = ProgressManager(progress_dir=tmp_path)
    bad_file = tmp_path / "broken_job.json"
    bad_file.write_text("{corrupt json", encoding="utf-8")

    state = pm.load_progress("broken_job")
    assert state["products"] == []
    assert (tmp_path / "broken_job.corrupt.json").exists()


# --------------------------------------------------
# G. EXPORTERS PARITY TESTS
# --------------------------------------------------

def test_csv_and_excel_exporter_parity_with_nested_variants(tmp_path):
    records = [
        {
            "product_id": "1",
            "product_name": "Café Espresso — Roast",
            "product_url": "https://example.com/p/1",
            "price": 18.5,
            "variants": [{"variant_id": "v1", "title": "250g", "price": 18.5}],
            "images": ["https://example.com/1.jpg", "https://example.com/2.jpg"],
            "tags": ["coffee", "roast"],
            "validation_status": "valid",
        }
    ]
    csv_path = CSVExporter(output_dir=tmp_path).export(records, "parity_test")
    xlsx_path = ExcelExporter(output_dir=tmp_path).export(records, "parity_test")

    df_csv = pd.read_csv(csv_path, dtype=str).fillna("")
    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb["Extracted Data"]
    headers = [cell.value for cell in ws[1]]
    row_vals = [
        "" if cell.value is None else str(cell.value) for cell in ws[2]
    ]

    assert list(df_csv.columns) == headers
    assert "variants" in headers
    assert "images" in headers
    assert df_csv.iloc[0]["product_name"] == "Café Espresso — Roast"
    assert row_vals[headers.index("product_name")] == "Café Espresso — Roast"
    assert " | " in row_vals[headers.index("images")]


# --------------------------------------------------
# H. INTEGRATION: AGENCYSCRAPER + STREAMLIT APPTEST
# --------------------------------------------------

def test_agency_scraper_integration_all_modes(tmp_path):
    routes = {
        "/": (200, "text/html", "<html><body>Shop</body></html>"),
        "/products.json?limit=5&page=1": (
            200,
            "application/json",
            json.dumps(
                {
                    "products": [
                        {
                            "id": 1,
                            "title": "Test Shirt",
                            "handle": "test-shirt",
                            "variants": [{"id": 10, "price": "25.00", "available": True}],
                        }
                    ]
                }
            ),
        ),
        "/biz": (
            200,
            "text/html",
            '<div class="b"><span class="n">Acme</span><a class="w" href="/home">Site</a></div>',
        ),
        "/ecom": (
            200,
            "text/html",
            '<div class="p"><span class="t">Chair</span><span class="pr">$99</span></div>',
        ),
    }
    srv, base_url = _start_server(routes)
    scraper = AgencyScraper()
    scraper.requests_engine.delay = 0
    scraper.csv_exporter.output_dir = tmp_path
    scraper.excel_exporter.output_dir = tmp_path

    try:
        s_res = scraper.scrape_shopify(base_url, max_products=5, resume=False)
        assert len(s_res) == 1
        assert Path(scraper.last_run_stats["exported_file"]).exists()

        e_res = scraper.scrape_ecommerce(
            f"{base_url}/ecom",
            selectors={"product_container": ".p", "product_name": ".t", "price": ".pr"},
            max_products=5,
            filename="ecom_test",
        )
        assert len(e_res) == 1
        assert e_res[0]["price"] == 99.0

        b_raw = scraper.scrape_businesses(
            f"{base_url}/biz",
            {
                "business_container": ".b",
                "fields": {
                    "name": {"selector": ".n"},
                    "website": {"selector": "a.w", "attribute": "href"},
                },
            },
        )
        b_res = scraper.process_data(b_raw)
        assert len(b_res) == 1
        assert b_res[0]["website"] == f"{base_url}/home"
    finally:
        scraper.close()
        srv.shutdown()
        srv.server_close()


def test_streamlit_app_all_three_modes():
    from streamlit.testing.v1 import AppTest

    app_path = str(config.BASE_DIR / "app.py")

    with patch("main.AgencyScraper.scrape_shopify") as mock_shopify:
        mock_shopify.return_value = [
            {
                "product_name": "Demo Tee",
                "product_url": "https://example.com/products/demo-tee",
                "price": 19.99,
                "variants": [{"variant_id": "1", "price": 19.99}],
                "images": ["https://example.com/1.jpg"],
                "validation_status": "valid",
            }
        ]
        at = AppTest.from_file(app_path, default_timeout=15)
        at.run()
        at.text_input[0].set_value("https://example.com").run()
        at.button[0].click().run()
        assert not at.exception
        assert len(at.dataframe) == 1

    with patch("main.AgencyScraper.scrape_ecommerce") as mock_ecom:
        mock_ecom.return_value = [
            {
                "product_name": "Demo Lamp",
                "product_url": "https://example.com/lamp",
                "price": 49.0,
                "validation_status": "valid",
            }
        ]
        at = AppTest.from_file(app_path, default_timeout=15)
        at.run()
        at.sidebar.selectbox[0].set_value("E-commerce Products").run()
        at.text_input[0].set_value("https://example.com").run()
        at.button[0].click().run()
        assert not at.exception
        assert len(at.dataframe) == 1

    with patch("main.AgencyScraper.scrape_businesses") as mock_biz:
        mock_biz.return_value = [
            {
                "name": "Demo Agency",
                "website": "https://demoagency.com",
                "email": "hi@demoagency.com",
            }
        ]
        at = AppTest.from_file(app_path, default_timeout=15)
        at.run()
        at.sidebar.selectbox[0].set_value("Business Listings").run()
        at.text_input[0].set_value("https://example.com/dir").run()
        # Business container selector is text_input[1] in Business Listings mode
        at.text_input[1].set_value(".business-card").run()
        at.button[0].click().run()
        assert not at.exception
        assert len(at.dataframe) == 1


# --------------------------------------------------
# I. ISOLATED SHOPIFY SOURCES & STORE-WIDE 429 POLICY
# --------------------------------------------------

def test_shopify_products_json_429_verifies_independent_public_sources(tmp_path):
    """
    When /products.json returns HTTP 429, ShopifyExtractor must:
    1) Record the endpoint 429 in source_diagnostics without hammering .json/.js endpoints.
    2) Verify independent public sources (sitemap, collection HTML, product HTML/embedded/JSON-LD/OG).
    3) Extract and export verified products via CSV & Excel.
    """
    embedded_product_html = """<html><head>
    <script type="application/json" id="ProductJson-1">
    {
      "id": 901,
      "title": "Alpine Fleece",
      "handle": "alpine-fleece",
      "vendor": "SummitWear",
      "type": "Outerwear",
      "description": "<p>Warm fleece jacket.</p>",
      "variants": [{"id": 9011, "title": "M", "sku": "AF-M", "price": 8500, "available": true}],
      "images": ["https://cdn.example/fleece.jpg"],
      "tags": ["winter", "fleece"]
    }
    </script></head><body><h1>Alpine Fleece</h1></body></html>"""

    og_product_html = """<html><head>
    <meta property="og:title" content="Trail Beanie" />
    <meta property="product:price:amount" content="24.00" />
    <meta property="product:price:currency" content="CAD" />
    <meta property="og:description" content="Knit trail beanie." />
    <meta property="og:image" content="https://cdn.example/beanie.jpg" />
    </head><body></body></html>"""

    collection_html = """<html><body>
      <a href="/products/trail-beanie">Trail Beanie</a>
    </body></html>"""

    routes = {}
    server, base_url = _start_server(routes)
    routes.update(
        {
            "/": (
                200,
                "text/html",
                '<html><body><a href="/collections/winter">Winter</a></body></html>',
            ),
            "/products.json?limit=5&page=1": (429, "application/json", '{"errors":"Too Many Requests"}'),
            "/sitemap.xml": (
                200,
                "application/xml",
                f"<urlset><url><loc>{base_url}/products/alpine-fleece</loc></url></urlset>",
            ),
            "/collections/winter": (200, "text/html", collection_html),
            "/products/alpine-fleece": (200, "text/html", embedded_product_html),
            "/products/trail-beanie": (200, "text/html", og_product_html),
        }
    )

    engine = RequestsEngine(delay=0, max_429_retries=0)
    pm = ProgressManager(progress_dir=tmp_path)
    requested_urls = []
    orig_get_json = engine.get_json

    def tracking_get_json(u, *a, **kw):
        requested_urls.append(u)
        return orig_get_json(u, *a, **kw)

    engine.get_json = tracking_get_json

    try:
        extractor = ShopifyExtractor(engine, progress_manager=pm)
        products = extractor.extract(
            base_url, max_products=5, job_name="isolated_429_test", resume=False
        )
        assert len(products) == 2

        fleece = next(p for p in products if p["handle"] == "alpine-fleece")
        beanie = next(p for p in products if p["handle"] == "trail-beanie")
        assert fleece["price"] == 85.0
        assert fleece["vendor"] == "SummitWear"
        assert fleece["source"] == "embedded_product_json"
        assert beanie["product_name"] == "Trail Beanie"
        assert beanie["price"] == 24.0
        assert beanie["currency"] == "CAD"
        assert beanie["source"] == "opengraph"

        # Verify no per-product .json or .js probes were hammered after /products.json hit 429
        assert not any(
            u.endswith(".json") and "/products/" in u for u in requested_urls
        )
        assert not any(u.endswith(".js") for u in requested_urls)

        diag = extractor.last_stats["source_diagnostics"]
        assert "rate_limited" in diag["public_product_json"]
        assert "accessible" in diag["public_sitemaps"]
        assert extractor.last_stats["rate_limited"] is False

        # Export CSV and Excel and verify identical underlying records
        csv_file = CSVExporter(output_dir=tmp_path).export(products, "isolated_out")
        xlsx_file = ExcelExporter(output_dir=tmp_path).export(products, "isolated_out")
        df_csv = pd.read_csv(csv_file)
        df_xlsx = pd.read_excel(xlsx_file)
        assert len(df_csv) == 2
        assert len(df_xlsx) == 2
        assert list(df_csv.columns) == list(df_xlsx.columns)
    finally:
        engine.close()
        server.shutdown()
        server.server_close()


def test_shopify_store_wide_429_stops_immediately_and_preserves_partial(tmp_path):
    """
    When /products.json returns 429 AND an independent source (sitemap/HTML) also returns 429,
    the store is enforcing a store-wide rate limit: stop immediately, respect Retry-After,
    do not evade, preserve partial records, and support resume.
    """
    engine = RequestsEngine(delay=0, max_429_retries=0)
    pm = ProgressManager(progress_dir=tmp_path)
    extractor = ShopifyExtractor(engine, progress_manager=pm)

    calls = []

    def fake_get_html(url):
        calls.append(url)
        if url.rstrip("/") == "https://ratelimited.shop":
            return "<html><body>Welcome</body></html>"
        if url.endswith("/sitemap.xml"):
            raise RateLimitError(
                "429 Store-Wide", url=url, status_code=429, retry_after=45
            )
        raise AssertionError(f"Should have stopped after store-wide 429, but called {url}")

    def fake_get_json(url):
        calls.append(url)
        raise RateLimitError(
            "429 JSON", url=url, status_code=429, retry_after=45
        )

    engine.get_html = fake_get_html
    engine.get_json = fake_get_json

    res = extractor.extract(
        "https://ratelimited.shop", max_products=5, job_name="store_429", resume=False
    )
    assert res == []
    assert extractor.last_stats["rate_limited"] is True
    assert extractor.last_stats["status"] == "rate_limited"
    assert extractor.last_stats["retry_after"] == 45
    assert "rate_limited" in extractor.last_stats["source_diagnostics"]["public_product_json"]
    assert "rate_limited" in extractor.last_stats["source_diagnostics"]["public_sitemaps"]
    # Stopped immediately after sitemap 429 without probing collections or product pages
    assert not any("/collections/" in c for c in calls)
    engine.close()


def test_shopify_playwright_fallback_for_js_rendered_page_only_when_no_429(tmp_path):
    """Playwright renders public JS-hydrated pages when static HTML returns 200 without product structure."""
    engine = RequestsEngine(delay=0)
    browser_engine = Mock()
    pm = ProgressManager(progress_dir=tmp_path)

    def fake_http_get_html(url):
        if url == "https://js-store.example":
            return "<html><body><div id='root'></div></body></html>"
        if url.endswith("/sitemap.xml"):
            return "<urlset><url><loc>https://js-store.example/products/js-watch</loc></url></urlset>"
        if url == "https://js-store.example/products/js-watch":
            # Static shell with no structured product info
            return "<html><body><div id='app'>Loading...</div></body></html>"
        raise NotFoundError("404", url=url, status_code=404)

    def fake_http_get_json(url):
        raise NotFoundError("404", url=url, status_code=404)

    def fake_browser_get_html(url):
        if url == "https://js-store.example/products/js-watch":
            return """<html><head>
            <script type="application/ld+json">
            {"@type":"Product","name":"JS Watch","sku":"JW-1","offers":{"@type":"Offer","price":"199.00","priceCurrency":"USD"}}
            </script></head><body><h1>JS Watch</h1></body></html>"""
        raise NotFoundError("404", url=url, status_code=404)

    engine.get_html = fake_http_get_html
    engine.get_json = fake_http_get_json
    browser_engine.get_html = Mock(side_effect=fake_browser_get_html)

    extractor = ShopifyExtractor(
        engine, progress_manager=pm, browser_engine=browser_engine
    )
    products = extractor.extract(
        "https://js-store.example", max_products=5, job_name="js_fallback", resume=False
    )
    assert len(products) == 1
    assert products[0]["product_name"] == "JS Watch"
    assert products[0]["price"] == 199.0
    assert products[0]["currency"] == "USD"
    assert products[0]["source"] == "playwright_rendered"
    assert extractor.last_stats["source_diagnostics"]["playwright_rendered"] == "accessible"
    engine.close()

