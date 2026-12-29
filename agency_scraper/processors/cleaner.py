from html import unescape
import logging
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)


class DataCleaner:
    """Cleans and standardizes extracted product and business records without dropping meaningful data."""

    HTML_TAG_PATTERN = re.compile(r"<[a-zA-Z][^>]*>")
    PRICE_FIELDS = {"price", "compare_at_price", "price_min", "price_max"}
    URL_FIELDS = {"product_url", "source_url", "website", "business_url", "url", "image"}

    @classmethod
    def clean_html_text(cls, value):
        if value is None:
            return None
        text = str(value)
        if cls.HTML_TAG_PATTERN.search(text):
            soup = BeautifulSoup(text, "html.parser")
            text = soup.get_text(" ", strip=True)
        text = unescape(text)
        text = re.sub(r"\s+", " ", text).strip()
        return text if text else None

    @staticmethod
    def clean_price(value):
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return round(float(value), 2)

        raw = str(value).strip()
        if not raw:
            return None

        cleaned = re.sub(r"[^\d.,\-]", "", raw)
        if not cleaned:
            return None

        # Handle comma as decimal separator when no dot exists and trailing 1-2 digits follow comma
        if "," in cleaned and "." not in cleaned:
            parts = cleaned.split(",")
            if len(parts) == 2 and len(parts[1]) in (1, 2):
                cleaned = f"{parts[0]}.{parts[1]}"
            else:
                cleaned = cleaned.replace(",", "")
        elif "," in cleaned and "." in cleaned:
            cleaned = cleaned.replace(",", "")

        try:
            return round(float(cleaned), 2)
        except ValueError:
            return None

    @staticmethod
    def clean_url(value):
        if value is None:
            return None
        raw = str(value).strip()
        if not raw:
            return None
        parsed = urlparse(raw)
        if parsed.scheme and parsed.netloc:
            return raw
        return raw

    @classmethod
    def _clean_list(cls, items):
        cleaned_items = []
        for item in items:
            if isinstance(item, dict):
                cleaned_items.append(cls.clean_record(item))
            elif isinstance(item, str):
                text = cls.clean_html_text(item)
                if text is not None:
                    cleaned_items.append(text)
            elif item is not None:
                cleaned_items.append(item)
        return cleaned_items

    @classmethod
    def clean_record(cls, record):
        if not isinstance(record, dict):
            return {}

        cleaned = {}
        for key, value in record.items():
            if key in cls.PRICE_FIELDS:
                cleaned[key] = cls.clean_price(value)
            elif key in cls.URL_FIELDS:
                cleaned[key] = cls.clean_url(value)
            elif isinstance(value, str):
                cleaned[key] = cls.clean_html_text(value)
            elif isinstance(value, list):
                cleaned[key] = cls._clean_list(value)
            elif isinstance(value, dict):
                cleaned[key] = cls.clean_record(value)
            else:
                cleaned[key] = value

        # Maintain compatibility between "title" and "product_name"
        if not cleaned.get("product_name") and cleaned.get("title"):
            cleaned["product_name"] = cleaned["title"]

        return cleaned

    def clean_records(self, records):
        if not records:
            return []
        return [self.clean_record(r) for r in records if isinstance(r, dict)]
