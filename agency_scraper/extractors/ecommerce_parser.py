import json
import logging
import re

from bs4 import BeautifulSoup

from extractors.base_extractor import BaseExtractor
from extractors.ecommerce_normalizer import EcommerceNormalizer

logger = logging.getLogger(__name__)


class EcommerceParser:
    """Extracts product data from JSON-LD, OpenGraph, embedded JSON, DOM, and custom CSS selectors."""

    @staticmethod
    def _iter_json_ld_objects(data):
        if isinstance(data, list):
            for item in data:
                yield from EcommerceParser._iter_json_ld_objects(item)
        elif isinstance(data, dict):
            if "@graph" in data and isinstance(data["@graph"], list):
                for item in data["@graph"]:
                    yield from EcommerceParser._iter_json_ld_objects(item)
            else:
                yield data

    @classmethod
    def extract_json_ld_products(cls, soup, page_url=None):
        products = []
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            raw_text = script.string or script.get_text()
            if not raw_text or not raw_text.strip():
                continue
            try:
                parsed = json.loads(raw_text)
            except ValueError:
                continue

            for obj in cls._iter_json_ld_objects(parsed):
                obj_type = obj.get("@type")
                types = (
                    [t.lower() for t in obj_type]
                    if isinstance(obj_type, list)
                    else ([str(obj_type).lower()] if obj_type else [])
                )
                if "product" not in types and "productgroup" not in types:
                    continue

                offers = obj.get("offers")
                if isinstance(offers, dict):
                    offer_list = [offers]
                elif isinstance(offers, list):
                    offer_list = [o for o in offers if isinstance(o, dict)]
                else:
                    offer_list = []

                variants = []
                prices = []
                currency = None
                availability = None

                for idx, offer in enumerate(offer_list):
                    o_price = offer.get("price") or offer.get("lowPrice")
                    o_high = offer.get("highPrice")
                    if o_price is not None:
                        prices.append(o_price)
                    if o_high is not None:
                        prices.append(o_high)
                    if not currency and offer.get("priceCurrency"):
                        currency = offer.get("priceCurrency")
                    if not availability and offer.get("availability"):
                        availability = offer.get("availability")
                    variants.append(
                        {
                            "variant_id": offer.get("sku") or f"offer_{idx + 1}",
                            "title": offer.get("name") or obj.get("name"),
                            "sku": offer.get("sku") or obj.get("sku"),
                            "barcode": offer.get("gtin13")
                            or offer.get("gtin12")
                            or offer.get("gtin14")
                            or offer.get("gtin")
                            or obj.get("gtin13")
                            or obj.get("gtin12")
                            or obj.get("gtin14")
                            or obj.get("gtin"),
                            "price": o_price,
                            "compare_at_price": None,
                            "currency": offer.get("priceCurrency"),
                            "available": (
                                "instock" in str(offer.get("availability", "")).lower()
                                if offer.get("availability")
                                else None
                            ),
                            "options": {},
                        }
                    )

                brand = obj.get("brand")
                if isinstance(brand, dict):
                    brand = brand.get("name")

                images = obj.get("image") or []
                if isinstance(images, (str, dict)):
                    images = [images]

                products.append(
                    {
                        "product_id": obj.get("productID") or obj.get("sku"),
                        "product_name": obj.get("name"),
                        "product_url": obj.get("url") or page_url,
                        "brand": brand,
                        "category": obj.get("category"),
                        "description": obj.get("description"),
                        "price": prices[0] if prices else None,
                        "currency": currency,
                        "sku": obj.get("sku") or obj.get("mpn"),
                        "gtin": (
                            obj.get("gtin13")
                            or obj.get("gtin12")
                            or obj.get("gtin14")
                            or obj.get("gtin")
                        ),
                        "availability": availability,
                        "variants": variants if len(variants) > 1 else [],
                        "images": images,
                        "source": "json_ld",
                        "source_url": page_url,
                    }
                )
        return products

    @staticmethod
    def extract_opengraph_product(soup, page_url=None):
        def meta_val(prop):
            tag = soup.find("meta", attrs={"property": prop}) or soup.find(
                "meta", attrs={"name": prop}
            )
            return tag.get("content").strip() if tag and tag.get("content") else None

        title = meta_val("og:title") or meta_val("twitter:title")
        price = (
            meta_val("product:price:amount")
            or meta_val("og:price:amount")
            or meta_val("twitter:data1")
        )
        currency = meta_val("product:price:currency") or meta_val(
            "og:price:currency"
        )
        image = meta_val("og:image") or meta_val("og:image:secure_url")
        description = meta_val("og:description") or meta_val("description")
        url = meta_val("og:url") or page_url
        brand = meta_val("product:brand") or meta_val("og:site_name")
        availability = meta_val("product:availability") or meta_val("availability")

        if not title:
            return None

        return {
            "product_name": title,
            "product_url": url,
            "brand": brand,
            "description": description,
            "price": price,
            "currency": currency,
            "availability": availability,
            "images": [image] if image else [],
            "source": "opengraph",
            "source_url": page_url,
        }

    @staticmethod
    def extract_shopify_embedded_json(soup, page_url=None):
        """Extract embedded Shopify product JSON from script tags (application/json or ShopifyAnalytics)."""
        for script in soup.find_all("script"):
            script_type = (script.get("type") or "").lower()
            script_id = (script.get("id") or "").lower()
            raw = script.string or script.get_text() or ""

            if script_type == "application/json" and (
                "product" in script_id or "productjson" in script_id or script.has_attr("data-product-json")
            ):
                try:
                    data = json.loads(raw)
                    if isinstance(data, dict) and (data.get("title") or data.get("variants")):
                        # Shopify ProductJson liquid tags often encode variant prices in cents (ints)
                        variants = data.get("variants") or []
                        is_cents = bool(
                            variants
                            and isinstance(variants[0], dict)
                            and isinstance(variants[0].get("price"), int)
                        )
                        return data, is_cents
                except ValueError:
                    pass

            if "ShopifyAnalytics.meta" in raw and '"product"' in raw:
                match = re.search(
                    r"var\s+meta\s*=\s*(\{.*?\});", raw, re.DOTALL
                )
                if match:
                    try:
                        meta_obj = json.loads(match.group(1))
                        prod = meta_obj.get("product")
                        if isinstance(prod, dict):
                            variants = prod.get("variants") or []
                            first_var = variants[0] if variants else {}
                            return (
                                {
                                    "id": prod.get("id"),
                                    "title": first_var.get("name")
                                    or prod.get("type"),
                                    "vendor": prod.get("vendor"),
                                    "product_type": prod.get("type"),
                                    "variants": variants,
                                },
                                True,
                            )
                    except ValueError:
                        pass
        return None, False

    @staticmethod
    def extract_dom_product(soup, page_url=None):
        """Fallback DOM product extraction using common semantic selectors."""
        title_el = (
            soup.select_one('[itemprop="name"]')
            or soup.select_one("h1.product_title")
            or soup.select_one("h1.product-title")
            or soup.select_one("h1.productView-title")
            or soup.select_one("h1.page-title")
            or soup.select_one("h1")
        )
        if not title_el:
            return None
        title = title_el.get_text(" ", strip=True)
        if not title:
            return None

        price_el = (
            soup.select_one('[itemprop="price"]')
            or soup.select_one(".price ins .amount")
            or soup.select_one(".price .amount")
            or soup.select_one(".product-price")
            or soup.select_one(".price--withoutTax")
            or soup.select_one(".price")
        )
        price_text = None
        if price_el:
            price_text = price_el.get("content") or price_el.get_text(" ", strip=True)

        desc_el = (
            soup.select_one('[itemprop="description"]')
            or soup.select_one(".woocommerce-product-details__short-description")
            or soup.select_one(".product-description")
            or soup.select_one("#description")
        )
        description = desc_el.get_text(" ", strip=True) if desc_el else None

        sku_el = soup.select_one('[itemprop="sku"]') or soup.select_one(".sku")
        sku = sku_el.get_text(" ", strip=True) if sku_el else None

        images = []
        for img in soup.select(
            ".product img, .woocommerce-product-gallery img, .productView-images img, [itemprop='image']"
        ):
            src = img.get("src") or img.get("data-src") or img.get("content")
            if src:
                images.append(src)

        return {
            "product_name": title,
            "product_url": page_url,
            "description": description,
            "price": price_text,
            "sku": sku,
            "images": images,
            "source": "html_dom",
            "source_url": page_url,
        }

    @classmethod
    def extract_custom_selectors(cls, html, selectors, page_url=None, platform="generic"):
        """Extract multiple products using either flat or nested CSS selector dicts."""
        soup = BeautifulSoup(html or "", "html.parser")
        container_sel = (selectors or {}).get("product_container", "").strip()
        if not container_sel:
            return []

        containers = soup.select(container_sel)
        if not containers:
            return []

        # Support both nested {"fields": {...}} and flat {"product_name": ".title", ...}
        if isinstance(selectors.get("fields"), dict):
            field_map = selectors["fields"]
        else:
            field_map = {
                k: v
                for k, v in selectors.items()
                if k != "product_container" and v
            }

        results = []
        for container in containers:
            raw = {"source": "custom_selectors", "source_url": page_url}
            for field_name, field_cfg in field_map.items():
                val = BaseExtractor.extract_selector_value(
                    container, field_cfg, base_url=page_url, field_name=field_name
                )
                if field_name == "image":
                    raw["images"] = [val] if val else []
                elif field_name == "title":
                    raw["title"] = val
                    raw.setdefault("product_name", val)
                else:
                    raw[field_name] = val

            if not raw.get("product_url"):
                link = container.select_one("a[href]")
                if link and link.get("href"):
                    raw["product_url"] = BaseExtractor.normalize_url(
                        link.get("href"), base_url=page_url
                    )

            norm = EcommerceNormalizer.normalize_product(
                raw,
                platform=platform,
                source="custom_selectors",
                source_url=page_url,
                base_url=BaseExtractor.get_base_origin(page_url),
            )
            if norm and (norm.get("product_name") or norm.get("product_url")):
                results.append(norm)

        return results

    @classmethod
    def parse_embedded_json_product(cls, soup, page_url, platform="shopify"):
        base_origin = BaseExtractor.get_base_origin(page_url)
        embedded, is_cents = cls.extract_shopify_embedded_json(
            soup, page_url=page_url
        )
        if not embedded:
            return None
        embedded.setdefault("product_url", page_url)
        return EcommerceNormalizer.normalize_product(
            embedded,
            platform=platform,
            source="embedded_product_json",
            source_url=page_url,
            base_url=base_origin,
            is_cents=is_cents,
        )

    @classmethod
    def parse_json_ld_product(cls, soup, page_url, platform="generic"):
        base_origin = BaseExtractor.get_base_origin(page_url)
        json_ld_items = cls.extract_json_ld_products(soup, page_url=page_url)
        if not json_ld_items:
            return None
        return EcommerceNormalizer.normalize_product(
            json_ld_items[0],
            platform=platform,
            source="json_ld",
            source_url=page_url,
            base_url=base_origin,
        )

    @classmethod
    def parse_opengraph_product(cls, soup, page_url, platform="generic"):
        base_origin = BaseExtractor.get_base_origin(page_url)
        og = cls.extract_opengraph_product(soup, page_url=page_url)
        if not og:
            return None
        return EcommerceNormalizer.normalize_product(
            og,
            platform=platform,
            source="opengraph",
            source_url=page_url,
            base_url=base_origin,
        )

    @classmethod
    def parse_html_dom_product(cls, soup, page_url, platform="generic"):
        base_origin = BaseExtractor.get_base_origin(page_url)
        dom = cls.extract_dom_product(soup, page_url=page_url)
        if not dom:
            return None
        return EcommerceNormalizer.normalize_product(
            dom,
            platform=platform,
            source="product_html",
            source_url=page_url,
            base_url=base_origin,
        )

    @classmethod
    def _merge_missing_fields(cls, primary, secondary):
        if not primary:
            return secondary
        if not secondary:
            return primary
        merged = dict(primary)
        scalar_fields = (
            "product_id",
            "product_name",
            "handle",
            "brand",
            "vendor",
            "category",
            "description",
            "price",
            "compare_at_price",
            "price_min",
            "price_max",
            "currency",
            "sku",
            "availability",
        )
        for field in scalar_fields:
            if merged.get(field) in (None, "") and secondary.get(field) not in (None, ""):
                merged[field] = secondary[field]
        for list_field in ("images", "tags", "variants", "options"):
            if not merged.get(list_field) and secondary.get(list_field):
                merged[list_field] = secondary[list_field]
                if list_field == "variants":
                    merged["variant_count"] = len(secondary["variants"])
        return merged

    @classmethod
    def parse_product_page(cls, html, page_url, platform="generic"):
        soup = BeautifulSoup(html or "", "html.parser")

        strategies = []
        embedded = None
        if platform == "shopify":
            embedded = cls.parse_embedded_json_product(
                soup, page_url, platform="shopify"
            )

        json_ld = cls.parse_json_ld_product(soup, page_url, platform=platform)
        og = cls.parse_opengraph_product(soup, page_url, platform=platform)
        dom = cls.parse_html_dom_product(soup, page_url, platform=platform)

        # Full ProductJson script (has description/images) takes priority;
        # partial ShopifyAnalytics.meta (no description/images) enriches JSON-LD/OG instead of overriding product_name.
        if embedded and (embedded.get("description") or embedded.get("images")):
            strategies.append(embedded)
            for s in (json_ld, og, dom):
                if s:
                    strategies.append(s)
        else:
            for s in (json_ld, og, dom, embedded):
                if s:
                    strategies.append(s)

        if not strategies:
            return None

        result = strategies[0]
        for fallback in strategies[1:]:
            result = cls._merge_missing_fields(result, fallback)

        if not result.get("product_name"):
            return None
        return result

