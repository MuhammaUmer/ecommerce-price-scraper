import logging
import re
from urllib.parse import urlparse

from engines.exceptions import (
    AccessRestrictedError,
    NotFoundError,
    RateLimitError,
    ScraperRequestError,
)
import config
from extractors.base_extractor import BaseExtractor
from extractors.ecommerce_discovery import EcommerceDiscovery
from extractors.robots import RobotsPolicy
from extractors.ecommerce_normalizer import EcommerceNormalizer
from extractors.ecommerce_parser import EcommerceParser
from processors.progress_manager import ProgressManager

logger = logging.getLogger(__name__)


class ShopifyExtractor(BaseExtractor):
    """Multi-source Shopify extractor with isolated strategies, checkpoint/resume, and store-wide 429 enforcement."""

    def __init__(self, engine, progress_manager=None, browser_engine=None):
        super().__init__(engine)
        self.progress_manager = progress_manager or ProgressManager()
        self.discovery = EcommerceDiscovery(engine)
        self.browser_engine = browser_engine
        self.reset_stats()  # source_diagnostics/method_counts exist pre-extract
        self.robots_policy = None  # P0 v3: robots.txt policy for the current store
        self.currency_pinned = None  # P0 v3: pinned reporting currency for the current store

    def reset_stats(self):
        super().reset_stats()
        self.last_stats["source_diagnostics"] = {}
        # Structured per-method success counts (which cascade leg worked).
        self.last_stats["method_counts"] = {}
        self._json_probes_dead = False

    def _record_method(self, product):
        if product:
            src = product.get("source") or "unknown"
            counts = self.last_stats.setdefault("method_counts", {})
            counts[src] = counts.get(src, 0) + 1

    @staticmethod
    def _detect_store_currency_from_html(html):
        if not html:
            return None
        patterns = [
            r'"active"\s*:\s*"([A-Z]{3})"',
            r'Shopify\.currency\s*=\s*\{[^}]*"active"\s*:\s*"([A-Z]{3})"',
            r'"currencyCode"\s*:\s*"([A-Z]{3})"',
            r'property=["\'](?:og|product):price:currency["\'][^>]*content=["\']([A-Z]{3})["\']',
        ]
        for pat in patterns:
            match = re.search(pat, html, re.IGNORECASE)
            if match:
                return match.group(1).upper()
        return None

    @staticmethod
    def _is_shopify_product_url(url):
        if not url:
            return False
        path = urlparse(url).path.lower()
        return "/products/" in path and not path.endswith("/products")

    @staticmethod
    def _is_shopify_collection_url(url):
        if not url:
            return False
        path = urlparse(url).path.lower().rstrip("/")
        return "/collections/" in path and "/products/" not in path

    @staticmethod
    def _extract_handle_from_url(url):
        path = urlparse(url).path.strip("/")
        if "/products/" in f"/{path}":
            after = f"/{path}".split("/products/", 1)[1]
            return after.split("/", 1)[0].split("?", 1)[0]
        return None

    def _convert_shopify_api_product(
        self, raw_prod, base_origin, source, source_url, currency=None, is_cents=False
    ):
        handle = raw_prod.get("handle")
        product_url = (
            f"{base_origin}/products/{handle}"
            if handle
            else raw_prod.get("url")
        )
        if product_url and product_url.startswith("/"):
            product_url = f"{base_origin}{product_url}"

        images = raw_prod.get("images") or []
        if not images and raw_prod.get("featured_image"):
            images = [raw_prod["featured_image"]]

        payload = {
            "id": raw_prod.get("id"),
            "title": raw_prod.get("title"),
            "handle": handle,
            "product_url": product_url,
            "vendor": raw_prod.get("vendor"),
            "product_type": raw_prod.get("product_type") or raw_prod.get("type"),
            "body_html": raw_prod.get("body_html") or raw_prod.get("description"),
            "variants": raw_prod.get("variants") or [],
            "images": images,
            "tags": raw_prod.get("tags") or [],
            "options": raw_prod.get("options") or [],
            "price": raw_prod.get("price"),
            "compare_at_price": raw_prod.get("compare_at_price"),
            "price_min": raw_prod.get("price_min"),
            "price_max": raw_prod.get("price_max"),
            "currency": currency,
            "availability": raw_prod.get("available"),
        }
        return EcommerceNormalizer.normalize_product(
            payload,
            platform="shopify",
            source=source,
            source_url=source_url,
            base_url=base_origin,
            is_cents=is_cents,
        )

    def _save_extracted_product(
        self, product, job_name, products, completed_norm_urls
    ):
        if not product:
            return False
        prod_url = product.get("product_url") or ""
        norm_url = self.normalize_url(prod_url) if prod_url else None
        if norm_url and norm_url in completed_norm_urls:
            self.last_stats["skipped"] += 1
            return False

        if job_name and prod_url:
            added = self.progress_manager.add_product(job_name, product, prod_url)
            if not added:
                self.last_stats["skipped"] += 1
                return False

        if norm_url:
            completed_norm_urls.add(norm_url)
        products.append(product)
        self._record_method(product)
        self.last_stats["extracted"] = len(products)
        return True

    def _extract_from_products_json_endpoint(
        self,
        endpoint_base,
        base_origin,
        source_label,
        diag_key,
        max_products,
        job_name,
        products,
        completed_norm_urls,
        discovered_norm_urls,
        store_currency=None,
        progress_callback=None,
        currency=None,  # P0 v3: pinned currency, appended as ?currency=
    ):
        """
        Isolated Strategy 1: Shopify public JSON endpoints (/products.json, /collections/<h>/products.json).
        Returns True if endpoint rate-limited (HTTP 429) so caller can pivot to independent sources.
        """
        # P0 v3: honour robots.txt — never use a JSON endpoint it disallows.
        if self.robots_policy is not None and not self.robots_policy.allows(endpoint_base):
            self.last_stats["source_diagnostics"][diag_key] = "robots_disallowed"
            logger.warning("robots.txt disallows %s; skipping JSON endpoint.", endpoint_base)
            return False
        page = 1
        extracted_from_endpoint = 0
        seen_keys = {
            str(prod.get("handle") or prod.get("product_id"))
            for prod in products
            if prod.get("handle") or prod.get("product_id")
        }
        while len(products) < max_products:
            limit = min(250, max_products - len(products))
            sep = "&" if "?" in endpoint_base else "?"
            page_url = f"{endpoint_base}{sep}limit={limit}&page={page}"
            # P0 v3: pin currency on every Shopify JSON request so prices in
            # one report are always comparable (fixes the Outerknown JPY bug).
            if currency:
                page_url = f"{page_url}&currency={currency}"
            try:
                data = self.fetch_json(page_url)
            except NotFoundError:
                logger.info("JSON endpoint not available (404): %s", page_url)
                self.last_stats["source_diagnostics"].setdefault(
                    diag_key, "not_found (HTTP 404)"
                )
                return False
            except AccessRestrictedError as exc:
                logger.warning("Access restricted on %s: %s", page_url, exc)
                self.last_stats["access_restricted"] = True
                self.last_stats["failed_urls"][page_url] = str(exc)
                self.last_stats["source_diagnostics"][diag_key] = (
                    f"restricted (HTTP {exc.status_code})"
                )
                return False
            except RateLimitError as exc:
                retry_note = (
                    f", Retry-After={exc.retry_after:.1f}s"
                    if exc.retry_after is not None
                    else ""
                )
                logger.warning(
                    "JSON endpoint rate-limited (HTTP 429%s): %s. "
                    "Isolating failure and verifying independent public sources.",
                    retry_note,
                    page_url,
                )
                self.last_stats["retry_after"] = exc.retry_after
                self.last_stats["failed_urls"][page_url] = str(exc)
                self.last_stats["source_diagnostics"][diag_key] = (
                    f"rate_limited (HTTP 429{retry_note})"
                )
                if job_name:
                    self.progress_manager.mark_failed(job_name, page_url, str(exc))
                return True
            except (ScraperRequestError, ValueError) as exc:
                logger.info("Skipping JSON endpoint %s: %s", page_url, exc)
                self.last_stats["source_diagnostics"].setdefault(
                    diag_key, f"unavailable ({exc})"
                )
                return False

            items = data.get("products") if isinstance(data, dict) else None
            if not items:
                if extracted_from_endpoint == 0:
                    self.last_stats["source_diagnostics"].setdefault(diag_key, "empty")
                break

            page_batch = []
            for raw_prod in items:
                if len(products) >= max_products:
                    break
                prod = self._convert_shopify_api_product(
                    raw_prod,
                    base_origin=base_origin,
                    source=source_label,
                    source_url=page_url,
                    currency=store_currency,
                    is_cents=False,
                )
                if not prod:
                    continue
                prod_url = prod.get("product_url") or ""
                norm = self.normalize_url(prod_url) if prod_url else None
                if norm and norm not in discovered_norm_urls:
                    discovered_norm_urls.add(norm)
                    self.last_stats["discovered"] = len(discovered_norm_urls)

                if norm and norm in completed_norm_urls:
                    self.last_stats["skipped"] += 1
                    continue
                dedupe_key = str(prod.get("handle") or prod.get("product_id") or "")
                if dedupe_key and dedupe_key in seen_keys:
                    self.last_stats["skipped"] += 1
                    continue
                if dedupe_key:
                    seen_keys.add(dedupe_key)

                if norm:
                    completed_norm_urls.add(norm)
                products.append(prod)
                self._record_method(prod)
                self.last_stats["extracted"] = len(products)
                if job_name and prod_url:
                    page_batch.append((prod, prod_url))
                extracted_from_endpoint += 1
                if progress_callback:
                    progress_callback(
                        len(products),
                        max_products,
                        f"Extracted {len(products)}/{max_products}: {prod.get('product_name') or prod_url}",
                    )

            if job_name and page_batch:
                self.progress_manager.add_products_batch(job_name, page_batch)

            self.last_stats["source_diagnostics"][diag_key] = (
                f"accessible ({extracted_from_endpoint} extracted)"
            )
            if len(items) < limit:
                break
            page += 1

        return False

    def _extract_via_collections_json(
        self, base_origin, max_products, job_name, products,
        completed_norm_urls, discovered_norm_urls, store_currency,
        progress_callback=None,
    ):
        """Cascade leg: /collections.json -> per-collection products.json.

        Useful when the storefront HTML is challenged but Shopify's
        public JSON endpoints are open, or /products.json is capped.
        Returns True if a JSON endpoint rate-limited (429)."""
        index_url = f"{base_origin}/collections.json?limit=250"
        if self.robots_policy is not None and not self.robots_policy.allows(index_url):
            self.last_stats["source_diagnostics"]["public_collections_json"] = "robots_disallowed"
            return False
        try:
            data = self.fetch_json(index_url)
        except RateLimitError as exc:
            self.last_stats["source_diagnostics"]["public_collections_json"] = "rate_limited (HTTP 429)"
            self.last_stats["retry_after"] = exc.retry_after
            return True
        except AccessRestrictedError as exc:
            self.last_stats["access_restricted"] = True
            reason = getattr(exc, "reason", None)
            self.last_stats["source_diagnostics"]["public_collections_json"] = (
                f"restricted (HTTP {exc.status_code}" + (f", {reason}" if reason else "") + ")"
            )
            return False
        except (NotFoundError, ScraperRequestError, ValueError) as exc:
            self.last_stats["source_diagnostics"]["public_collections_json"] = f"unavailable ({exc})"
            return False
        collections = data.get("collections") if isinstance(data, dict) else None
        if not collections:
            self.last_stats["source_diagnostics"]["public_collections_json"] = "empty"
            return False
        # Largest collections first; cap probes to stay polite.
        collections = sorted(
            collections, key=lambda c: c.get("products_count") or 0, reverse=True
        )[:5]
        self.last_stats["source_diagnostics"]["public_collections_json"] = (
            f"accessible ({len(collections)} collections probed)"
        )
        for coll in collections:
            if len(products) >= max_products:
                break
            handle = coll.get("handle")
            if not handle or handle == "all":
                continue
            hit_429 = self._extract_from_products_json_endpoint(
                f"{base_origin}/collections/{handle}/products.json",
                base_origin=base_origin,
                source_label="shopify_collection_json",
                diag_key=f"collection_json:{handle}",
                max_products=max_products,
                job_name=job_name,
                products=products,
                completed_norm_urls=completed_norm_urls,
                discovered_norm_urls=discovered_norm_urls,
                store_currency=store_currency,
                progress_callback=progress_callback,
                currency=self.currency_pinned,
            )
            if hit_429:
                return True
        return False

    def _discover_from_atom_feed(
        self, base_origin, max_products, discovered_norm_urls, discovered_queue
    ):
        """Cascade leg: public Atom feed (/collections/all.atom).

        Shopify collection feeds list recent products with links; entries
        feed the per-product leg (JSON-LD/OpenGraph/.js). Discovery only.
        Returns number of product URLs added."""
        import xml.etree.ElementTree as ET

        feed_url = f"{base_origin}/collections/all.atom"
        if self.robots_policy is not None and not self.robots_policy.allows(feed_url):
            self.last_stats["source_diagnostics"]["public_atom_feed"] = "robots_disallowed"
            return 0
        try:
            text = self.fetch_html(feed_url)
        except RateLimitError:
            self.last_stats["source_diagnostics"]["public_atom_feed"] = "rate_limited (HTTP 429)"
            raise
        except AccessRestrictedError as exc:
            self.last_stats["access_restricted"] = True
            self.last_stats["source_diagnostics"]["public_atom_feed"] = (
                f"restricted (HTTP {exc.status_code})"
            )
            return 0
        except ScraperRequestError as exc:
            self.last_stats["source_diagnostics"]["public_atom_feed"] = f"unavailable ({exc})"
            return 0
        added = 0
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            self.last_stats["source_diagnostics"]["public_atom_feed"] = "unparseable"
            return 0
        for elem in root.iter():
            href = elem.attrib.get("href") if elem.tag.endswith("link") else None
            if href and self._is_shopify_product_url(href):
                norm_u = self.normalize_url(href)
                if norm_u and norm_u not in discovered_norm_urls:
                    discovered_norm_urls.add(norm_u)
                    discovered_queue.append(norm_u)
                    added += 1
                    if len(discovered_queue) >= max_products:
                        break
        self.last_stats["source_diagnostics"]["public_atom_feed"] = (
            f"accessible ({added} product URLs)" if added else "empty"
        )
        return added

    def _discover_from_sitemaps_isolated(
        self, base_origin, max_products, discovered_norm_urls, discovered_queue
    ):
        # P0 v3: honour robots.txt for sitemap paths.
        if self.robots_policy is not None and not self.robots_policy.allows(f"{base_origin}/sitemap.xml"):
            self.last_stats["source_diagnostics"]["public_sitemaps"] = "robots_disallowed"
            logger.warning("robots.txt disallows sitemap for %s; skipping sitemap discovery.", base_origin)
            return 0
        """Isolated Strategy 2: Public product sitemaps & sitemap indexes."""
        sitemap_urls = [
            f"{base_origin}/sitemap.xml",
            f"{base_origin}/sitemap_products_1.xml",
        ]
        try:
            sm_found = self.discovery.discover_from_sitemap(
                sitemap_urls,
                url_filter=self._is_shopify_product_url,
                max_urls=max(max_products * 2, 50),
                child_sitemap_filter=lambda u: "product" in u.lower()
                or "sitemap" in u.lower(),
            )
            added = 0
            for u in sm_found:
                norm_u = self.normalize_url(u)
                if norm_u and norm_u not in discovered_norm_urls:
                    discovered_norm_urls.add(norm_u)
                    discovered_queue.append(norm_u)
                    added += 1
            self.last_stats["source_diagnostics"]["public_sitemaps"] = (
                f"accessible ({len(sm_found)} URLs)"
                if sm_found
                else "empty_or_not_found"
            )
            return added
        except RateLimitError as exc:
            self.last_stats["source_diagnostics"]["public_sitemaps"] = (
                "rate_limited (HTTP 429)"
            )
            raise exc
        except AccessRestrictedError as exc:
            self.last_stats["access_restricted"] = True
            self.last_stats["failed_urls"][f"{base_origin}/sitemap.xml"] = str(exc)
            self.last_stats["source_diagnostics"]["public_sitemaps"] = (
                f"restricted (HTTP {exc.status_code})"
            )
            return 0

    def _discover_from_collection_pages_isolated(
        self,
        normalized_input_url,
        base_origin,
        landing_html,
        max_products,
        discovered_norm_urls,
        discovered_queue,
        use_browser=False,
    ):
        """Isolated Strategy 3: Public collection HTML pages & storefront links."""
        collection_candidates = []
        seen_collections = set()

        if self._is_shopify_collection_url(normalized_input_url):
            collection_candidates.append(normalized_input_url)
            seen_collections.add(normalized_input_url)

        if landing_html:
            # Extract direct /products/ links from landing page
            html_links, next_page = self.discovery.extract_links_from_html(
                landing_html,
                normalized_input_url,
                path_hints=["/products/"],
            )
            for u in html_links:
                norm_u = self.normalize_url(u)
                if norm_u and norm_u not in discovered_norm_urls:
                    discovered_norm_urls.add(norm_u)
                    discovered_queue.append(norm_u)

            # Extract /collections/ links from landing page
            coll_links, _ = self.discovery.extract_links_from_html(
                landing_html,
                normalized_input_url,
                path_hints=["/collections/"],
            )
            for cl in coll_links:
                if self._is_shopify_collection_url(cl) and cl not in seen_collections:
                    seen_collections.add(cl)
                    collection_candidates.append(cl)

            # Follow pagination if landing page itself is a collection/catalog
            pages_followed = 0
            while (
                next_page
                and pages_followed < 3
                and len(discovered_queue) < max_products
            ):
                pages_followed += 1
                try:
                    next_html = self.fetch_html(next_page)
                except RateLimitError:
                    self.last_stats["source_diagnostics"]["public_collection_pages"] = (
                        "rate_limited (HTTP 429)"
                    )
                    raise
                except AccessRestrictedError as exc:
                    self.last_stats["access_restricted"] = True
                    self.last_stats["failed_urls"][next_page] = str(exc)
                    break
                except ScraperRequestError:
                    break
                more_links, next_page = self.discovery.extract_links_from_html(
                    next_html, next_page, path_hints=["/products/"]
                )
                for u in more_links:
                    norm_u = self.normalize_url(u)
                    if norm_u and norm_u not in discovered_norm_urls:
                        discovered_norm_urls.add(norm_u)
                        discovered_queue.append(norm_u)

        # Probe /collections/all and up to 2 discovered collections if more product URLs are needed
        all_coll = self.normalize_url(f"{base_origin}/collections/all")
        if all_coll and all_coll not in seen_collections:
            collection_candidates.append(all_coll)

        probed_collections = 0
        accessible_collections = 0
        for coll_url in collection_candidates:
            if len(discovered_queue) >= max_products or probed_collections >= 3:
                break
            if coll_url == normalized_input_url and landing_html:
                accessible_collections += 1
                continue
            probed_collections += 1
            try:
                coll_html = self._fetch_html_with_optional_browser(
                    coll_url, use_browser=use_browser
                )
            except RateLimitError:
                self.last_stats["source_diagnostics"]["public_collection_pages"] = (
                    "rate_limited (HTTP 429)"
                )
                raise
            except AccessRestrictedError as exc:
                self.last_stats["access_restricted"] = True
                self.last_stats["failed_urls"][coll_url] = str(exc)
                continue
            except ScraperRequestError:
                continue

            accessible_collections += 1
            links, _ = self.discovery.extract_links_from_html(
                coll_html, coll_url, path_hints=["/products/"]
            )
            if not links and self.browser_engine and not use_browser:
                # Static collection HTML had 0 product links; try Playwright if available
                try:
                    rendered_html = self.browser_engine.get_html(coll_url)
                    self.last_stats["source_diagnostics"]["playwright_rendered"] = "accessible"
                    links, _ = self.discovery.extract_links_from_html(
                        rendered_html, coll_url, path_hints=["/products/"]
                    )
                except RateLimitError:
                    raise
                except ScraperRequestError as exc:
                    self.last_stats["source_diagnostics"]["playwright_rendered"] = (
                        f"unavailable ({exc})"
                    )

            for u in links:
                norm_u = self.normalize_url(u)
                if norm_u and norm_u not in discovered_norm_urls:
                    discovered_norm_urls.add(norm_u)
                    discovered_queue.append(norm_u)

        if "public_collection_pages" not in self.last_stats["source_diagnostics"]:
            if discovered_queue or accessible_collections > 0:
                self.last_stats["source_diagnostics"]["public_collection_pages"] = (
                    f"accessible ({len(discovered_queue)} candidate URLs)"
                )
            else:
                self.last_stats["source_diagnostics"]["public_collection_pages"] = (
                    "no_product_links_found"
                )

    def _fetch_html_with_optional_browser(self, target_url, use_browser=False):
        if use_browser and self.browser_engine is not None:
            html = self.browser_engine.get_html(target_url)
            self.last_stats["source_diagnostics"]["playwright_rendered"] = "accessible"
            return html
        return self.fetch_html(target_url)

    def _extract_single_product_url(
        self,
        prod_url,
        base_origin,
        store_currency=None,
        skip_json_endpoints=False,
        use_browser=False,
    ):
        """
        Isolated Strategy 4: Extract single product from:
        1) /products/<handle>.json & .js (unless JSON endpoints are already rate-limited)
        2) Product HTML page (Embedded JSON -> JSON-LD -> OpenGraph -> Product DOM)
        3) Playwright-rendered page when static HTML lacks product structure (never to evade 403/429)
        """
        handle = self._extract_handle_from_url(prod_url)
        json_rate_limited_exc = None
        json_404 = 0

        if handle and not skip_json_endpoints:
            # 1a. Try /products/<handle>.json (standard decimal string prices)
            json_url = f"{base_origin}/products/{handle}.json"
            if store_currency:  # P0 v3: pinned currency
                json_url = f"{json_url}?currency={store_currency}"
            try:
                data = self.fetch_json(json_url)
                raw_prod = data.get("product") if isinstance(data, dict) else None
                if isinstance(raw_prod, dict):
                    return (
                        self._convert_shopify_api_product(
                            raw_prod,
                            base_origin=base_origin,
                            source="shopify_product_json",
                            source_url=json_url,
                            currency=store_currency,
                            is_cents=False,
                        ),
                        False,
                    )
            except RateLimitError as exc:
                json_rate_limited_exc = exc
                self.last_stats["source_diagnostics"]["public_product_json"] = (
                    "rate_limited (HTTP 429)"
                )
            except AccessRestrictedError:
                pass
            except NotFoundError:
                json_404 += 1
            except (ScraperRequestError, ValueError):
                pass

            # 1b. Try /products/<handle>.js (Shopify Ajax API: prices in cents)
            if json_rate_limited_exc is None:
                js_url = f"{base_origin}/products/{handle}.js"
                if store_currency:  # P0 v3: pinned currency
                    js_url = f"{js_url}?currency={store_currency}"
                try:
                    data = self.fetch_json(js_url)
                    if isinstance(data, dict) and (
                        data.get("title") or data.get("variants")
                    ):
                        return (
                            self._convert_shopify_api_product(
                                data,
                                base_origin=base_origin,
                                source="shopify_product_js",
                                source_url=js_url,
                                currency=store_currency,
                                is_cents=True,
                            ),
                            False,
                        )
                except RateLimitError as exc:
                    json_rate_limited_exc = exc
                    self.last_stats["source_diagnostics"]["public_product_json"] = (
                        "rate_limited (HTTP 429)"
                    )
                except AccessRestrictedError:
                    pass
                except NotFoundError:
                    json_404 += 1
                except (ScraperRequestError, ValueError):
                    pass
            if json_404 >= 2:
                # Headless storefront: stop probing .json/.js per product.
                self._json_probes_dead = True
                self.last_stats["source_diagnostics"].setdefault(
                    "json_endpoints",
                    "per-product .json/.js 404; probes skipped for remaining products",
                )

        # 2. Independent Product HTML strategy (never skipped when JSON endpoints returned 429)
        try:
            html = self._fetch_html_with_optional_browser(
                prod_url, use_browser=use_browser
            )
        except (RateLimitError, AccessRestrictedError):
            raise
        except ScraperRequestError as exc:
            # If JSON endpoint hit 429 and the HTML page itself wasn't accessible, surface the 429
            if json_rate_limited_exc is not None:
                raise json_rate_limited_exc from exc
            raise

        detected_currency = store_currency or self._detect_store_currency_from_html(
            html
        )
        parsed = EcommerceParser.parse_product_page(
            html, prod_url, platform="shopify"
        )

        # 3. Playwright fallback ONLY when static HTML returned 200 OK yet had no product structure
        if (
            parsed is None
            and not use_browser
            and self.browser_engine is not None
        ):
            try:
                rendered_html = self.browser_engine.get_html(prod_url)
                self.last_stats["source_diagnostics"]["playwright_rendered"] = "accessible"
                detected_currency = (
                    detected_currency
                    or self._detect_store_currency_from_html(rendered_html)
                )
                parsed = EcommerceParser.parse_product_page(
                    rendered_html, prod_url, platform="shopify"
                )
                if parsed:
                    parsed["source"] = "playwright_rendered"
            except (RateLimitError, AccessRestrictedError):
                raise
            except ScraperRequestError as exc:
                self.last_stats["source_diagnostics"]["playwright_rendered"] = (
                    f"unavailable ({exc})"
                )

        if parsed:
            self.last_stats["source_diagnostics"].setdefault(
                "product_html", "accessible"
            )
            src = parsed.get("source")
            if src:
                self.last_stats["source_diagnostics"][src] = "accessible"
            if not parsed.get("currency") and detected_currency:
                parsed["currency"] = detected_currency

        return parsed, (json_rate_limited_exc is not None)

    # --- URL-only Cloudflare legs (2026-12-11) ---------------------------
    # Only the store URL is given; nothing is asked from the store and
    # the competitor is never switched. Ethical public routes only:
    # myshopify.com domain (Shopify's own domain for the same store),
    # /meta.json discovery, Storefront API with the public token the
    # storefront itself embeds, rendered public page. No CAPTCHA
    # solving, fingerprint spoofing, proxy rotation or evasion.

    @staticmethod
    def _host_of(url_or_host):
        host = urlparse(str(url_or_host)).netloc or str(url_or_host)
        return host.lower().split(":")[0].removeprefix("www.")

    @classmethod
    def discover_myshopify_from_html(cls, html):
        """myshopify domain the storefront itself publishes, or None."""
        if not html:
            return None
        patterns = [
            r'Shopify\.shop\s*=\s*["\']([a-z0-9][a-z0-9-]*\.myshopify\.com)["\']',
            r'"myshopify_domain"\s*:\s*"([a-z0-9][a-z0-9-]*\.myshopify\.com)"',
            r'"permanentDomain"\s*:\s*"([a-z0-9][a-z0-9-]*\.myshopify\.com)"',
        ]
        for pat in patterns:
            match = re.search(pat, html, re.IGNORECASE)
            if match:
                return match.group(1).lower()
        return None

    @staticmethod
    def discover_storefront_token(html):
        """Public Storefront access token embedded in the page, or None.

        Only tokens the storefront publishes to every visitor (headless
        themes / apps). Never guessed, never a private/Admin token.
        """
        if not html:
            return None
        patterns = [
            r'storefrontAccessToken["\']?\s*[:=]\s*["\']([A-Za-z0-9_-]{16,})["\']',
            r'x-shopify-storefront-access-token["\']?\s*[:=]\s*["\']([A-Za-z0-9_-]{16,})["\']',
            r'"storefront_access_token"\s*:\s*"([A-Za-z0-9_-]{16,})"',
        ]
        for pat in patterns:
            match = re.search(pat, html, re.IGNORECASE)
            if match:
                return match.group(1)
        return None

    def _discover_myshopify_domain(self, base_origin, landing_html=None):
        """HTML first, then public /meta.json (verified same store)."""
        found = self.discover_myshopify_from_html(landing_html)
        if found:
            self.last_stats["myshopify_domain"] = found
            self.last_stats["source_diagnostics"]["myshopify_discovery"] = (
                f"from storefront HTML: {found}")
            return found
        meta_url = f"{base_origin}/meta.json"
        try:
            meta = self.fetch_json(meta_url)
        except RateLimitError:
            raise
        except (AccessRestrictedError, NotFoundError,
                ScraperRequestError, ValueError) as exc:
            self.last_stats["source_diagnostics"]["myshopify_discovery"] = (
                f"meta.json unavailable ({exc})")
            return None
        if not isinstance(meta, dict):
            return None
        candidate = str(meta.get("myshopify_domain") or "").lower()
        if not candidate.endswith(".myshopify.com"):
            return None
        # Verify it is THIS store: meta.json domain/url must match the
        # given URL's host (www-insensitive). Wrong store = reject.
        meta_hosts = {
            self._host_of(meta.get("domain") or ""),
            self._host_of(meta.get("url") or ""),
            candidate,
        }
        if self._host_of(base_origin) not in meta_hosts:
            self.last_stats["source_diagnostics"]["myshopify_discovery"] = (
                f"rejected {candidate}: meta.json domain "
                f"{meta.get('domain')} != {base_origin}")
            return None
        self.last_stats["myshopify_domain"] = candidate
        self.last_stats["source_diagnostics"]["myshopify_discovery"] = (
            f"from public meta.json (verified domain "
            f"{meta.get('domain')}): {candidate}")
        return candidate

    def _extract_via_myshopify(self, base_origin, landing_html, max_products,
                               job_name, products, completed_norm_urls,
                               discovered_norm_urls, store_currency,
                               progress_callback=None):
        """Same store via Shopify's own myshopify.com domain.

        Custom-domain Cloudflare rules often 403 while Shopify's own
        domain serves the public catalogue. Product URLs stay on the
        given custom domain. Returns True on 429."""
        myshopify = self._discover_myshopify_domain(base_origin, landing_html)
        if not myshopify or self._host_of(base_origin) == myshopify:
            return False
        return self._extract_from_products_json_endpoint(
            f"https://{myshopify}/products.json",
            base_origin=base_origin,
            source_label="shopify_myshopify_products_json",
            diag_key="myshopify_products_json",
            max_products=max_products,
            job_name=job_name,
            products=products,
            completed_norm_urls=completed_norm_urls,
            discovered_norm_urls=discovered_norm_urls,
            store_currency=store_currency,
            progress_callback=progress_callback,
            currency=self.currency_pinned,
        )

    _STOREFRONT_QUERY = """
    query Products($first: Int!, $after: String) {
      products(first: $first, after: $after) {
        pageInfo { hasNextPage endCursor }
        edges { node {
          id title handle vendor productType descriptionHtml tags
          availableForSale
          featuredImage { url }
          images(first: 5) { edges { node { url } } }
          variants(first: 100) { edges { node {
            id title sku availableForSale
            price { amount currencyCode }
            compareAtPrice { amount }
            selectedOptions { name value }
          } } }
        } }
      }
    }"""

    def _extract_via_storefront_api(self, base_origin, landing_html,
                                    max_products, job_name, products,
                                    completed_norm_urls,
                                    discovered_norm_urls,
                                    progress_callback=None):
        """Official Storefront GraphQL with the public embedded token."""
        token = self.discover_storefront_token(landing_html)
        if not token:
            self.last_stats["source_diagnostics"]["storefront_api"] = (
                "no public token embedded in storefront HTML")
            return False
        post = getattr(self.engine, "post_json", None)
        if post is None:
            self.last_stats["source_diagnostics"]["storefront_api"] = (
                "engine has no post_json")
            return False
        host = self.last_stats.get("myshopify_domain") or self._host_of(base_origin)
        endpoint = f"https://{host}/api/2024-10/graphql.json"
        headers = {"X-Shopify-Storefront-Access-Token": token,
                   "Content-Type": "application/json"}
        cursor, extracted = None, 0
        while len(products) < max_products:
            first = min(250, max_products - len(products))
            try:
                data = post(endpoint, {
                    "query": self._STOREFRONT_QUERY,
                    "variables": {"first": first, "after": cursor},
                }, headers=headers)
            except RateLimitError:
                self.last_stats["source_diagnostics"]["storefront_api"] = (
                    "rate_limited (HTTP 429)")
                return True
            except (AccessRestrictedError, ScraperRequestError) as exc:
                self.last_stats["source_diagnostics"]["storefront_api"] = (
                    f"unavailable ({exc})")
                return False
            conn = ((data or {}).get("data") or {}).get("products") or {}
            edges = conn.get("edges") or []
            if not edges:
                break
            for edge in edges:
                node = edge.get("node") or {}
                variants = []
                for v_edge in (node.get("variants") or {}).get("edges") or []:
                    v = v_edge.get("node") or {}
                    opts = {o.get("name"): o.get("value")
                            for o in v.get("selectedOptions") or []}
                    variants.append({
                        "id": v.get("id"), "title": v.get("title"),
                        "sku": v.get("sku"),
                        "price": (v.get("price") or {}).get("amount"),
                        "compare_at_price": (v.get("compareAtPrice") or {}).get("amount"),
                        "available": v.get("availableForSale"),
                        "option1": list(opts.values())[0] if opts else None,
                    })
                images = [{"src": (i.get("node") or {}).get("url")}
                          for i in (node.get("images") or {}).get("edges") or []]
                if not images and (node.get("featuredImage") or {}).get("url"):
                    images = [{"src": node["featuredImage"]["url"]}]
                currency = None
                v_edges = (node.get("variants") or {}).get("edges") or []
                if v_edges:
                    currency = ((v_edges[0].get("node") or {}).get("price")
                                or {}).get("currencyCode")
                prod = self._convert_shopify_api_product(
                    {"id": node.get("id"), "title": node.get("title"),
                     "handle": node.get("handle"),
                     "vendor": node.get("vendor"),
                     "product_type": node.get("productType"),
                     "body_html": node.get("descriptionHtml"),
                     "tags": node.get("tags") or [],
                     "images": images, "variants": variants,
                     "available": node.get("availableForSale")},
                    base_origin=base_origin,
                    source="shopify_storefront_api",
                    source_url=endpoint, currency=currency, is_cents=False)
                if prod and self._save_extracted_product(
                        prod, job_name, products, completed_norm_urls):
                    extracted += 1
                    discovered_norm_urls.add(
                        self.normalize_url(prod.get("product_url") or ""))
                    if progress_callback:
                        progress_callback(len(products), max_products,
                                          f"Extracted {len(products)}/{max_products}")
                if len(products) >= max_products:
                    break
            page_info = conn.get("pageInfo") or {}
            if not page_info.get("hasNextPage"):
                break
            cursor = page_info.get("endCursor")
            if not cursor:
                break
        self.last_stats["source_diagnostics"]["storefront_api"] = (
            f"accessible ({extracted} extracted)" if extracted else "empty")
        self.last_stats["discovered"] = len(discovered_norm_urls)
        return False

    def extract(
        self,
        url,
        max_products=250,
        job_name=None,
        resume=True,
        progress_callback=None,
        use_browser=False,
        currency=None,  # P0 v3: pinned reporting currency (default USD, see below)
    ):
        self.reset_stats()
        self.last_stats["platform"] = "shopify"
        self.last_stats["status"] = "running"
        # P0 v3: currency is pinned only when the caller passes one
        # (the multi-store pipeline pins USD). When None, the old behaviour
        # applies: currency comes from the storefront HTML, and no currency
        # is ever invented when the store reports none.
        self.currency_pinned = currency
        self.last_stats["currency_pinned"] = self.currency_pinned
        self.robots_policy = None

        base_origin = self.get_base_origin(url)
        normalized_input_url = self.normalize_url(url) or url

        products = []
        completed_norm_urls = set()
        discovered_norm_urls = set()
        discovered_queue = []

        if job_name:
            if not resume:
                self.progress_manager.clear_progress(job_name)
            state = self.progress_manager.load_progress(job_name)
            saved_origin = state.get("store_url")
            if resume and saved_origin and self.get_base_origin(saved_origin) != base_origin:
                logger.warning(
                    "Checkpoint job '%s' belongs to %s, not %s. Starting fresh for %s to avoid mixing stores.",
                    job_name,
                    saved_origin,
                    base_origin,
                    base_origin,
                )
                self.progress_manager.clear_progress(job_name)
                state = self.progress_manager.load_progress(job_name)

            if not state.get("store_url"):
                state["store_url"] = base_origin
                state["job_config"] = {
                    "max_products": max_products,
                    "use_browser": bool(use_browser),
                }
                self.progress_manager.save_progress(job_name, state)

            products = list(state.get("products", []))
            for cu in state.get("completed_urls", []):
                norm_cu = self.normalize_url(cu)
                if norm_cu:
                    completed_norm_urls.add(norm_cu)
                    discovered_norm_urls.add(norm_cu)
            for du in state.get("discovered_urls", []):
                norm_du = self.normalize_url(du)
                if norm_du and norm_du not in discovered_norm_urls:
                    discovered_norm_urls.add(norm_du)
                    discovered_queue.append(du)

            self.last_stats["extracted"] = len(products)
            self.last_stats["discovered"] = len(discovered_norm_urls)

            if len(products) >= max_products:
                self.last_stats["status"] = "completed"
                self.last_stats["message"] = (
                    f"Loaded {max_products} products from checkpoint."
                )
                return products[:max_products]

        store_currency = self.currency_pinned  # P0 v3: pinned currency wins over HTML detection
        landing_html = None
        json_endpoints_rate_limited = False

        # P0 v3: fetch and honour robots.txt before any scraping.
        try:
            self.robots_policy = RobotsPolicy.fetch(
                base_origin, self.fetch_html, config.USER_AGENT
            )
            self.last_stats["robots_txt"] = self.robots_policy.summary()
            if self.robots_policy.crawl_delay:
                delay = float(self.robots_policy.crawl_delay)
                if delay > getattr(self.engine, "delay", 0):
                    self.engine.delay = delay
                    logger.info("Honouring robots.txt crawl-delay=%.1fs for %s.", delay, base_origin)
        except Exception as exc:  # never let robots handling break extraction
            logger.warning("robots.txt check failed for %s: %s", base_origin, exc)
            self.last_stats["robots_txt"] = f"robots.txt check failed: {exc}"

        try:
            # Probe landing page lightly to detect currency and links
            try:
                landing_html = self._fetch_html_with_optional_browser(
                    normalized_input_url, use_browser=use_browser
                )
                detected_currency = self._detect_store_currency_from_html(landing_html)
                if detected_currency and self.currency_pinned and detected_currency != self.currency_pinned:
                    logger.warning(
                        "Storefront HTML reports currency %s but pinned currency is %s; "
                        "using pinned currency for JSON requests.",
                        detected_currency, self.currency_pinned,
                    )
                    self.last_stats["currency_html_mismatch"] = (
                        f"HTML currency {detected_currency} differs from pinned {self.currency_pinned}"
                    )
                if not self.currency_pinned and detected_currency:
                    store_currency = detected_currency
                self.last_stats["store_currency"] = store_currency
                self.last_stats["source_diagnostics"]["storefront_landing"] = "accessible"
            except RateLimitError as exc:
                self.last_stats["source_diagnostics"]["storefront_landing"] = (
                    "rate_limited (HTTP 429)"
                )
                self._handle_rate_limit(exc, normalized_input_url, job_name)
                return products[:max_products]
            except AccessRestrictedError as exc:
                # HTML challenged/blocked (e.g. Cloudflare) does NOT end
                # extraction: public JSON endpoints, sitemaps and feeds
                # are separate legitimate legs of the cascade. Back off
                # the HTML leg only; never evade the challenge.
                self.last_stats["access_restricted"] = True
                self.last_stats["failed_urls"][normalized_input_url] = str(exc)
                reason = getattr(exc, "reason", None)
                self.last_stats["source_diagnostics"]["storefront_landing"] = (
                    f"restricted (HTTP {exc.status_code}"
                    + (f", {reason}" if reason else "")
                    + "); continuing cascade via public endpoints"
                )
                logger.warning(
                    "Landing page restricted (%s); continuing cascade via "
                    "public JSON/sitemap/feed endpoints.",
                    exc,
                )
                # Rendered public page leg: a real browser (identifying
                # UA) reading the public page as a visitor would. If
                # Cloudflare challenges the browser too, record and
                # stop this leg — never solve/evade the challenge.
                if self.browser_engine is not None and not use_browser:
                    try:
                        landing_html = self.browser_engine.get_html(
                            normalized_input_url)
                        self.last_stats["source_diagnostics"][
                            "playwright_rendered"] = "accessible (landing)"
                        detected_currency = (
                            self._detect_store_currency_from_html(landing_html))
                        if not self.currency_pinned and detected_currency:
                            store_currency = detected_currency
                    except RateLimitError:
                        self.last_stats["source_diagnostics"][
                            "playwright_rendered"] = "rate_limited (HTTP 429)"
                    except AccessRestrictedError as browser_exc:
                        self.last_stats["source_diagnostics"][
                            "playwright_rendered"] = (
                            f"restricted (HTTP {browser_exc.status_code}); "
                            "challenge not evaded")
                    except ScraperRequestError as browser_exc:
                        self.last_stats["source_diagnostics"][
                            "playwright_rendered"] = (
                            f"unavailable ({browser_exc})")
            except ScraperRequestError as exc:
                self.last_stats["source_diagnostics"]["storefront_landing"] = (
                    f"unavailable ({exc})"
                )
                logger.info(
                    "Landing page probe failed (%s): %s",
                    normalized_input_url,
                    exc,
                )

            # Direct /products/<handle> URL extraction
            if self._is_shopify_product_url(normalized_input_url):
                norm_target = self.normalize_url(normalized_input_url)
                if norm_target not in discovered_norm_urls:
                    discovered_norm_urls.add(norm_target)
                    self.last_stats["discovered"] = len(discovered_norm_urls)
                if norm_target not in completed_norm_urls:
                    try:
                        prod, _ = self._extract_single_product_url(
                            norm_target,
                            base_origin,
                            store_currency=store_currency,
                            use_browser=use_browser,
                        )
                        self._save_extracted_product(
                            prod, job_name, products, completed_norm_urls
                        )
                    except RateLimitError as exc:
                        self._handle_rate_limit(exc, norm_target, job_name)
                        return products[:max_products]
                    except AccessRestrictedError as exc:
                        self.last_stats["access_restricted"] = True
                        self.last_stats["failed"] += 1
                        self.last_stats["failed_urls"][norm_target] = str(exc)
                    except ScraperRequestError as exc:
                        self.last_stats["failed"] += 1
                        self.last_stats["failed_urls"][norm_target] = str(exc)
                        if job_name:
                            self.progress_manager.mark_failed(
                                job_name, norm_target, str(exc)
                            )

                self.last_stats["status"] = "completed"
                return products[:max_products]

            # Strategy 1a: Collection products.json if target URL is a collection
            if (
                self._is_shopify_collection_url(normalized_input_url)
                and len(products) < max_products
            ):
                coll_path = urlparse(normalized_input_url).path.rstrip("/")
                hit_429 = self._extract_from_products_json_endpoint(
                    f"{base_origin}{coll_path}/products.json",
                    base_origin=base_origin,
                    source_label="shopify_collection_json",
                    diag_key="public_collection_json",
                    max_products=max_products,
                    job_name=job_name,
                    products=products,
                    completed_norm_urls=completed_norm_urls,
                    discovered_norm_urls=discovered_norm_urls,
                    store_currency=store_currency,
                    progress_callback=progress_callback,
                    currency=self.currency_pinned,
                )
                if hit_429:
                    json_endpoints_rate_limited = True

            # Strategy 1b: Public /products.json endpoint (skipped if JSON endpoints just hit 429)
            if (
                not json_endpoints_rate_limited
                and len(products) < max_products
                and (not completed_norm_urls or (resume and not discovered_queue))
            ):
                hit_429 = self._extract_from_products_json_endpoint(
                    f"{base_origin}/products.json",
                    base_origin=base_origin,
                    source_label="shopify_products_json",
                    diag_key="public_product_json",
                    max_products=max_products,
                    job_name=job_name,
                    products=products,
                    completed_norm_urls=completed_norm_urls,
                    discovered_norm_urls=discovered_norm_urls,
                    store_currency=store_currency,
                    progress_callback=progress_callback,
                    currency=self.currency_pinned,
                )
                if hit_429:
                    json_endpoints_rate_limited = True

            # Strategy 1c: /collections.json -> collection products.json
            # (separate public leg when HTML or /products.json is blocked)
            _pj_diag = self.last_stats["source_diagnostics"].get("public_product_json", "")
            if (
                not json_endpoints_rate_limited
                and len(products) < max_products
                and not _pj_diag.startswith("accessible")
                and (not completed_norm_urls or not discovered_queue)
            ):
                hit_429 = self._extract_via_collections_json(
                    base_origin,
                    max_products,
                    job_name,
                    products,
                    completed_norm_urls,
                    discovered_norm_urls,
                    store_currency,
                    progress_callback=progress_callback,
                )
                if hit_429:
                    json_endpoints_rate_limited = True

            # Strategy 1d/1e (URL-only, 2026-12-11): myshopify.com
            # domain, then Storefront API — only when the custom-domain
            # JSON legs did not deliver (blocked/empty), so accessible
            # stores see no extra requests.
            _json_delivered = self.last_stats["source_diagnostics"].get(
                "public_product_json", "").startswith("accessible")
            if (
                not json_endpoints_rate_limited
                and len(products) < max_products
                and not _json_delivered
                and not discovered_queue  # resume: per-product leg owns it
            ):
                hit_429 = self._extract_via_myshopify(
                    base_origin, landing_html, max_products, job_name,
                    products, completed_norm_urls, discovered_norm_urls,
                    store_currency, progress_callback=progress_callback)
                if hit_429:
                    json_endpoints_rate_limited = True
            if (
                not json_endpoints_rate_limited
                and len(products) < max_products
                and not products
                and not discovered_queue
            ):
                hit_429 = self._extract_via_storefront_api(
                    base_origin, landing_html, max_products, job_name,
                    products, completed_norm_urls, discovered_norm_urls,
                    progress_callback=progress_callback)
                if hit_429:
                    json_endpoints_rate_limited = True

            _coll_diag = self.last_stats["source_diagnostics"].get(
                "public_collections_json", ""
            )
            json_endpoints_unavailable = (
                _pj_diag.startswith("not_found")
                and ("404" in _coll_diag or _coll_diag == "empty")
            )
            if json_endpoints_unavailable:
                self.last_stats["source_diagnostics"]["json_endpoints"] = (
                    "catalogue JSON unavailable (headless/non-Shopify "
                    "storefront suspected); probing first product only"
                )

            # Strategy 2 & 3: Independent Public Sitemaps + Public Collection HTML Discovery
            # Skip when /products.json already delivered the catalogue:
            # a store with fewer products than max_products is exhausted,
            # not incomplete — discovery/per-product legs would only
            # re-crawl the same products slowly (Wish ATL 2026-12-11).
            if len(products) < max_products and not _json_delivered:
                try:
                    self._discover_from_sitemaps_isolated(
                        base_origin,
                        max_products,
                        discovered_norm_urls,
                        discovered_queue,
                    )
                except RateLimitError as exc:
                    self._handle_rate_limit(
                        exc, f"{base_origin}/sitemap.xml", job_name
                    )
                    return products[:max_products]

                if len(discovered_queue) < max_products:
                    try:
                        self._discover_from_atom_feed(
                            base_origin,
                            max_products,
                            discovered_norm_urls,
                            discovered_queue,
                        )
                    except RateLimitError as exc:
                        self._handle_rate_limit(
                            exc, f"{base_origin}/collections/all.atom", job_name
                        )
                        return products[:max_products]

                if len(discovered_queue) < max_products:
                    try:
                        self._discover_from_collection_pages_isolated(
                            normalized_input_url,
                            base_origin,
                            landing_html,
                            max_products,
                            discovered_norm_urls,
                            discovered_queue,
                            use_browser=use_browser,
                        )
                    except RateLimitError as exc:
                        self._handle_rate_limit(
                            exc, exc.url or normalized_input_url, job_name
                        )
                        return products[:max_products]

                self.last_stats["discovered"] = len(discovered_norm_urls)
                if job_name and discovered_queue:
                    self.progress_manager.save_discovered_urls(
                        job_name, discovered_queue
                    )

                # Strategy 4: Per-product extraction (isolated from JSON 429 via skip_json_endpoints)
                for prod_url in discovered_queue:
                    if len(products) >= max_products:
                        break
                    norm_u = self.normalize_url(prod_url)
                    if not norm_u or norm_u in completed_norm_urls:
                        self.last_stats["skipped"] += 1
                        continue

                    try:
                        prod, hit_json_429 = self._extract_single_product_url(
                            norm_u,
                            base_origin,
                            store_currency=store_currency,
                            skip_json_endpoints=json_endpoints_rate_limited or self._json_probes_dead,
                            use_browser=use_browser,
                        )
                        if hit_json_429:
                            json_endpoints_rate_limited = True
                        if prod:
                            if self._save_extracted_product(
                                prod, job_name, products, completed_norm_urls
                            ):
                                if progress_callback:
                                    progress_callback(
                                        len(products),
                                        max_products,
                                        f"Extracted {len(products)}/{max_products}: {prod.get('product_name') or norm_u}",
                                    )
                        else:
                            self.last_stats["skipped"] += 1
                    except RateLimitError as exc:
                        self._handle_rate_limit(exc, norm_u, job_name)
                        return products[:max_products]
                    except AccessRestrictedError as exc:
                        self.last_stats["access_restricted"] = True
                        self.last_stats["failed"] += 1
                        self.last_stats["failed_urls"][norm_u] = str(exc)
                        if job_name:
                            self.progress_manager.mark_failed(
                                job_name, norm_u, str(exc)
                            )
                    except ScraperRequestError as exc:
                        self.last_stats["failed"] += 1
                        self.last_stats["failed_urls"][norm_u] = str(exc)
                        if job_name:
                            self.progress_manager.mark_failed(
                                job_name, norm_u, str(exc)
                            )
                    except Exception as exc:
                        self.last_stats["failed"] += 1
                        self.last_stats["failed_urls"][norm_u] = str(exc)
                        logger.warning(
                            "Failed parsing Shopify product %s: %s", norm_u, exc
                        )
                        if job_name:
                            self.progress_manager.mark_failed(
                                job_name, norm_u, str(exc)
                            )

        except RateLimitError as exc:
            self._handle_rate_limit(
                exc, exc.url or normalized_input_url, job_name
            )
            return products[:max_products]

        self.last_stats["extracted"] = len(products)
        if json_endpoints_rate_limited and not products:
            self.last_stats["rate_limited"] = True
            self.last_stats["status"] = "rate_limited"
        elif not products and self.last_stats["access_restricted"]:
            self.last_stats["status"] = "restricted"
        elif self.last_stats["failed"] > 0 or self.last_stats["access_restricted"]:
            self.last_stats["status"] = "partial"
        else:
            self.last_stats["status"] = "completed"

        self.last_stats["message"] = (
            f"Discovered {self.last_stats['discovered']}, "
            f"extracted {self.last_stats['extracted']}, "
            f"skipped {self.last_stats['skipped']}, "
            f"failed {self.last_stats['failed']}."
        )
        if job_name:
            self.progress_manager.update_status(
                job_name,
                self.last_stats["status"],
                rate_limited=self.last_stats["rate_limited"],
                stats={
                    "discovered": self.last_stats["discovered"],
                    "extracted": self.last_stats["extracted"],
                    "skipped": self.last_stats["skipped"],
                    "failed": self.last_stats["failed"],
                },
            )
        logger.info("Shopify extraction summary: %s", self.last_stats["message"])
        return products[:max_products]

    def _handle_rate_limit(self, exc, failed_url, job_name):
        self.last_stats["rate_limited"] = True
        self.last_stats["retry_after"] = getattr(exc, "retry_after", None)
        self.last_stats["failed"] += 1
        self.last_stats["failed_urls"][failed_url] = str(exc)
        self.last_stats["status"] = "rate_limited"
        self.last_stats["message"] = (
            f"Stopped safely on store HTTP 429 rate limit at {failed_url}. "
            "Already extracted products were preserved; resume later."
        )
        logger.warning(self.last_stats["message"])
        if job_name:
            self.progress_manager.mark_failed(job_name, failed_url, str(exc))
            self.progress_manager.update_status(
                job_name,
                "rate_limited",
                rate_limited=True,
                retry_after=getattr(exc, "retry_after", None),
            )
