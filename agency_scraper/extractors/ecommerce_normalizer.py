from datetime import datetime, timezone
import re
from urllib.parse import urljoin

from extractors.base_extractor import BaseExtractor
from processors.cleaner import DataCleaner

ISO_CURRENCIES = {
    "USD",
    "EUR",
    "GBP",
    "CAD",
    "AUD",
    "NZD",
    "JPY",
    "CHF",
    "SEK",
    "NOK",
    "DKK",
    "INR",
    "SGD",
    "HKD",
    "MXN",
    "BRL",
}


class EcommerceNormalizer:
    """Normalizes platform-specific product payloads into a unified agency schema."""

    SCHEMA_FIELDS = [
        "product_id",
        "product_name",
        "product_url",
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
        "variants",
        "variant_count",
        "images",
        "tags",
        "options",
        "platform",
        "source",
        "source_url",
        "scraped_at",
    ]

    @staticmethod
    def parse_price(value, is_cents=False, minor_unit=2):
        if value is None or value == "" or isinstance(value, bool):
            return None

        if isinstance(value, int):
            if is_cents:
                return round(value / (10 ** minor_unit), 2)
            return round(float(value), 2)

        if isinstance(value, float):
            if is_cents and value.is_integer():
                return round(value / (10 ** minor_unit), 2)
            return round(value, 2)

        raw = str(value).strip()
        if not raw:
            return None

        if is_cents and re.fullmatch(r"-?\d+", raw):
            return round(int(raw) / (10 ** minor_unit), 2)

        return DataCleaner.clean_price(raw)

    @staticmethod
    def detect_currency(raw_currency=None, text=None):
        """Return explicit ISO currency code only; never invent missing currency values."""
        if raw_currency:
            code = str(raw_currency).strip().upper()
            if re.fullmatch(r"[A-Z]{3}", code):
                return code

        if text:
            raw_text = str(text).upper()
            for code in ISO_CURRENCIES:
                if re.search(rf"\b{code}\b", raw_text):
                    return code
            if "€" in raw_text:
                return "EUR"
            if "£" in raw_text:
                return "GBP"
            if "¥" in raw_text:
                return "JPY"
        return None

    @staticmethod
    def normalize_availability(value):
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            return "in_stock" if value else "out_of_stock"
        text = str(value).strip().lower()
        if any(
            k in text
            for k in (
                "instock",
                "in_stock",
                "in stock",
                "available",
                "true",
                "preorder",
            )
        ):
            if "out" in text or "unavailable" in text or "false" in text:
                return "out_of_stock"
            return "in_stock"
        if any(
            k in text
            for k in ("outofstock", "out_of_stock", "out of stock", "sold out", "false", "unavailable")
        ):
            return "out_of_stock"
        return text

    @staticmethod
    def normalize_images(images, base_url=None):
        if not images:
            return []
        if isinstance(images, str):
            images = [images]

        result = []
        seen = set()
        for img in images:
            url = None
            if isinstance(img, dict):
                url = img.get("src") or img.get("url") or img.get("contentUrl")
            elif isinstance(img, str):
                url = img
            if url:
                norm = BaseExtractor.normalize_url(
                    url, base_url=base_url, strip_tracking=False
                )
                if norm and norm not in seen:
                    seen.add(norm)
                    result.append(norm)
        return result

    @staticmethod
    def normalize_tags(tags):
        if not tags:
            return []
        if isinstance(tags, str):
            items = [t.strip() for t in tags.split(",") if t.strip()]
        elif isinstance(tags, list):
            items = [str(t).strip() for t in tags if str(t).strip()]
        else:
            return []
        deduped = []
        seen = set()
        for item in items:
            low = item.lower()
            if low not in seen:
                seen.add(low)
                deduped.append(item)
        return deduped

    @classmethod
    def normalize_variant(cls, variant, is_cents=False, option_names=None):
        if not isinstance(variant, dict):
            return None

        price = cls.parse_price(variant.get("price"), is_cents=is_cents)
        compare_at = cls.parse_price(
            variant.get("compare_at_price"), is_cents=is_cents
        )

        options = variant.get("options")
        if not options:
            opt_dict = {}
            for idx, key in enumerate(("option1", "option2", "option3")):
                val = variant.get(key)
                if val not in (None, ""):
                    label = (
                        option_names[idx]
                        if option_names and idx < len(option_names)
                        else key
                    )
                    opt_dict[label] = str(val).strip()
            options = opt_dict if opt_dict else {}

        available = variant.get("available")
        if available is None and "inventory_quantity" in variant:
            try:
                available = int(variant["inventory_quantity"]) > 0
            except (TypeError, ValueError):
                available = None

        barcode = DataCleaner.clean_html_text(
            variant.get("barcode")
            or variant.get("gtin")
            or variant.get("gtin13")
            or variant.get("gtin12")
            or variant.get("gtin14")
            or variant.get("ean")
            or variant.get("upc")
        )
        var_currency = cls.detect_currency(raw_currency=variant.get("currency"))

        out = {
            "variant_id": (
                str(variant["id"])
                if variant.get("id") is not None
                else (
                    str(variant["variant_id"])
                    if variant.get("variant_id") is not None
                    else None
                )
            ),
            "title": DataCleaner.clean_html_text(variant.get("title")),
            "sku": DataCleaner.clean_html_text(variant.get("sku")),
            "barcode": barcode,
            "price": price,
            "compare_at_price": compare_at,
            "available": available,
            "options": options,
        }
        if var_currency:
            out["currency"] = var_currency
        return out

    @classmethod
    def normalize_product(
        cls,
        raw,
        platform="generic",
        source=None,
        source_url=None,
        base_url=None,
        is_cents=False,
    ):
        if not isinstance(raw, dict):
            return None

        product_url = raw.get("product_url") or raw.get("url")
        if not product_url and raw.get("handle") and base_url:
            product_url = urljoin(
                base_url.rstrip("/") + "/", f"products/{raw['handle']}"
            )
        if product_url:
            product_url = BaseExtractor.normalize_url(
                product_url, base_url=base_url
            )

        option_names = []
        raw_options = raw.get("options") or []
        normalized_options = []
        if isinstance(raw_options, list):
            for opt in raw_options:
                if isinstance(opt, dict):
                    name = opt.get("name")
                    if name:
                        option_names.append(str(name).strip())
                    normalized_options.append(
                        {
                            "name": DataCleaner.clean_html_text(name),
                            "values": opt.get("values") or [],
                        }
                    )
                elif isinstance(opt, str):
                    option_names.append(opt.strip())
                    normalized_options.append({"name": opt.strip(), "values": []})

        raw_variants = raw.get("variants") or []
        variants = []
        for var in raw_variants:
            norm_var = cls.normalize_variant(
                var, is_cents=is_cents, option_names=option_names
            )
            if norm_var is not None:
                variants.append(norm_var)

        variant_currencies = {
            v.get("currency") for v in variants if v.get("currency")
        }
        mixed_variant_currencies = len(variant_currencies) > 1

        variant_prices = [
            v["price"]
            for v in variants
            if v.get("price") is not None and v["price"] >= 0
        ]
        variant_compare_prices = [
            v["compare_at_price"]
            for v in variants
            if v.get("compare_at_price") is not None and v["compare_at_price"] >= 0
        ]

        price = cls.parse_price(raw.get("price"), is_cents=is_cents)
        if price is None and variant_prices and not mixed_variant_currencies:
            price = min(variant_prices)

        compare_at_price = cls.parse_price(
            raw.get("compare_at_price"), is_cents=is_cents
        )
        if (
            compare_at_price is None
            and variant_compare_prices
            and not mixed_variant_currencies
        ):
            compare_at_price = max(variant_compare_prices)

        if mixed_variant_currencies:
            price_min = None
            price_max = None
        elif variant_prices:
            price_min = min(variant_prices)
            price_max = max(variant_prices)
        else:
            price_min = cls.parse_price(raw.get("price_min"), is_cents=is_cents)
            if price_min is None:
                price_min = price
            price_max = cls.parse_price(raw.get("price_max"), is_cents=is_cents)
            if price_max is None:
                price_max = price

        sku = DataCleaner.clean_html_text(raw.get("sku"))
        if not sku:
            for v in variants:
                if v.get("sku"):
                    sku = v["sku"]
                    break

        gtin = DataCleaner.clean_html_text(
            raw.get("gtin")
            or raw.get("barcode")
            or raw.get("gtin13")
            or raw.get("gtin12")
            or raw.get("gtin14")
            or raw.get("ean")
            or raw.get("upc")
        )
        if not gtin:
            for v in variants:
                if v.get("barcode"):
                    gtin = v["barcode"]
                    break

        availability = cls.normalize_availability(raw.get("availability"))
        if availability is None and variants:
            avail_flags = [
                v.get("available")
                for v in variants
                if v.get("available") is not None
            ]
            if avail_flags:
                availability = "in_stock" if any(avail_flags) else "out_of_stock"

        images = cls.normalize_images(
            raw.get("images") or ([] if not raw.get("image") else [raw.get("image")]),
            base_url=base_url,
        )

        description = DataCleaner.clean_html_text(
            raw.get("description") or raw.get("body_html")
        )

        product_name = DataCleaner.clean_html_text(
            raw.get("product_name") or raw.get("title") or raw.get("name")
        )

        handle = raw.get("handle")
        if not handle and product_url and "/products/" in product_url:
            handle = product_url.split("/products/")[-1].split("?")[0].strip("/")

        product_id = raw.get("product_id") or raw.get("id")
        if product_id is not None:
            product_id = str(product_id)

        currency = cls.detect_currency(
            raw_currency=raw.get("currency"),
            text=str(raw.get("price")) if raw.get("price") is not None else None,
        )
        if not currency and len(variant_currencies) == 1:
            currency = next(iter(variant_currencies))

        result = {
            "product_id": product_id,
            "product_name": product_name,
            "product_url": product_url,
            "handle": DataCleaner.clean_html_text(handle),
            "brand": DataCleaner.clean_html_text(
                raw.get("brand") or raw.get("vendor")
            ),
            "vendor": DataCleaner.clean_html_text(
                raw.get("vendor") or raw.get("brand")
            ),
            "category": DataCleaner.clean_html_text(
                raw.get("category") or raw.get("product_type")
            ),
            "description": description,
            "price": price,
            "compare_at_price": compare_at_price,
            "price_min": price_min,
            "price_max": price_max,
            "currency": currency,
            "sku": sku,
            "availability": availability,
            "variants": variants,
            "variant_count": len(variants),
            "images": images,
            "tags": cls.normalize_tags(raw.get("tags")),
            "options": normalized_options,
            "platform": platform or raw.get("platform") or "generic",
            "source": source or raw.get("source"),
            "source_url": BaseExtractor.normalize_url(
                source_url or raw.get("source_url") or product_url,
                base_url=base_url,
            ),
            "scraped_at": raw.get("scraped_at")
            or datetime.now(timezone.utc).isoformat(),
        }
        if gtin:
            result["gtin"] = gtin
        return result
