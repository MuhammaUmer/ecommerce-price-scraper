import logging
from urllib.parse import urlparse

from engines.exceptions import (
    AccessRestrictedError,
    RateLimitError,
    ScraperRequestError,
)
from extractors.base_extractor import BaseExtractor
from extractors.ecommerce_discovery import EcommerceDiscovery
from extractors.ecommerce_parser import EcommerceParser

logger = logging.getLogger(__name__)


class MagentoPlatform(BaseExtractor):
    """Magento extractor using sitemaps, category/product HTML, and JSON-LD."""

    def __init__(self, engine):
        super().__init__(engine)
        self.discovery = EcommerceDiscovery(engine)

    def extract(self, url, max_products=250, progress_callback=None):
        self.reset_stats()
        self.last_stats["platform"] = "magento"
        base_origin = self.get_base_origin(url)
        products = []
        discovered_urls = []

        # 1. Try direct page first to check if it's already a product or category page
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
            if json_ld:
                parsed = EcommerceParser.parse_product_page(
                    landing_html, url, platform="magento"
                )
                if parsed:
                    self.last_stats["discovered"] = 1
                    self.last_stats["extracted"] = 1
                    self.last_stats["status"] = "completed"
                    return [parsed]

            # Look for Magento category product links
            links = []
            for a in soup.select("a.product-item-link, .product-item a[href]"):
                href = a.get("href")
                norm = self.normalize_url(href, base_url=url)
                if norm and norm not in links:
                    links.append(norm)
            discovered_urls.extend(links)

        # 2. Sitemap discovery if still needed
        if len(discovered_urls) < max_products:
            try:
                sm_urls = self.discovery.discover_from_sitemap(
                    [f"{base_origin}/sitemap.xml"],
                    url_filter=lambda u: urlparse(u).path not in ("", "/"),
                    max_urls=max_products,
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
                self.last_stats["failed_urls"][f"{base_origin}/sitemap.xml"] = str(exc)

        self.last_stats["discovered"] = len(discovered_urls)

        for prod_url in discovered_urls[:max_products]:
            try:
                html = self.fetch_html(prod_url)
                parsed = EcommerceParser.parse_product_page(
                    html, prod_url, platform="magento"
                )
                if parsed:
                    products.append(parsed)
                    self.last_stats["extracted"] = len(products)
                    if progress_callback:
                        progress_callback(
                            len(products),
                            max_products,
                            f"Magento page: {parsed.get('product_name')}",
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
