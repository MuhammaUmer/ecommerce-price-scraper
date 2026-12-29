import logging
from urllib.parse import urljoin, urlparse
import warnings
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

from engines.exceptions import AccessRestrictedError, NotFoundError, RateLimitError
from extractors.base_extractor import BaseExtractor

logger = logging.getLogger(__name__)


class EcommerceDiscovery:
    """Discovers product URLs from sitemaps, sitemap indexes, and HTML collection pages."""

    def __init__(self, engine):
        self.engine = engine

    @staticmethod
    def parse_sitemap_xml(xml_text):
        """Return (child_sitemaps, page_urls) from a sitemap or sitemap index."""
        child_sitemaps = []
        page_urls = []
        text = (xml_text or "").strip()
        if not text:
            return child_sitemaps, page_urls

        # Prefer Python stdlib XML parser first for clean namespace-agnostic parsing
        try:
            root = ET.fromstring(text)
            for elem in root.iter():
                tag = elem.tag.split("}")[-1].lower()
                if tag == "sitemap":
                    for child in elem:
                        if child.tag.split("}")[-1].lower() == "loc" and child.text:
                            child_sitemaps.append(child.text.strip())
                elif tag == "url":
                    for child in elem:
                        if child.tag.split("}")[-1].lower() == "loc" and child.text:
                            page_urls.append(child.text.strip())
            if child_sitemaps or page_urls:
                return child_sitemaps, page_urls
        except ET.ParseError:
            pass

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
            soup = BeautifulSoup(text, "html.parser")

        for sitemap_tag in soup.find_all("sitemap"):
            loc = sitemap_tag.find("loc")
            if loc and loc.get_text(strip=True):
                child_sitemaps.append(loc.get_text(strip=True))

        for url_tag in soup.find_all("url"):
            loc = url_tag.find("loc")
            if loc and loc.get_text(strip=True):
                page_urls.append(loc.get_text(strip=True))

        return child_sitemaps, page_urls

    def discover_from_sitemap(
        self,
        sitemap_urls,
        url_filter=None,
        max_urls=250,
        child_sitemap_filter=None,
    ):
        discovered = []
        seen = set()
        visited_sitemaps = set()
        queue = list(sitemap_urls)

        while queue and len(discovered) < max_urls:
            sm_url = queue.pop(0)
            if sm_url in visited_sitemaps:
                continue
            visited_sitemaps.add(sm_url)

            try:
                xml_text = self.engine.get_html(sm_url)
            except (RateLimitError, AccessRestrictedError):
                raise
            except NotFoundError:
                continue
            except Exception as exc:
                logger.debug("Sitemap fetch failed (%s): %s", sm_url, exc)
                continue

            child_sitemaps, page_urls = self.parse_sitemap_xml(xml_text)

            for child in child_sitemaps:
                if child in visited_sitemaps:
                    continue
                if child_sitemap_filter is None or child_sitemap_filter(child):
                    queue.append(child)

            for page_url in page_urls:
                norm = BaseExtractor.normalize_url(page_url)
                if not norm or norm in seen:
                    continue
                if url_filter is None or url_filter(norm):
                    seen.add(norm)
                    discovered.append(norm)
                    if len(discovered) >= max_urls:
                        break

        return discovered

    @staticmethod
    def extract_links_from_html(html, page_url, path_hints=None):
        soup = BeautifulSoup(html or "", "html.parser")
        origin = BaseExtractor.get_base_origin(page_url)
        origin_host = urlparse(origin).netloc.lower()

        product_links = []
        seen = set()

        for anchor in soup.find_all("a", href=True):
            href = anchor.get("href", "").strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            abs_url = BaseExtractor.normalize_url(href, base_url=page_url)
            if not abs_url:
                continue
            parsed = urlparse(abs_url)
            if parsed.netloc.lower() != origin_host:
                continue

            if path_hints:
                if not any(hint in parsed.path.lower() for hint in path_hints):
                    continue

            if abs_url not in seen:
                seen.add(abs_url)
                product_links.append(abs_url)

        next_page = None
        next_link = (
            soup.select_one('a[rel="next"]')
            or soup.select_one(".pagination .next a")
            or soup.select_one("a.next")
            or soup.select_one("a.next-page")
        )
        if next_link and next_link.get("href"):
            next_page = urljoin(page_url, next_link.get("href").strip())

        return product_links, next_page
