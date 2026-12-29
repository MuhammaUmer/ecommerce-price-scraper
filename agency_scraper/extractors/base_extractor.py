import logging
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)


class BaseExtractor:
    """Shared base class for all scrapers with URL normalization, selector parsing, and stats."""

    TRACKING_PARAMS = {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "srsltid",
        "mc_cid",
        "mc_eid",
    }

    URL_HINT_FIELDS = {
        "product_url",
        "url",
        "website",
        "business_url",
        "source_url",
        "image",
        "image_url",
    }

    URL_ATTRIBUTES = {"href", "src", "data-src", "data-href", "data-url"}

    def __init__(self, engine):
        self.engine = engine
        self.last_stats = self._new_stats()

    @staticmethod
    def _new_stats():
        return {
            "discovered": 0,
            "extracted": 0,
            "skipped": 0,
            "failed": 0,
            "rate_limited": False,
            "access_restricted": False,
            "retry_after": None,
            "status": "idle",
            "message": "",
            "failed_urls": {},
            "platform": None,
        }

    def reset_stats(self):
        self.last_stats = self._new_stats()

    @classmethod
    def normalize_url(cls, url, base_url=None, strip_tracking=True):
        if not url:
            return None
        raw = str(url).strip()
        if not raw:
            return None
        if raw.startswith("//"):
            scheme = urlparse(base_url).scheme if base_url else "https"
            raw = f"{scheme or 'https'}:{raw}"
        elif base_url:
            raw = urljoin(base_url, raw)

        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.netloc:
            return raw

        query = parsed.query
        if strip_tracking and query:
            filtered = [
                (k, v)
                for k, v in parse_qsl(query, keep_blank_values=True)
                if k.lower() not in cls.TRACKING_PARAMS
            ]
            query = urlencode(filtered)

        path = parsed.path or "/"
        if len(path) > 1:
            path = path.rstrip("/")

        return urlunparse(
            (
                parsed.scheme.lower(),
                parsed.netloc.lower(),
                path,
                "",
                query,
                "",
            )
        )

    @staticmethod
    def get_base_origin(url):
        parsed = urlparse(str(url).strip())
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        return str(url).strip().rstrip("/")

    @staticmethod
    def make_soup(html):
        return BeautifulSoup(html or "", "html.parser")

    def fetch_html(self, url):
        return self.engine.get_html(url)

    def fetch_json(self, url):
        if hasattr(self.engine, "get_json"):
            return self.engine.get_json(url)
        import json

        text = self.engine.get_html(url)
        return json.loads(text)

    @classmethod
    def extract_selector_value(
        cls, container, field_config, base_url=None, field_name=None
    ):
        if container is None or not field_config:
            return None

        if isinstance(field_config, str):
            selector = field_config.strip()
            attribute = None
        elif isinstance(field_config, dict):
            selector = str(field_config.get("selector") or "").strip()
            attribute = field_config.get("attribute")
            if attribute is not None:
                attribute = str(attribute).strip() or None
        else:
            return None

        if not selector:
            return None

        element = container.select_one(selector)
        if element is None:
            return None

        value = None
        if attribute:
            raw_attr = element.get(attribute)
            if isinstance(raw_attr, list):
                value = " ".join(str(x) for x in raw_attr).strip()
            elif raw_attr is not None:
                value = str(raw_attr).strip()
            if value and attribute.lower() in cls.URL_ATTRIBUTES and base_url:
                value = cls.normalize_url(value, base_url=base_url)
        else:
            if field_name in cls.URL_HINT_FIELDS:
                if element.name == "a" and element.get("href"):
                    value = cls.normalize_url(
                        element.get("href"), base_url=base_url
                    )
                elif element.name == "img":
                    src = element.get("src") or element.get("data-src")
                    if src:
                        value = cls.normalize_url(src, base_url=base_url)
                elif element.name == "meta" and element.get("content"):
                    value = str(element.get("content")).strip()
            if value is None:
                if element.name == "meta" and element.get("content") is not None:
                    value = str(element.get("content")).strip()
                elif element.name == "img" and (
                    element.get("src") or element.get("data-src")
                ):
                    value = cls.normalize_url(
                        element.get("src") or element.get("data-src"),
                        base_url=base_url,
                    )
                else:
                    value = element.get_text(" ", strip=True)

        return value if value else None
