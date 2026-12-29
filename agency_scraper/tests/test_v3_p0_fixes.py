"""P0 fixes from the v1/v2 audits (v3).

Covers:
1. Currency pinning (?currency=USD on Shopify JSON requests + mismatch warning).
2. Cap warning when extracted == requested limit.
3. robots.txt fetch / honour / crawl-delay.
4. Cover sheet on every workbook + no internal path leak in metadata.
5. Canonical category normalisation in gap reporting.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Thread

import openpyxl
import pytest

import config
from exporters.intelligence_excel_exporter import IntelligenceExcelExporter
from extractors.robots import RobotsPolicy
from intelligence.catalog_gap import CatalogGapAnalyzer
from intelligence.intelligence_engine import IntelligenceEngine
from intelligence.models import StoreJobResult
from intelligence.multi_store_manager import MultiStoreJobManager


def _start_server(routes):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            item = routes.get(self.path) or routes.get(self.path.split("?")[0])
            if item is None:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Not found")
                return
            status, ctype, body = item
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else str(body).encode())

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def _prod(pid, title, vendor="Nike", category="Footwear", price="100.00", currency="USD"):
    return {
        "product_id": str(pid), "title": title, "vendor": vendor,
        "product_type": category, "product_url": f"https://x.example/products/{pid}",
        "price": float(price), "price_min": float(price), "price_max": float(price),
        "currency": currency, "sku": f"SKU-{pid}", "gtin": None,
        "compare_at_price": None, "store_domain": "x.example", "store_id": "s",
        "variants": [], "validation_status": "Validated",
    }


def _job(store_id, domain, role, products, limit=250):
    return StoreJobResult(
        store_id=store_id, store_url=f"https://{domain}", store_domain=domain,
        store_name=domain.split(".")[0].title(), store_role=role,
        requested_limit=limit, extracted_count=len(products), status="completed",
        platform_detected="shopify", records=products,
    )


# --- 1. Currency pinning -------------------------------------------------

def test_shopify_json_requests_pin_currency(tmp_path, monkeypatch):
    """products.json requests must carry ?currency=USD."""
    monkeypatch.setattr(config, "PROGRESS_DIR", tmp_path)
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    seen_urls = []

    def products_json():
        return json.dumps({"products": [{
            "id": 1, "title": "Air Force 1", "handle": "af1", "vendor": "Nike",
            "product_type": "Footwear", "body_html": "", "tags": [],
            "options": [], "images": [],
            "variants": [{"id": 11, "title": "Default", "sku": "AF1", "price": "130.00", "available": True}],
        }]})

    server, base = _start_server({
        "/robots.txt": (200, "text/plain", "User-agent: *\nDisallow:\n"),
        "/": (200, "text/html", '<html><head><meta property="og:price:currency" content="JPY" /></head><body></body></html>'),
        "/products.json": (200, "application/json", products_json()),
    })
    try:
        from main import AgencyScraper
        scraper = AgencyScraper()
        try:
            # wrap the engine to record URLs
            orig_fetch = scraper.requests_engine.fetch
            def spy(url, *a, **kw):
                seen_urls.append(url)
                return orig_fetch(url, *a, **kw)
            scraper.requests_engine.fetch = spy
            recs = scraper.scrape_shopify(base, output_format="csv", max_products=10, job_name="v3curr", resume=False)
            assert recs, "expected at least one product"
            json_urls = [u for u in seen_urls if "products.json" in u]
            assert json_urls, f"no products.json request seen: {seen_urls}"
            assert all("currency=USD" in u for u in json_urls), f"currency not pinned: {json_urls}"
            assert all(r.get("currency") == "USD" for r in recs), f"records not USD: {recs}"
        finally:
            scraper.close()
    finally:
        server.shutdown()


def test_currency_mismatch_warning_in_analysis():
    client = _job("c", "client.example", "client", [_prod(1, "Air Force 1")])
    comp = _job("m", "comp.example", "competitor", [_prod(2, "Air Force 1", currency="JPY")])
    result = IntelligenceEngine().analyze([client, comp])
    assert result.catalog_summary["currency_mismatch"] is True
    assert any("CURRENCY MISMATCH" in f for f in result.executive_findings)
    assert any("CURRENCY MISMATCH" in w for w in result.review_warnings)


# --- 2. Cap warning ------------------------------------------------------

def test_cap_truncation_warning_when_limit_hit():
    prods = [_prod(i, f"Shoe {i}") for i in range(1, 251)]
    client = _job("c", "client.example", "client", prods, limit=250)
    comp = _job("m", "comp.example", "competitor", [_prod(999, "Other Shoe", vendor="Adidas")], limit=250)
    result = IntelligenceEngine().analyze([client, comp])
    assert any("truncated" in w.lower() for w in result.review_warnings), result.review_warnings
    assert any("truncated" in f.lower() for f in result.executive_findings)
    assert any("truncated" in row["data_quality_warnings"].lower() for row in result.store_comparisons)


# --- 3. robots.txt -------------------------------------------------------

def test_robots_policy_parsing():
    text = "User-agent: *\nDisallow: /admin/\nDisallow: /products.json\nCrawl-delay: 5\n"
    policy = RobotsPolicy("https://example.com", "TestBot")
    policy._parser.parse(text.splitlines())
    policy.fetched = True
    policy.crawl_delay = 5.0
    assert policy.allows("/sitemap.xml") is True
    assert policy.allows("/products.json") is False
    assert policy.crawl_delay == 5.0
    assert "disallows" in policy.summary()


def test_robots_policy_missing_file_is_not_a_block():
    policy = RobotsPolicy.fetch(
        "https://example.com",
        lambda url: (_ for _ in ()).throw(Exception("404")),
        "TestBot",
    )
    assert policy.fetched is False
    assert policy.allows("/products.json") is True


# --- 4. Cover sheet + no path leak --------------------------------------

def test_cover_sheet_and_no_internal_path(tmp_path):
    client = _job("c", "client.example", "client", [_prod(1, "Air Force 1")])
    comp = _job("m", "comp.example", "competitor", [_prod(2, "Air Force 1")])
    result = IntelligenceEngine().analyze([client, comp])
    exporter = IntelligenceExcelExporter(output_dir=tmp_path)
    paths = exporter.export_all(result)
    # Only the workbooks are xlsx; the Products To Add CSV is checked separately.
    for path in paths.values():
        if not str(path).endswith(".xlsx"):
            continue
        wb = openpyxl.load_workbook(path)
        assert "Cover" in wb.sheetnames, f"no Cover sheet in {path}"
        cover = wb["Cover"]
        text = " ".join(str(c.value) for row in cover.iter_rows() for c in row if c.value)
        assert "PriceEye" in text
        assert "client.example" in text
        assert "/app/" not in text
        # no internal path anywhere in the workbook
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    assert not (isinstance(cell.value, str) and cell.value.startswith("/app/")), cell.value


# --- 5. Canonical categories --------------------------------------------

def test_category_normalisation_groups_raw_labels():
    client = [_prod(1, "Air Force 1", category="Low Top Sneakers")]
    comp = [_prod(2, "Air Jordan 1", category="FOOTWEAR", vendor="Jordan")]
    rows, summary = CatalogGapAnalyzer.summarize_categories(client, comp)
    assert summary["total_named_categories"] == 1, summary
    assert summary["competitor_only_categories"] == [], summary
    row = rows[0]
    assert row["category"] == "Footwear"
    assert "Low Top Sneakers" in row["raw_category_labels"]
    assert "FOOTWEAR" in row["raw_category_labels"]


def test_default_multi_store_limit_is_500():
    from intelligence.models import StoreConfig
    from intelligence.store_manager import StoreManager
    assert StoreConfig(store_id="x", store_url="https://a.example", store_domain="a.example", store_name="A", store_role="client").product_limit == 500
    configs, _ = StoreManager.build_store_configs(
        client_url="https://a.example", competitors=["https://b.example"]
    )
    assert configs[0].product_limit == 500
    assert configs[1].product_limit == 500
