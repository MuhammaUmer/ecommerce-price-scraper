import logging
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


class GenericPlatform(BaseExtractor):
    """Generic e-commerce extractor supporting custom CSS selectors, sitemaps, JSON-LD, OpenGraph, and DOM."""

    def __init__(self, engine):
        super().__init__(engine)
        self.discovery = EcommerceDiscovery(engine)

    def extract(self, url, max_products=250, selectors=None, progress_callback=None):
        self.reset_stats()
        self.last_stats["platform"] = "generic"
        base_origin = self.get_base_origin(url)
        products = []

        # 1. Custom CSS selector mode (single or paginated listing page)
        if selectors and str(selectors.get("product_container") or "").strip():
            current_url = url
            visited = set()
            while current_url and len(products) < max_products and current_url not in visited:
                visited.add(current_url)
                try:
                    html = self.fetch_html(current_url)
                except RateLimitError as exc:
                    self.last_stats["rate_limited"] = True
                    self.last_stats["retry_after"] = exc.retry_after
                    self.last_stats["failed"] += 1
                    self.last_stats["failed_urls"][current_url] = str(exc)
                    self.last_stats["status"] = "rate_limited"
                    self.last_stats["message"] = str(exc)
                    return products[:max_products]
                except AccessRestrictedError as exc:
                    self.last_stats["access_restricted"] = True
                    self.last_stats["failed"] += 1
                    self.last_stats["failed_urls"][current_url] = str(exc)
                    self.last_stats["status"] = "restricted"
                    self.last_stats["message"] = str(exc)
                    return products[:max_products]
                except ScraperRequestError as exc:
                    self.last_stats["failed"] += 1
                    self.last_stats["failed_urls"][current_url] = str(exc)
                    break

                page_items = EcommerceParser.extract_custom_selectors(
                    html, selectors, page_url=current_url, platform="generic"
                )
                self.last_stats["discovered"] += len(page_items)
                for item in page_items:
                    if len(products) >= max_products:
                        break
                    products.append(item)
                    self.last_stats["extracted"] = len(products)
                    if progress_callback:
                        progress_callback(
                            len(products),
                            max_products,
                            f"Extracted: {item.get('product_name')}",
                        )

                # Follow explicit next_page selector if user configured one
                next_sel = selectors.get("next_page")
                current_url = None
                if next_sel:
                    soup = self.make_soup(html)
                    next_el = soup.select_one(next_sel)
                    if next_el and next_el.get("href"):
                        current_url = self.normalize_url(
                            next_el.get("href"), base_url=url
                        )

            self.last_stats["status"] = "completed"
            return products[:max_products]

        # 2. Automatic generic extraction: check landing page JSON-LD / OpenGraph / DOM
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

        discovered_urls = []
        if landing_html:
            soup = self.make_soup(landing_html)
            json_ld_items = EcommerceParser.extract_json_ld_products(
                soup, page_url=url
            )
            if len(json_ld_items) > 1:
                for raw in json_ld_items[:max_products]:
                    norm = EcommerceNormalizer.normalize_product(
                        raw,
                        platform="generic",
                        source="json_ld",
                        source_url=url,
                        base_url=base_origin,
                    )
                    if norm:
                        products.append(norm)
                self.last_stats["discovered"] = len(products)
                self.last_stats["extracted"] = len(products)
                self.last_stats["status"] = "completed"
                return products[:max_products]

            if len(json_ld_items) == 1:
                single = EcommerceParser.parse_product_page(
                    landing_html, url, platform="generic"
                )
                if single:
                    self.last_stats["discovered"] = 1
                    self.last_stats["extracted"] = 1
                    self.last_stats["status"] = "completed"
                    return [single]

            # Look for product-like links on the page
            links, _ = self.discovery.extract_links_from_html(
                landing_html,
                url,
                path_hints=["/product/", "/products/", "/item/", "/p/"],
            )
            discovered_urls.extend(links)

        if len(discovered_urls) < max_products:
            try:
                sm_urls = self.discovery.discover_from_sitemap(
                    [f"{base_origin}/sitemap.xml", f"{base_origin}/sitemap_index.xml"],
                    url_filter=lambda u: any(
                        h in urlparse(u).path.lower()
                        for h in ("/product", "/item/", "/p/")
                    ),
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

        if not discovered_urls and landing_html:
            single = EcommerceParser.parse_product_page(
                landing_html, url, platform="generic"
            )
            if single:
                self.last_stats["discovered"] = 1
                self.last_stats["extracted"] = 1
                self.last_stats["status"] = "completed"
                return [single]

        self.last_stats["discovered"] = len(discovered_urls)
        for prod_url in discovered_urls[:max_products]:
            try:
                html = self.fetch_html(prod_url)
                parsed = EcommerceParser.parse_product_page(
                    html, prod_url, platform="generic"
                )
                if parsed:
                    products.append(parsed)
                    self.last_stats["extracted"] = len(products)
                    if progress_callback:
                        progress_callback(
                            len(products),
                            max_products,
                            f"Generic page: {parsed.get('product_name')}",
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
