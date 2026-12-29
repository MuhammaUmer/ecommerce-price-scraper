import logging
from typing import Any, Dict, List, Tuple

from intelligence.models import StoreJobResult
from intelligence.store_manager import StoreManager

logger = logging.getLogger(__name__)


class DataStandardizer:
    """
    Standardizes already-cleaned records from AgencyScraper.scrape_shopify()
    into the multi-store intelligence data contract while preserving store identity,
    variant-level price ranges, currency safety, and same-store identity rules.
    """

    @staticmethod
    def _safe_float(value):
        if value is None or value == "" or isinstance(value, bool):
            return None
        try:
            num = float(value)
            if num != num:  # NaN
                return None
            return round(num, 2)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _extract_gtin(record, variants):
        for key in ("gtin", "barcode", "gtin13", "gtin12", "gtin14", "ean", "upc"):
            val = record.get(key)
            if val not in (None, ""):
                return str(val).strip()
        for var in variants:
            if isinstance(var, dict):
                b = var.get("barcode") or var.get("gtin")
                if b not in (None, ""):
                    return str(b).strip()
        return None

    @classmethod
    def _sanitize_variants(cls, product_id, variants):
        cleaned_variants = []
        variant_prices = []
        variant_currencies = set()
        seen_variant_keys = set()

        for var in variants or []:
            if not isinstance(var, dict):
                continue
            v_id = var.get("variant_id") or var.get("id")
            v_id_str = str(v_id).strip() if v_id not in (None, "") else None
            sku = var.get("sku")
            sku_str = str(sku).strip() if sku not in (None, "") else None

            # Guard against misplaced product_id in variant SKU when product_id matches verbatim and looks purely numeric
            if (
                sku_str
                and product_id
                and sku_str == str(product_id).strip()
                and sku_str.isdigit()
                and len(sku_str) >= 10
            ):
                sku_str = None

            v_title = var.get("title")
            v_opts = var.get("options") if isinstance(var.get("options"), dict) else {}
            if v_id_str:
                dedupe_key = ("vid", v_id_str)
            else:
                dedupe_key = (
                    "vmeta",
                    sku_str or "",
                    str(v_title or "").strip().lower(),
                    tuple(sorted((str(k), str(val)) for k, val in v_opts.items())),
                )
            if dedupe_key in seen_variant_keys:
                continue
            seen_variant_keys.add(dedupe_key)

            v_price = cls._safe_float(var.get("price"))
            v_cmp = cls._safe_float(var.get("compare_at_price"))
            if v_cmp is not None and (v_cmp <= 0 or (v_price is not None and v_cmp <= v_price)):
                v_cmp = None

            v_curr = var.get("currency")
            if v_curr:
                v_curr = str(v_curr).strip().upper()
                variant_currencies.add(v_curr)

            if v_price is not None and v_price >= 0:
                variant_prices.append(v_price)

            cleaned_variants.append(
                {
                    "variant_id": v_id_str,
                    "title": v_title,
                    "sku": sku_str,
                    "barcode": var.get("barcode") or var.get("gtin"),
                    "price": v_price,
                    "compare_at_price": v_cmp,
                    "currency": v_curr,
                    "available": var.get("available"),
                    "options": v_opts,
                }
            )

        return cleaned_variants, variant_prices, variant_currencies

    @classmethod
    def standardize_product(
        cls, raw: Dict[str, Any], store_result: StoreJobResult
    ) -> Dict[str, Any]:
        product_id = (
            str(raw.get("product_id")).strip()
            if raw.get("product_id") not in (None, "")
            else None
        )
        title = raw.get("product_name") or raw.get("title")
        if title is not None:
            title = str(title).strip() or None

        raw_variants = raw.get("variants") if isinstance(raw.get("variants"), list) else []
        variants, variant_prices, variant_currencies = cls._sanitize_variants(
            product_id, raw_variants
        )

        mixed_currencies = len(variant_currencies) > 1
        base_currency = raw.get("currency")
        if base_currency:
            base_currency = str(base_currency).strip().upper()
        elif len(variant_currencies) == 1:
            base_currency = next(iter(variant_currencies))

        if base_currency and variant_currencies and any(c != base_currency for c in variant_currencies):
            mixed_currencies = True

        price = cls._safe_float(raw.get("price"))
        compare_at_price = cls._safe_float(raw.get("compare_at_price"))

        if mixed_currencies:
            price_min = None
            price_max = None
        elif variant_prices:
            price_min = min(variant_prices)
            price_max = max(variant_prices)
            if price is None:
                price = price_min
        else:
            price_min = cls._safe_float(raw.get("price_min"))
            price_max = cls._safe_float(raw.get("price_max"))
            if price_min is None:
                price_min = price
            if price_max is None:
                price_max = price

        if compare_at_price is not None and (
            compare_at_price <= 0 or (price is not None and compare_at_price <= price)
        ):
            compare_at_price = None
        if compare_at_price is None and not mixed_currencies:
            var_cmps = [v["compare_at_price"] for v in variants if v.get("compare_at_price")]
            if var_cmps:
                candidate_cmp = max(var_cmps)
                if price is None or candidate_cmp > price:
                    compare_at_price = candidate_cmp

        sku = raw.get("sku")
        sku_str = str(sku).strip() if sku not in (None, "") else None
        if (
            sku_str
            and product_id
            and sku_str == product_id
            and sku_str.isdigit()
            and len(sku_str) >= 10
        ):
            sku_str = None
        if not sku_str:
            for v in variants:
                if v.get("sku"):
                    sku_str = v["sku"]
                    break

        gtin = cls._extract_gtin(raw, variants)
        images = raw.get("images") if isinstance(raw.get("images"), list) else []
        tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
        options = raw.get("options") if isinstance(raw.get("options"), list) else []
        vendor = raw.get("vendor") or raw.get("brand")
        vendor = str(vendor).strip() if vendor not in (None, "") else None
        product_type = raw.get("category") or raw.get("product_type")
        product_type = (
            str(product_type).strip() if product_type not in (None, "") else None
        )

        store_domain = store_result.store_domain or StoreManager.extract_domain(
            raw.get("product_url") or store_result.store_url
        )

        return {
            "store_id": store_result.store_id,
            "store_role": store_result.store_role,
            "store_domain": store_domain,
            "store_name": store_result.store_name,
            "product_id": product_id,
            "title": title,
            "product_name": title,
            "handle": raw.get("handle"),
            "product_url": raw.get("product_url"),
            "vendor": vendor,
            "brand": vendor,
            "product_type": product_type,
            "category": product_type,
            "description": raw.get("description"),
            "price": price,
            "compare_at_price": compare_at_price,
            "price_min": price_min,
            "price_max": price_max,
            "currency": None if mixed_currencies else base_currency,
            "mixed_currencies": mixed_currencies,
            "sku": sku_str,
            "gtin": gtin,
            "availability": raw.get("availability"),
            "variants": variants,
            "variant_count": len(variants),
            "images": images,
            "main_image": images[0] if images else None,
            "tags": tags,
            "options": options,
            "platform": raw.get("platform") or "shopify",
            "source": raw.get("source"),
            "source_url": raw.get("source_url"),
            "scraped_at": raw.get("scraped_at"),
            "raw_validation_status": raw.get("validation_status"),
            "raw_validation_errors": raw.get("validation_errors") or [],
        }

    @staticmethod
    def _same_store_identity_key(prod: Dict[str, Any]):
        """
        Reliable same-store identity key:
        1) product_id when present
        2) product_url (normalized lowercase, strip trailing slash)
        3) handle + variant_id/sku
        Never deduplicates solely by title!
        """
        store_id = prod.get("store_id") or ""
        if prod.get("product_id"):
            return ("pid", store_id, str(prod["product_id"]).strip().lower())
        if prod.get("product_url"):
            u = str(prod["product_url"]).strip().lower().rstrip("/")
            return ("url", store_id, u)
        if prod.get("handle"):
            return ("handle", store_id, str(prod["handle"]).strip().lower())
        return (
            "fallback",
            store_id,
            (prod.get("title") or "").strip().lower(),
            (prod.get("sku") or "").strip().lower(),
        )

    @staticmethod
    def _richness_score(prod: Dict[str, Any]) -> int:
        score = 0
        for key in (
            "product_id",
            "title",
            "product_url",
            "vendor",
            "product_type",
            "description",
            "price",
            "currency",
            "sku",
            "gtin",
            "availability",
        ):
            if prod.get(key) not in (None, ""):
                score += 1
        score += min(len(prod.get("variants") or []), 5)
        score += min(len(prod.get("images") or []), 3)
        return score

    @classmethod
    def _merge_variants(cls, existing_vars, incoming_vars):
        merged = list(existing_vars or [])
        seen = {
            (
                (v.get("variant_id") or ""),
                (v.get("sku") or ""),
                (v.get("title") or ""),
            )
            for v in merged
        }
        for v in incoming_vars or []:
            k = (
                (v.get("variant_id") or ""),
                (v.get("sku") or ""),
                (v.get("title") or ""),
            )
            if k not in seen:
                seen.add(k)
                merged.append(v)
        return merged

    @classmethod
    def standardize_store_products(
        cls, store_result: StoreJobResult
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Standardize records for one store and run safe same-store ID/URL deduplication.
        Returns (unique_standardized_products, duplicate_events).
        """
        unique: List[Dict[str, Any]] = []
        key_to_idx: Dict[Any, int] = {}
        duplicate_events: List[Dict[str, Any]] = []

        for raw in store_result.records or []:
            if not isinstance(raw, dict):
                continue
            std = cls.standardize_product(raw, store_result)
            key = cls._same_store_identity_key(std)

            if key not in key_to_idx:
                key_to_idx[key] = len(unique)
                unique.append(std)
            else:
                idx = key_to_idx[key]
                existing = unique[idx]
                merged_variants = cls._merge_variants(
                    existing.get("variants"), std.get("variants")
                )
                if cls._richness_score(std) > cls._richness_score(existing):
                    chosen = std
                    dropped = existing
                else:
                    chosen = existing
                    dropped = std

                chosen["variants"] = merged_variants
                chosen["variant_count"] = len(merged_variants)
                unique[idx] = chosen

                duplicate_events.append(
                    {
                        "store_id": store_result.store_id,
                        "store_domain": store_result.store_domain,
                        "identity_key": str(key),
                        "kept_url": chosen.get("product_url"),
                        "dropped_url": dropped.get("product_url"),
                        "title": chosen.get("title"),
                    }
                )
                logger.info(
                    "Same-store duplicate merged in %s: %s",
                    store_result.store_domain,
                    chosen.get("title") or chosen.get("product_url"),
                )

        # 2026-12-10: duplicate-title listings within one store (e.g. Topicals
        # shade listings "Faded Under Eye Masks" x4, same price/vendor,
        # different handles/SKUs) inflated gap counts. Collapse only when
        # normalised title + vendor + price + currency all match — never on
        # title alone, so different-price sizes stay separate.
        deduped: List[Dict[str, Any]] = []
        title_key_to_idx: Dict[Any, int] = {}
        for prod in unique:
            title_norm = " ".join((prod.get("title") or "").strip().lower().split())
            price = prod.get("price")
            if title_norm and isinstance(price, (int, float)) and price > 0:
                tkey = (title_norm, (prod.get("vendor") or "").strip().lower(),
                        round(float(price), 2), (prod.get("currency") or "").upper())
            else:
                tkey = None
            if tkey is None or tkey not in title_key_to_idx:
                if tkey is not None:
                    title_key_to_idx[tkey] = len(deduped)
                deduped.append(prod)
                continue
            idx = title_key_to_idx[tkey]
            existing = deduped[idx]
            merged_variants = cls._merge_variants(existing.get("variants"), prod.get("variants"))
            # Prefer in-stock, then richer record.
            def _rank(x):
                return (1 if (x.get("availability") or "") == "in_stock" else 0,
                        cls._richness_score(x))
            chosen, dropped = (prod, existing) if _rank(prod) > _rank(existing) else (existing, prod)
            chosen["variants"] = merged_variants
            chosen["variant_count"] = len(merged_variants)
            chosen.setdefault("duplicate_listing_urls", [])
            if dropped.get("product_url"):
                chosen["duplicate_listing_urls"].append(dropped["product_url"])
            deduped[idx] = chosen
            duplicate_events.append({
                "store_id": store_result.store_id,
                "store_domain": store_result.store_domain,
                "identity_key": f"duplicate_title:{tkey}",
                "kept_url": chosen.get("product_url"),
                "dropped_url": dropped.get("product_url"),
                "title": chosen.get("title"),
                "reason": "duplicate_title_same_price_vendor",
            })
        return deduped, duplicate_events
