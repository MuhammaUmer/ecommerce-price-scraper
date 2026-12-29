import logging
from urllib.parse import urlparse, urlunparse

logger = logging.getLogger(__name__)


class DataDeduplicator:
    """Removes duplicate product or business records while keeping the richest record."""

    @staticmethod
    def _normalize_url_key(url):
        if not url:
            return ""
        raw = str(url).strip()
        try:
            parsed = urlparse(raw)
            if parsed.netloc:
                return urlunparse(
                    (
                        parsed.scheme.lower(),
                        parsed.netloc.lower(),
                        parsed.path.rstrip("/") or "/",
                        "",
                        parsed.query,
                        "",
                    )
                )
        except Exception:
            pass
        return raw.lower()

    @staticmethod
    def _record_richness(record):
        score = 0
        for val in record.values():
            if val not in (None, "", [], {}):
                score += 1
        return score

    @classmethod
    def _build_key(cls, record, unique_fields=None):
        if unique_fields:
            parts = []
            for field in unique_fields:
                val = record.get(field)
                if val not in (None, ""):
                    if "url" in field or field == "website":
                        parts.append(cls._normalize_url_key(val))
                    else:
                        parts.append(str(val).strip().lower())
            if parts and len(parts) == len(unique_fields):
                return ("fields", tuple(parts))

        # Product fallback keys
        if record.get("product_url"):
            return ("product_url", cls._normalize_url_key(record["product_url"]))
        if record.get("product_id"):
            return ("product_id", str(record["product_id"]).strip().lower())
        if record.get("product_name"):
            return (
                "product_name_sku",
                str(record.get("product_name", "")).strip().lower(),
                str(record.get("sku") or "").strip().lower(),
            )

        # Business fallback keys
        if record.get("business_url"):
            return ("business_url", cls._normalize_url_key(record["business_url"]))
        if record.get("name") or record.get("website") or record.get("email") or record.get("phone"):
            return (
                "business",
                str(record.get("name") or "").strip().lower(),
                cls._normalize_url_key(record.get("website") or ""),
                str(record.get("email") or "").strip().lower(),
                str(record.get("phone") or "").strip().lower(),
                str(record.get("address") or "").strip().lower(),
            )

        return ("raw", tuple(sorted((k, str(v)) for k, v in record.items())))

    def remove_duplicates(self, records, unique_fields=None):
        if not records:
            return []

        deduped = []
        key_to_index = {}

        for record in records:
            if not isinstance(record, dict):
                continue
            key = self._build_key(record, unique_fields=unique_fields)
            if key not in key_to_index:
                key_to_index[key] = len(deduped)
                deduped.append(record)
            else:
                idx = key_to_index[key]
                if self._record_richness(record) > self._record_richness(deduped[idx]):
                    deduped[idx] = record

        return deduped
