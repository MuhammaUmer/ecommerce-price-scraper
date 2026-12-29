"""URL-only Cloudflare legs (2026-12-11): myshopify discovery/fallback,
Storefront API public token, rendered landing on 403. Offline stubs.
Rule: only the URL is given, nothing asked from the store, competitor
never switched, no captcha/fingerprint/proxy evasion."""

import json

from engines.exceptions import AccessRestrictedError, NotFoundError
from extractors.shopify import ShopifyExtractor
from processors.progress_manager import ProgressManager

BASE = "https://shop.example"
BLOCKED = AccessRestrictedError("403", status_code=403,
                                reason="cloudflare_challenge")


def _product(handle="serum"):
    return {"id": 111, "title": "Vitamin C Serum", "handle": handle,
            "vendor": "GlowCo", "product_type": "Skincare",
            "body_html": "<p>x</p>", "tags": [],
            "images": [{"src": "https://cdn.example/s.jpg"}],
            "variants": [{"id": 1, "title": "30ml", "sku": "VC-30",
                          "price": "24.00", "compare_at_price": "32.00",
                          "available": True, "option1": "30ml"}]}


class StubEngine:
    delay = 0

    def __init__(self, routes, post_routes=None):
        self.routes, self.post_routes, self.calls = routes, post_routes or {}, []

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
        v = self._route(url)
        return v if isinstance(v, str) else json.dumps(v)

    def get_json(self, url):
        v = self._route(url)
        return json.loads(v) if isinstance(v, str) else v

    def post_json(self, url, payload=None, headers=None):
        self.calls.append(url)
        self.last_headers = headers
        value = self.post_routes.get(url)
        if value is None:
            raise NotFoundError(f"404 {url}", url=url, status_code=404)
        if isinstance(value, Exception):
            raise value
        return value


def _extractor(tmp_path, routes, post_routes=None, browser=None):
    engine = StubEngine(routes, post_routes)
    return (ShopifyExtractor(engine, progress_manager=ProgressManager(
        progress_dir=tmp_path), browser_engine=browser), engine)


def test_myshopify_discovery_from_html_and_meta():
    html = '<script>Shopify.shop = "glow-co.myshopify.com";</script>'
    assert ShopifyExtractor.discover_myshopify_from_html(html) == \
        "glow-co.myshopify.com"
    assert ShopifyExtractor.discover_myshopify_from_html(
        '<img src="https://cdn.myshopify.com/x.png">') is None
    assert ShopifyExtractor.discover_storefront_token(
        'storefrontAccessToken: "abc123abc123abc123"') == "abc123abc123abc123"
    assert ShopifyExtractor.discover_storefront_token("<html></html>") is None


def test_custom_domain_blocked_myshopify_fallback(tmp_path):
    routes = {
        f"{BASE}/robots.txt": "User-agent: *\nAllow: /\n",
        f"{BASE}/": ('<script>Shopify.shop = "glow-co.myshopify.com";'
                     '</script>'),
        f"{BASE}/products.json*": BLOCKED,
        f"{BASE}/collections.json*": BLOCKED,
        "https://glow-co.myshopify.com/products.json*":
            {"products": [_product()]},
    }
    extractor, _ = _extractor(tmp_path, routes)
    products = extractor.extract(BASE, max_products=10, job_name="u1",
                                 resume=False)
    assert len(products) == 1
    assert extractor.last_stats["method_counts"] == {
        "shopify_myshopify_products_json": 1}
    # Product URL stays on the given custom domain, not myshopify.
    assert products[0]["product_url"].startswith(BASE)


def test_meta_json_discovery_verified_and_wrong_store_rejected(tmp_path):
    routes = {
        f"{BASE}/robots.txt": BLOCKED,
        f"{BASE}/": BLOCKED,
        f"{BASE}/products.json*": BLOCKED,
        f"{BASE}/collections.json*": BLOCKED,
        f"{BASE}/meta.json": {"myshopify_domain": "glow-co.myshopify.com",
                              "domain": "www.shop.example",
                              "url": "https://www.shop.example"},
        "https://glow-co.myshopify.com/products.json*":
            {"products": [_product()]},
        f"{BASE}/sitemap.xml": BLOCKED,
        f"{BASE}/sitemap_products_1.xml": BLOCKED,
        f"{BASE}/collections/all.atom": BLOCKED,
        f"{BASE}/collections/all": BLOCKED,
    }
    extractor, _ = _extractor(tmp_path, routes)
    products = extractor.extract(BASE, max_products=10, job_name="u2",
                                 resume=False)
    assert len(products) == 1
    assert "verified" in extractor.last_stats["source_diagnostics"][
        "myshopify_discovery"]

    routes[f"{BASE}/meta.json"] = {
        "myshopify_domain": "other-store.myshopify.com",
        "domain": "other.example", "url": "https://other.example"}
    extractor2, engine2 = _extractor(tmp_path, routes)
    assert extractor2._discover_myshopify_domain(BASE, None) is None
    assert "rejected" in extractor2.last_stats["source_diagnostics"][
        "myshopify_discovery"]


def test_storefront_api_public_token_leg(tmp_path):
    html = ('<script>Shopify.shop="glow-co.myshopify.com";'
            'storefrontAccessToken:"tok123tok123tok123"</script>')
    routes = {
        f"{BASE}/robots.txt": "User-agent: *\nAllow: /\n",
        f"{BASE}/": html,
        f"{BASE}/products.json*": BLOCKED,
        f"{BASE}/collections.json*": BLOCKED,
        "https://glow-co.myshopify.com/products.json*": BLOCKED,
        f"{BASE}/sitemap.xml": BLOCKED,
        f"{BASE}/sitemap_products_1.xml": BLOCKED,
        f"{BASE}/collections/all.atom": BLOCKED,
        f"{BASE}/collections/all": BLOCKED,
    }
    gql = {"data": {"products": {
        "pageInfo": {"hasNextPage": False, "endCursor": None},
        "edges": [{"node": {
            "id": "gid://shopify/Product/111", "title": "Vitamin C Serum",
            "handle": "serum", "vendor": "GlowCo",
            "productType": "Skincare", "descriptionHtml": "<p>x</p>",
            "tags": [], "availableForSale": True,
            "featuredImage": {"url": "https://cdn.example/s.jpg"},
            "images": {"edges": [{"node": {"url": "https://cdn.example/s.jpg"}}]},
            "variants": {"edges": [{"node": {
                "id": "gid://shopify/ProductVariant/1", "title": "30ml",
                "sku": "VC-30", "availableForSale": True,
                "price": {"amount": "24.00", "currencyCode": "USD"},
                "compareAtPrice": {"amount": "32.00"},
                "selectedOptions": [{"name": "Size", "value": "30ml"}]}}]},
        }}]}}}
    post = {"https://glow-co.myshopify.com/api/2024-10/graphql.json": gql}
    extractor, engine = _extractor(tmp_path, routes, post_routes=post)
    products = extractor.extract(BASE, max_products=10, job_name="u3",
                                 resume=False)
    assert len(products) == 1
    assert extractor.last_stats["method_counts"] == {
        "shopify_storefront_api": 1}
    assert engine.last_headers["X-Shopify-Storefront-Access-Token"] == \
        "tok123tok123tok123"


class StubBrowser:
    def __init__(self, html=None, exc=None):
        self.html, self.exc = html, exc

    def get_html(self, url):
        if self.exc:
            raise self.exc
        return self.html


def test_rendered_landing_on_403_discovers_myshopify(tmp_path):
    routes = {
        f"{BASE}/robots.txt": BLOCKED,
        f"{BASE}/": BLOCKED,
        f"{BASE}/products.json*": BLOCKED,
        f"{BASE}/collections.json*": BLOCKED,
        f"{BASE}/meta.json": BLOCKED,
        "https://glow-co.myshopify.com/products.json*":
            {"products": [_product()]},
    }
    browser = StubBrowser(
        html='<script>Shopify.shop="glow-co.myshopify.com"</script>')
    extractor, _ = _extractor(tmp_path, routes, browser=browser)
    products = extractor.extract(BASE, max_products=10, job_name="u4",
                                 resume=False)
    assert len(products) == 1
    assert "accessible" in extractor.last_stats["source_diagnostics"][
        "playwright_rendered"]


def test_rendered_challenge_not_evaded(tmp_path):
    routes = {f"{BASE}/robots.txt": BLOCKED, f"{BASE}/": BLOCKED,
              f"{BASE}/products.json*": BLOCKED,
              f"{BASE}/collections.json*": BLOCKED,
              f"{BASE}/meta.json": BLOCKED,
              f"{BASE}/sitemap.xml": BLOCKED,
              f"{BASE}/sitemap_products_1.xml": BLOCKED,
              f"{BASE}/collections/all.atom": BLOCKED,
              f"{BASE}/collections/all": BLOCKED}
    extractor, _ = _extractor(tmp_path, routes,
                              browser=StubBrowser(exc=BLOCKED))
    products = extractor.extract(BASE, max_products=10, job_name="u5",
                                 resume=False)
    assert products == []
    assert extractor.last_stats["status"] == "restricted"
    assert "not evaded" in extractor.last_stats["source_diagnostics"][
        "playwright_rendered"]
