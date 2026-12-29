import json
import logging
import re
from urllib.parse import urlparse

from engines.exceptions import (
    AccessRestrictedError,
    RateLimitError,
    ScraperRequestError,
)
from extractors.base_extractor import BaseExtractor
from extractors.ecommerce_discovery import EcommerceDiscovery
from extractors.ecommerce_normalizer import EcommerceNormalizer
from extractors.ecommerce_parser import EcommerceParser

logger = logging.getLogger(__name__)


class BigCommercePlatform(BaseExtractor):
    """BigCommerce extractor using sitemaps, BCData embedded JSON, JSON-LD, and DOM fallback."""

    def __init__(self, engine):
        super().__init__(engine)
        self.discovery = EcommerceDiscovery(engine)

    @staticmethod
    def _extract_bcdata(html):
        if not html:
            return None
        match = re.search(
            r"(?:var\s+)?BCData\s*=\s*(\{.*?\});", html, re.DOTALL
        )
        if not match:
            return None
        try:
            data = json.loads(match.group(1))
            return data if isinstance(data, dict) else None
        except ValueError:
            return None

    def _parse_bc_page(self, html, page_url):
        parsed = EcommerceParser.parse_product_page(
            html, page_url, platform="bigcommerce"
        )
        bc_data = self._extract_bcdata(html)
        if bc_data and isinstance(bc_data.get("product_attributes"), dict):
            attrs = bc_data["product_attributes"]
            price_info = (attrs.get("price") or {}).get("without_tax") or {}
            if parsed is None:
                parsed = EcommerceNormalizer.normalize_product(
                    {
                        "product_name": attrs.get("sku") or "BigCommerce Product",
                        "product_url": page_url,
                        "sku": attrs.get("sku"),
                        "price": price_info.get("value"),
                        "currency": price_info.get("currency"),
                        "availability": attrs.get("instock"),
                    },
                    platform="bigcommerce",
                    source="bc_data",
                    source_url=page_url,
                    base_url=self.get_base_origin(page_url),
                )
            else:
                if not parsed.get("sku") and attrs.get("sku"):
                    parsed["sku"] = attrs.get("sku")
                if parsed.get("price") is None and price_info.get("value") is not None:
                    parsed["price"] = EcommerceNormalizer.parse_price(
                        price_info.get("value")
                    )
                if not parsed.get("currency") and price_info.get("currency"):
                    parsed["currency"] = price_info.get("currency")
                if not parsed.get("availability") and attrs.get("instock") is not None:
                    parsed["availability"] = EcommerceNormalizer.normalize_availability(
                        attrs.get("instock")
                    )
        return parsed

    def extract(self, url, max_products=250, progress_callback=None):
        self.reset_stats()
        self.last_stats["platform"] = "bigcommerce"
        base_origin = self.get_base_origin(url)
        products = []
        discovered_urls = []

        landing_html = None
        try:
            landing_html = self.fetch_html(url)
        except RateLimitError as exc:
            self.last_stats["rate_limited"] = True
            self.last_stats["retry_after"] = exc.retry_after
            self.last_stats["status"] = "rate_limited"
            self.last_stats["message"] = str(exc)
            return products
        except AccessRestrictedError as exc:
            self.last_stats["access_restricted"] = True
            self.last_stats["status"] = "restricted"
            self.last_stats["message"] = str(exc)
            return products
        except ScraperRequestError as exc:
            self.last_stats["failed"] += 1
            self.last_stats["failed_urls"][url] = str(exc)

        if landing_html:
            soup = self.make_soup(landing_html)
            json_ld = EcommerceParser.extract_json_ld_products(soup, page_url=url)
            if json_ld or self._extract_bcdata(landing_html):
                parsed = self._parse_bc_page(landing_html, url)
                if parsed:
                    self.last_stats["discovered"] = 1
                    self.last_stats["extracted"] = 1
                    self.last_stats["status"] = "completed"
                    return [parsed]

            for a in soup.select(".card-title a[href], .productGrid .card a[href]"):
                norm = self.normalize_url(a.get("href"), base_url=url)
                if norm and norm not in discovered_urls:
                    discovered_urls.append(norm)

        if len(discovered_urls) < max_products:
            try:
                sm_urls = self.discovery.discover_from_sitemap(
                    [f"{base_origin}/xmlsitemap.php", f"{base_origin}/sitemap.xml"],
                    url_filter=lambda u: urlparse(u).path not in ("", "/"),
                    max_urls=max_products,
                    child_sitemap_filter=lambda u: "product" in u.lower()
                    or "xmlsitemap" in u.lower(),
                )
                for u in sm_urls:
                    if u not in discovered_urls:
                        discovered_urls.append(u)
            except RateLimitError as exc:
                self.last_stats["rate_limited"] = True
                self.last_stats["status"] = "rate_limited"
                self.last_stats["message"] = str(exc)
                return products
            except AccessRestrictedError as exc:
                self.last_stats["access_restricted"] = True
                self.last_stats["failed_urls"][f"{base_origin}/xmlsitemap.php"] = str(exc)

        self.last_stats["discovered"] = len(discovered_urls)
        for prod_url in discovered_urls[:max_products]:
            try:
                html = self.fetch_html(prod_url)
                parsed = self._parse_bc_page(html, prod_url)
                if parsed:
                    products.append(parsed)
                    self.last_stats["extracted"] = len(products)
                    if progress_callback:
                        progress_callback(
                            len(products),
                            max_products,
                            f"BigCommerce page: {parsed.get('product_name')}",
                        )
                else:
                    self.last_stats["skipped"] += 1
            except RateLimitError as exc:
                self.last_stats["rate_limited"] = True
                self.last_stats["retry_after"] = exc.retry_after
                self.last_stats["failed"] += 1
                self.last_stats["failed_urls"][prod_url] = str(exc)
                self.last_stats["status"] = "rate_limited"
                self.last_stats["message"] = str(exc)
                return products
            except ScraperRequestError as exc:
                self.last_stats["failed"] += 1
                self.last_stats["failed_urls"][prod_url] = str(exc)

        self.last_stats["status"] = "completed"
        return products[:max_products]
