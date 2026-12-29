import logging
from urllib.parse import urlparse

from engines.exceptions import (
    AccessRestrictedError,
    NotFoundError,
    RateLimitError,
    ScraperRequestError,
)
from extractors.base_extractor import BaseExtractor
from extractors.ecommerce_discovery import EcommerceDiscovery
from extractors.ecommerce_normalizer import EcommerceNormalizer
from extractors.ecommerce_parser import EcommerceParser

logger = logging.getLogger(__name__)


class WooCommercePlatform(BaseExtractor):
    """WooCommerce extractor using public Store API, sitemaps, JSON-LD, and DOM fallback."""

    def __init__(self, engine):
        super().__init__(engine)
        self.discovery = EcommerceDiscovery(engine)

    def _convert_store_api_item(self, item, base_origin, source_url):
        prices = item.get("prices") or {}
        minor_unit = int(prices.get("currency_minor_unit") or 2)
        price = EcommerceNormalizer.parse_price(
            prices.get("price"), is_cents=True, minor_unit=minor_unit
        )
        regular_price = EcommerceNormalizer.parse_price(
            prices.get("regular_price"), is_cents=True, minor_unit=minor_unit
        )
        compare_at = (
            regular_price
            if regular_price is not None and price is not None and regular_price > price
            else None
        )

        categories = [
            c.get("name")
            for c in (item.get("categories") or [])
            if isinstance(c, dict) and c.get("name")
        ]
        tags = [
            t.get("name")
            for t in (item.get("tags") or [])
            if isinstance(t, dict) and t.get("name")
        ]
        images = [
            img.get("src")
            for img in (item.get("images") or [])
            if isinstance(img, dict) and img.get("src")
        ]

        raw = {
            "product_id": item.get("id"),
            "product_name": item.get("name"),
            "product_url": item.get("permalink"),
            "handle": item.get("slug"),
            "category": ", ".join(categories) if categories else None,
            "description": item.get("description") or item.get("short_description"),
            "price": price,
            "compare_at_price": compare_at,
            "currency": prices.get("currency_code"),
            "sku": item.get("sku"),
            "availability": item.get("is_in_stock"),
            "images": images,
            "tags": tags,
        }
        return EcommerceNormalizer.normalize_product(
            raw,
            platform="woocommerce",
            source="woocommerce_store_api",
            source_url=source_url,
            base_url=base_origin,
            is_cents=False,
        )

    def _try_store_api(self, base_origin, max_products, progress_callback=None):
        products = []
        endpoints = [
            f"{base_origin}/wp-json/wc/store/v1/products",
            f"{base_origin}/wp-json/wc/store/products",
        ]
        for ep in endpoints:
            page = 1
            while len(products) < max_products:
                per_page = min(100, max_products - len(products))
                page_url = f"{ep}?per_page={per_page}&page={page}"
                try:
                    data = self.fetch_json(page_url)
                except RateLimitError:
                    raise
                except (NotFoundError, AccessRestrictedError, ScraperRequestError, ValueError):
                    break

                if not isinstance(data, list) or not data:
                    break

                for item in data:
                    if len(products) >= max_products:
                        break
                    norm = self._convert_store_api_item(item, base_origin, page_url)
                    if norm:
                        products.append(norm)
                        if progress_callback:
                            progress_callback(
                                len(products),
                                max_products,
                                f"WooCommerce API: {norm.get('product_name')}",
                            )

                if len(data) < per_page:
                    break
                page += 1
            if products:
                break
        return products

    def extract(self, url, max_products=250, progress_callback=None):
        self.reset_stats()
        self.last_stats["platform"] = "woocommerce"
        base_origin = self.get_base_origin(url)
        products = []

        # 1. Public Store API
        try:
            products = self._try_store_api(
                base_origin, max_products, progress_callback=progress_callback
            )
            if products:
                self.last_stats["discovered"] = len(products)
                self.last_stats["extracted"] = len(products)
                self.last_stats["status"] = "completed"
                return products[:max_products]
        except RateLimitError as exc:
            self.last_stats["rate_limited"] = True
            self.last_stats["retry_after"] = exc.retry_after
            self.last_stats["status"] = "rate_limited"
            self.last_stats["message"] = str(exc)
            return products

        # 2. Sitemap + HTML discovery fallback
        discovered_urls = []
        try:
            discovered_urls = self.discovery.discover_from_sitemap(
                [
                    f"{base_origin}/product-sitemap.xml",
                    f"{base_origin}/sitemap_index.xml",
                    f"{base_origin}/sitemap.xml",
                ],
                url_filter=lambda u: "/product/" in urlparse(u).path.lower(),
                max_urls=max_products,
                child_sitemap_filter=lambda u: "product" in u.lower(),
            )
        except RateLimitError as exc:
            self.last_stats["rate_limited"] = True
            self.last_stats["status"] = "rate_limited"
            self.last_stats["message"] = str(exc)
            return products
        except AccessRestrictedError as exc:
            self.last_stats["access_restricted"] = True
            self.last_stats["failed_urls"][url] = str(exc)

        if not discovered_urls:
            try:
                html = self.fetch_html(url)
                single = EcommerceParser.parse_product_page(
                    html, url, platform="woocommerce"
                )
                links, _ = self.discovery.extract_links_from_html(
                    html, url, path_hints=["/product/"]
                )
                if links:
                    discovered_urls = links[:max_products]
                elif single:
                    self.last_stats["discovered"] = 1
                    self.last_stats["extracted"] = 1
                    self.last_stats["status"] = "completed"
                    return [single]
            except RateLimitError as exc:
                self.last_stats["rate_limited"] = True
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

        self.last_stats["discovered"] = len(discovered_urls)
        for prod_url in discovered_urls[:max_products]:
            try:
                html = self.fetch_html(prod_url)
                parsed = EcommerceParser.parse_product_page(
                    html, prod_url, platform="woocommerce"
                )
                if parsed:
                    products.append(parsed)
                    self.last_stats["extracted"] = len(products)
                    if progress_callback:
                        progress_callback(
                            len(products),
                            max_products,
                            f"WooCommerce page: {parsed.get('product_name')}",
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
