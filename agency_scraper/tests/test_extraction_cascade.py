"""Extraction cascade tests (2026-12-10): legitimate public-endpoint
fallback for Cloudflare-protected stores. Detect/back-off/switch — never
evade. All offline with a stub engine."""

import json
import time
from unittest.mock import Mock

import pytest

import config
import engines.requests_engine as request_module
from engines.challenge import detect_challenge
from engines.exceptions import AccessRestrictedError, NotFoundError
from engines.http_cache import DiskCache
from engines.requests_engine import RequestsEngine
from extractors.ecommerce_normalizer import EcommerceNormalizer
from extractors.shopify import ShopifyExtractor
from processors.progress_manager import ProgressManager

BASE = "https://shop.example"


def _product(handle="serum", price="24.00"):
    return {
        "id": 111,
        "title": "Vitamin C Serum",
        "handle": handle,
        "vendor": "GlowCo",
        "product_type": "Skincare",
        "body_html": "<p>Brightening serum.</p>",
        "tags": ["serum", "vitamin-c"],
        "options": [{"name": "Size", "values": ["30ml"]}],
        "images": [{"src": "https://cdn.example/serum.jpg"}],
        "variants": [
            {
                "id": 1001,
                "title": "30ml",
                "sku": "VC-30",
                "price": price,
                "compare_at_price": "32.00",
                "available": True,
                "option1": "30ml",
            }
        ],
    }


class StubEngine:
    """Routes exact URLs (or path prefixes) to payloads / exceptions."""

    delay = 0

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def _route(self, url):
        self.calls.append(url)
        if url in self.routes:
            value = self.routes[url]
        else:
            value = None
            for prefix, candidate in self.routes.items():
                if prefix.endswith("*") and url.startswith(prefix[:-1]):
                    value = candidate
                    break
            if value is None:
                raise NotFoundError(f"404 {url}", url=url, status_code=404)
        if isinstance(value, Exception):
            raise value
        return value

    def get_html(self, url):
        value = self._route(url)
        return value if isinstance(value, str) else json.dumps(value)

    def get_json(self, url):
        value = self._route(url)
        return json.loads(value) if isinstance(value, str) else value


def _extractor(tmp_path, routes):
    engine = StubEngine(routes)
    return ShopifyExtractor(engine, progress_manager=ProgressManager(progress_dir=tmp_path)), engine


# --- challenge detection -------------------------------------------------

def test_challenge_detection_cloudflare():
    assert detect_challenge(403, {"cf-mitigated": "challenge"}, "")
    assert detect_challenge(503, {"server": "cloudflare"},
                             "<title>Just a moment...</title> challenge-platform")
    assert detect_challenge(200, {}, "<html>cdn-cgi/challenge-platform</html>")
    # Normal product page embedding Turnstile is NOT a challenge.
    assert detect_challenge(200, {}, "<html>Serum $24 turnstile widget</html>") is None
    assert detect_challenge(403, {}, "Forbidden") is None
    assert detect_challenge(200, None, None) is None


def test_identifying_user_agent():
    assert config.USER_AGENT.startswith("PriceEyeBot/")
    assert "contact:" in config.USER_AGENT
    assert "Mozilla" not in config.USER_AGENT


# --- cascade fallback ----------------------------------------------------

def test_landing_challenge_falls_through_to_products_json(tmp_path):
    challenge = AccessRestrictedError(
        "challenge", url=BASE, status_code=403, reason="cloudflare_challenge"
    )
    routes = {
        f"{BASE}/robots.txt": "User-agent: *\nAllow: /\n",
        f"{BASE}/": challenge,
        f"{BASE}/products.json?limit=10&page=1": {"products": [_product()]},
    }
    extractor, _ = _extractor(tmp_path, routes)
    products = extractor.extract(BASE, max_products=10, job_name="cf1", resume=False)
    assert len(products) == 1
    assert products[0]["handle"] == "serum"
    assert extractor.last_stats["method_counts"] == {"shopify_products_json": 1}
    assert "continuing cascade" in extractor.last_stats["source_diagnostics"]["storefront_landing"]


def test_products_json_blocked_falls_through_to_collections_json(tmp_path):
    blocked = AccessRestrictedError("403", status_code=403, reason="cloudflare_challenge")
    routes = {
        f"{BASE}/robots.txt": "User-agent: *\nAllow: /\n",
        f"{BASE}/": "<html><body>Store</body></html>",
        f"{BASE}/products.json*": blocked,
        f"{BASE}/collections.json?limit=250": {
            "collections": [{"handle": "skincare", "products_count": 40}]
        },
        f"{BASE}/collections/skincare/products.json*": {"products": [_product()]},
    }
    extractor, _ = _extractor(tmp_path, routes)
    products = extractor.extract(BASE, max_products=10, job_name="cf2", resume=False)
    assert len(products) == 1
    assert extractor.last_stats["method_counts"] == {"shopify_collection_json": 1}


def test_all_legs_blocked_marks_store_restricted(tmp_path):
    blocked = AccessRestrictedError("403", status_code=403, reason="cloudflare_challenge")
    routes = {
        f"{BASE}/robots.txt": blocked,
        f"{BASE}/": blocked,
        f"{BASE}/products.json*": blocked,
        f"{BASE}/collections.json*": blocked,
        f"{BASE}/sitemap.xml": blocked,
        f"{BASE}/sitemap_products_1.xml": blocked,
        f"{BASE}/collections/all.atom": blocked,
        f"{BASE}/collections/all": blocked,
    }
    extractor, _ = _extractor(tmp_path, routes)
    products = extractor.extract(BASE, max_products=10, job_name="cf3", resume=False)
    assert products == []
    assert extractor.last_stats["status"] == "restricted"
    assert extractor.last_stats["access_restricted"] is True


def test_atom_feed_discovery(tmp_path):
    feed = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
    <entry><link href="https://shop.example/products/serum"/></entry>
    <entry><link href="https://shop.example/products/cream"/></entry></feed>"""
    routes = {f"{BASE}/collections/all.atom": feed}
    extractor, _ = _extractor(tmp_path, routes)
    discovered, queue = set(), []
    added = extractor._discover_from_atom_feed(BASE, 10, discovered, queue)
    assert added == 2
    assert queue[0].endswith("/products/serum")


def test_pagination_and_handle_dedupe(tmp_path):
    # limit=250 page size: page 2 is fetched only when page 1 is full.
    page1 = {"products": [_product(f"h{i}") for i in range(250)]}
    page2 = {"products": [_product("h249"), _product("new")]}  # h249 repeats
    routes = {
        f"{BASE}/robots.txt": "User-agent: *\nAllow: /\n",
        f"{BASE}/": "<html><body>Store</body></html>",
        f"{BASE}/products.json?limit=250&page=1": page1,
        f"{BASE}/products.json?limit=2&page=2": page2,
    }
    extractor, _ = _extractor(tmp_path, routes)
    products = extractor.extract(BASE, max_products=252, job_name="cf4", resume=False)
    handles = [p["handle"] for p in products]
    assert len(handles) == 251  # duplicate handle dropped
    assert len(set(handles)) == 251
    assert handles[-1] == "new"


# --- polite client -------------------------------------------------------

def test_backoff_jitter_bounds():
    engine = RequestsEngine(delay=0, backoff_factor=2.0, jitter_seconds=0.5)
    try:
        for attempt in range(4):
            waits = [engine._backoff_wait(attempt) for _ in range(50)]
            assert min(waits) >= 2.0 ** attempt
            assert max(waits) <= 2.0 ** attempt + 0.5
    finally:
        engine.close()


def test_per_domain_delay_applies_per_host(monkeypatch):
    engine = RequestsEngine(delay=0, per_domain_delay=5.0)
    sleeps = []
    monkeypatch.setattr(request_module.time, "sleep", sleeps.append)
    try:
        engine._domain_last_ts["a.example"] = time.monotonic()
        engine._apply_polite_delay("https://b.example/products.json")
        assert sleeps == []  # different domain: no wait
        engine._apply_polite_delay("https://a.example/products.json")
        assert sleeps and 4.0 < sleeps[0] <= 5.0
    finally:
        engine.close()


def test_disk_cache_hit_and_ttl(tmp_path):
    cache = DiskCache(tmp_path / "cache", ttl_seconds=60)
    assert cache.get("https://x.example/products.json") is None
    cache.put("https://x.example/products.json", 200, '{"products": []}',
              {"Content-Type": "application/json", "Set-Cookie": "secret"})
    hit = cache.get("https://x.example/products.json")
    assert hit is not None and hit.json() == {"products": []}
    assert "Set-Cookie" not in hit.headers  # never store cookies
    expired = DiskCache(tmp_path / "cache", ttl_seconds=-1)
    assert expired.get("https://x.example/products.json") is None


def test_engine_serves_from_cache_without_request(tmp_path):
    engine = RequestsEngine(delay=0, cache_enabled=True, cache_dir=tmp_path / "c")
    try:
        response = Mock(status_code=200, text="<html>ok</html>", headers={})
        response.raise_for_status.return_value = None
        engine.session.get = Mock(return_value=response)
        assert engine.get_html("https://x.example/") == "<html>ok</html>"
        assert engine.get_html("https://x.example/") == "<html>ok</html>"
        assert engine.session.get.call_count == 1
        assert engine.cache_hits == 1
    finally:
        engine.close()


def test_engine_challenge_503_not_retried():
    engine = RequestsEngine(delay=0, max_retries=3)
    try:
        challenge = Mock(
            status_code=503,
            text="<title>Just a moment...</title> challenge-platform",
            headers={"server": "cloudflare"},
        )
        engine.session.get = Mock(return_value=challenge)
        with pytest.raises(AccessRestrictedError) as excinfo:
            engine.get_html("https://x.example/")
        assert "cloudflare_challenge" in (excinfo.value.reason or "")
        assert engine.session.get.call_count == 1  # no retry into a challenge
    finally:
        engine.close()


# --- normalization consistency -------------------------------------------

def test_normalization_schema_consistent_across_methods(tmp_path):
    routes = {
        f"{BASE}/robots.txt": "User-agent: *\nAllow: /\n",
        f"{BASE}/": "<html><body>Store</body></html>",
        f"{BASE}/products.json?limit=10&page=1": {"products": [_product()]},
    }
    extractor, _ = _extractor(tmp_path, routes)
    via_json = extractor.extract(BASE, max_products=10, job_name="cf5", resume=False)[0]

    ld_html = """<html><head><script type="application/ld+json">
    {"@context":"https://schema.org","@type":"Product","name":"Vitamin C Serum",
     "sku":"VC-30","brand":{"@type":"Brand","name":"GlowCo"},
     "image":"https://cdn.example/serum.jpg",
     "offers":{"@type":"Offer","price":"24.00","priceCurrency":"USD",
               "availability":"https://schema.org/InStock"}}
    </script></head><body></body></html>"""
    extractor2, _ = _extractor(tmp_path, {f"{BASE}/products/serum": ld_html})
    via_ld, _ = extractor2._extract_single_product_url(
        f"{BASE}/products/serum", BASE, skip_json_endpoints=True
    )

    for product in (via_json, via_ld):
        for field in EcommerceNormalizer.SCHEMA_FIELDS:
            assert field in product
    assert via_json["price"] == via_ld["price"] == 24.0
    assert via_json["availability"] == via_ld["availability"] == "in_stock"
    assert via_json["handle"] == via_ld["handle"] == "serum"


def test_headless_storefront_skips_json_probes_uses_json_ld(tmp_path):
    """Topicals pattern: JSON endpoints 404, product HTML has JSON-LD.
    Per-product .json/.js probes must be skipped (polite + fast)."""
    ld = """<html><head><script type="application/ld+json">
    {"@context":"https://schema.org","@type":"Product","name":"Faded Serum",
     "offers":{"@type":"Offer","price":"38.00","priceCurrency":"USD",
               "availability":"https://schema.org/InStock"}}
    </script></head><body><a href="/products/faded-serum">x</a></body></html>"""
    ld2 = ld.replace("faded-serum", "faded-cream")
    routes = {
        f"{BASE}/robots.txt": "User-agent: *\nAllow: /\n",
        f"{BASE}/": ld + ld2,
        f"{BASE}/products/faded-serum": ld,
        f"{BASE}/products/faded-cream": ld2,
        f"{BASE}/collections/all": ld + ld2,
    }
    extractor, engine = _extractor(tmp_path, routes)
    products = extractor.extract(BASE, max_products=10, job_name="cf6", resume=False)
    assert len(products) == 2
    assert all(p["source"] == "json_ld" for p in products)
    # First product probed (.json+.js 404), second product NOT probed.
    probes = [c for c in engine.calls if "/products/faded" in c and (".json" in c or ".js" in c)]
    assert len(probes) == 2
    assert "json_endpoints" in extractor.last_stats["source_diagnostics"]
