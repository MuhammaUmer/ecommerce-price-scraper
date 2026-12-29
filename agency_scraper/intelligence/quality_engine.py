from typing import Any, Dict, List
from urllib.parse import urlparse

from intelligence.models import DataQualityReport, StoreJobResult


class DataQualityEngine:
    """
    Classifies standardized products into explicit quality statuses and computes
    exact per-store data quality metrics without inventing quality scores.
    """

    VALIDATED = "Validated"
    VALID_WITH_WARNINGS = "Valid with warnings"
    INCOMPLETE = "Incomplete"
    INVALID = "Invalid"
    UNVERIFIED = "Unverified"

    @staticmethod
    def _is_valid_url(url: Any) -> bool:
        if not url or not isinstance(url, str):
            return False
        parsed = urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)

    @classmethod
    def classify_product(cls, prod: Dict[str, Any]) -> Dict[str, Any]:
        warnings: List[str] = []
        errors: List[str] = []

        title = prod.get("title")
        product_url = prod.get("product_url")
        price = prod.get("price")
        currency = prod.get("currency")
        vendor = prod.get("vendor")
        images = prod.get("images") or []
        sku = prod.get("sku")
        variants = prod.get("variants") or []

        if not title:
            errors.append("Missing product title")
        if not product_url:
            errors.append("Missing product URL")
        elif not cls._is_valid_url(product_url):
            errors.append("Invalid product URL")

        if price is not None and price < 0:
            errors.append(f"Invalid negative price ({price})")

        if prod.get("mixed_currencies"):
            warnings.append("Conflicting currencies across variants; price range suppressed")

        if price is None:
            warnings.append("Missing price")
        elif price == 0:
            warnings.append("Zero displayed price ($0.00)")

        if not currency:
            warnings.append("Missing currency code")
        if not vendor:
            warnings.append("Missing vendor/brand")
        if not images:
            warnings.append("Missing product image")
        if not sku:
            warnings.append("Missing SKU")
        if not variants:
            warnings.append("No variant details available")

        # Determine explicit classification
        has_missing_title_or_url = (not title) or (not cls._is_valid_url(product_url))
        has_negative_price = price is not None and price < 0

        if (not title and not product_url) or has_negative_price or (
            product_url and not cls._is_valid_url(product_url)
        ):
            status = cls.INVALID
        elif has_missing_title_or_url:
            status = cls.INCOMPLETE
        elif prod.get("raw_validation_status") == "unverified":
            status = cls.UNVERIFIED
        elif price is None:
            status = cls.INCOMPLETE
        elif warnings:
            status = cls.VALID_WITH_WARNINGS
        else:
            status = cls.VALIDATED

        updated = dict(prod)
        updated["validation_status"] = status
        updated["quality_warnings"] = warnings
        updated["quality_errors"] = errors
        return updated

    @classmethod
    def evaluate_store(
        cls,
        store_result: StoreJobResult,
        unique_products: List[Dict[str, Any]],
        duplicate_events: List[Dict[str, Any]],
    ) -> tuple[List[Dict[str, Any]], DataQualityReport]:
        classified: List[Dict[str, Any]] = []
        issues: List[Dict[str, Any]] = []

        missing_titles = 0
        missing_urls = 0
        missing_prices = 0
        missing_vendors = 0
        missing_images = 0
        missing_skus = 0
        missing_currencies = 0
        with_variants = 0

        validated_records = 0
        warning_records = 0
        incomplete_records = 0
        invalid_records = 0
        unverified_records = 0

        for raw_prod in unique_products:
            prod = cls.classify_product(raw_prod)
            classified.append(prod)

            if not prod.get("title"):
                missing_titles += 1
            if not cls._is_valid_url(prod.get("product_url")):
                missing_urls += 1
            if prod.get("price") is None:
                missing_prices += 1
            if not prod.get("vendor"):
                missing_vendors += 1
            if not (prod.get("images") or []):
                missing_images += 1
            if not prod.get("sku"):
                missing_skus += 1
            if not prod.get("currency"):
                missing_currencies += 1
            if (prod.get("variant_count") or 0) > 0:
                with_variants += 1

            status = prod["validation_status"]
            if status == cls.VALIDATED:
                validated_records += 1
            elif status == cls.VALID_WITH_WARNINGS:
                warning_records += 1
            elif status == cls.INCOMPLETE:
                incomplete_records += 1
            elif status == cls.INVALID:
                invalid_records += 1
            elif status == cls.UNVERIFIED:
                unverified_records += 1

            if prod["quality_errors"] or prod["quality_warnings"]:
                issues.append(
                    {
                        "store_id": store_result.store_id,
                        "store_domain": store_result.store_domain,
                        "store_name": store_result.store_name,
                        "store_role": store_result.store_role,
                        "product_id": prod.get("product_id"),
                        "title": prod.get("title"),
                        "product_url": prod.get("product_url"),
                        "validation_status": status,
                        "errors": "; ".join(prod["quality_errors"]),
                        "warnings": "; ".join(prod["quality_warnings"]),
                    }
                )

        requested_limit = max(0, int(store_result.requested_limit or 0))
        extracted_count = len(store_result.records or [])
        missing_requested = (
            max(0, requested_limit - extracted_count) if requested_limit > 0 else 0
        )
        completion_pct = (
            round(min(100.0, (extracted_count / requested_limit) * 100.0), 2)
            if requested_limit > 0
            else 0.0
        )

        unique_count = len(classified)
        denom = unique_count if unique_count > 0 else 1
        valid_usable = validated_records + warning_records

        def pct(count: int) -> float:
            if unique_count == 0:
                return 0.0
            return round((count / denom) * 100.0, 2)

        report = DataQualityReport(
            store_id=store_result.store_id,
            store_domain=store_result.store_domain,
            store_name=store_result.store_name,
            store_role=store_result.store_role,
            requested_limit=requested_limit,
            products_extracted=extracted_count,
            missing_requested_records=missing_requested,
            extraction_completion_pct=completion_pct,
            unique_products=unique_count,
            duplicates_removed=len(duplicate_events or []),
            missing_titles=missing_titles,
            missing_urls=missing_urls,
            missing_prices=missing_prices,
            missing_vendors=missing_vendors,
            missing_images=missing_images,
            missing_skus=missing_skus,
            missing_currencies=missing_currencies,
            with_variants=with_variants,
            validated_records=validated_records,
            warning_records=warning_records,
            valid_usable_records=valid_usable,
            incomplete_records=incomplete_records,
            invalid_records=invalid_records,
            unverified_records=unverified_records,
            percentages={
                "extraction_completion_pct": completion_pct,
                "usable_valid_pct": pct(valid_usable),
                "missing_titles_pct": pct(missing_titles),
                "missing_urls_pct": pct(missing_urls),
                "missing_prices_pct": pct(missing_prices),
                "missing_vendors_pct": pct(missing_vendors),
                "missing_images_pct": pct(missing_images),
                "missing_skus_pct": pct(missing_skus),
                "missing_currencies_pct": pct(missing_currencies),
                "with_variants_pct": pct(with_variants),
                "validated_pct": pct(validated_records),
                "warning_pct": pct(warning_records),
                "incomplete_pct": pct(incomplete_records),
                "invalid_pct": pct(invalid_records),
            },
            duplicate_events=list(duplicate_events or []),
            issues=issues,
        )
        return classified, report
