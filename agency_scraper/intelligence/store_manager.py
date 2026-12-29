import logging
import re
from urllib.parse import urlparse, urlunparse

from engines.exceptions import AccessRestrictedError, RateLimitError, ScraperRequestError
from extractors.platform_detector import PlatformDetector
from intelligence.models import StoreConfig

logger = logging.getLogger(__name__)


class StoreManager:
    """Validates store URLs, prevents accidental duplicates, and verifies Shopify platform signals."""

    @staticmethod
    def extract_domain(url):
        if not url:
            return ""
        parsed = urlparse(str(url).strip())
        return (parsed.netloc or "").lower()

    @staticmethod
    def canonical_host(url):
        domain = StoreManager.extract_domain(url)
        if domain.startswith("www."):
            return domain[4:]
        return domain

    @staticmethod
    def derive_store_name(url):
        host = StoreManager.canonical_host(url)
        if not host:
            return "Unknown Store"
        base = host.split(".")[0]
        return re.sub(r"[-_]+", " ", base).strip().title() or host

    @staticmethod
    def make_store_id(role, index, domain):
        slug = re.sub(r"[^a-z0-9]+", "_", (domain or "store").lower()).strip("_")
        if role == "client":
            return f"client_{slug}"
        return f"competitor_{index}_{slug}"

    @staticmethod
    def make_job_name(store_id, base_job_prefix="multi_intel"):
        safe_prefix = re.sub(r"[^A-Za-z0-9_-]+", "_", (base_job_prefix or "multi_intel")).strip("_")
        safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", store_id).strip("_")
        return f"{safe_prefix}__{safe_id}"

    @classmethod
    def validate_store_url(cls, raw_url):
        if not raw_url or not str(raw_url).strip():
            return False, None, "", "URL cannot be empty."

        raw = str(raw_url).strip()
        try:
            parsed = urlparse(raw)
        except Exception as exc:
            return False, None, "", f"Invalid URL syntax: {exc}"

        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            return (
                False,
                None,
                "",
                "Enter a valid URL starting with http:// or https://.",
            )

        normalized = urlunparse(
            (
                parsed.scheme.lower(),
                parsed.netloc.lower(),
                parsed.path.rstrip("/") or "",
                "",
                "",
                "",
            )
        )
        return True, normalized, parsed.netloc.lower(), None

    @classmethod
    def build_store_configs(
        cls,
        client_url,
        client_limit=500,
        currency="USD",
        competitors=None,
        job_prefix="multi_intel",
        resume=True,
        use_browser=False,
        strict_shopify_check=True,
    ):
        """
        Validate client and competitor entries, enforce duplicate checks, and build StoreConfig list.
        Returns (configs_list, validation_errors_list).
        """
        errors = []
        configs = []
        seen_hosts = {}

        ok, norm_client, client_domain, err = cls.validate_store_url(client_url)
        if not ok:
            errors.append(f"Client store URL invalid: {err}")
        else:
            canon = cls.canonical_host(norm_client)
            seen_hosts[canon] = "Client store"
            store_id = cls.make_store_id("client", 0, client_domain)
            configs.append(
                StoreConfig(
                    store_id=store_id,
                    store_url=norm_client,
                    store_domain=client_domain,
                    store_name=cls.derive_store_name(norm_client),
                    store_role="client",
                    product_limit=int(client_limit),
                    currency=currency,
                    job_name=cls.make_job_name(store_id, job_prefix),
                    resume=bool(resume),
                    use_browser=bool(use_browser),
                    strict_shopify_check=bool(strict_shopify_check),
                )
            )

        competitor_entries = competitors or []
        if not competitor_entries:
            errors.append("Add at least one competitor store URL.")

        for idx, entry in enumerate(competitor_entries, start=1):
            if isinstance(entry, dict):
                raw_url = entry.get("url", "")
                limit = entry.get("limit", 500)
                comp_currency = entry.get("currency", currency)
                comp_resume = entry.get("resume", resume)
                comp_browser = entry.get("use_browser", use_browser)
                comp_name = entry.get("name")
            else:
                raw_url = str(entry)
                limit = 500
                comp_currency = currency
                comp_resume = resume
                comp_browser = use_browser
                comp_name = None

            ok, norm_url, domain, err = cls.validate_store_url(raw_url)
            if not ok:
                errors.append(f"Competitor {idx} URL invalid: {err}")
                continue

            canon = cls.canonical_host(norm_url)
            if canon in seen_hosts:
                errors.append(
                    f"Duplicate store domain '{domain}' in Competitor {idx} "
                    f"(already entered as {seen_hosts[canon]})."
                )
                continue

            seen_hosts[canon] = f"Competitor {idx}"
            store_id = cls.make_store_id("competitor", idx, domain)
            configs.append(
                StoreConfig(
                    store_id=store_id,
                    store_url=norm_url,
                    store_domain=domain,
                    store_name=(comp_name or cls.derive_store_name(norm_url)),
                    store_role="competitor",
                    product_limit=int(limit),
                    currency=comp_currency,
                    job_name=cls.make_job_name(store_id, job_prefix),
                    resume=bool(comp_resume),
                    use_browser=bool(comp_browser),
                    strict_shopify_check=bool(strict_shopify_check),
                )
            )

        return configs, errors

    @staticmethod
    def verify_shopify_platform(store_url, requests_engine):
        """
        Reuse existing PlatformDetector to verify whether a store is Shopify.
        Returns dict: {platform, confirmed_shopify, status, message, retry_after}.
        """
        try:
            response = requests_engine.fetch(store_url)
            detected = PlatformDetector.detect_from_html(
                response.text, headers=getattr(response, "headers", None)
            )
            if detected == "shopify":
                return {
                    "platform": "shopify",
                    "confirmed_shopify": True,
                    "status": "confirmed",
                    "message": "Confirmed Shopify storefront markers.",
                    "retry_after": None,
                }
            if detected in ("woocommerce", "magento", "bigcommerce"):
                return {
                    "platform": detected,
                    "confirmed_shopify": False,
                    "status": "non_shopify",
                    "message": (
                        f"Detected platform '{detected}', not Shopify. "
                        "Skipped Shopify extraction rather than treating it as Shopify."
                    ),
                    "retry_after": None,
                }
            return {
                "platform": detected,
                "confirmed_shopify": False,
                "status": "unconfirmed",
                "message": (
                    "Could not confirm Shopify platform markers from storefront HTML/headers."
                ),
                "retry_after": None,
            }
        except RateLimitError as exc:
            return {
                "platform": "unknown",
                "confirmed_shopify": False,
                "status": "rate_limited",
                "message": str(exc),
                "retry_after": getattr(exc, "retry_after", None),
            }
        except AccessRestrictedError as exc:
            return {
                "platform": "unknown",
                "confirmed_shopify": False,
                "status": "restricted",
                "message": str(exc),
                "retry_after": None,
            }
        except ScraperRequestError as exc:
            return {
                "platform": "unknown",
                "confirmed_shopify": False,
                "status": "error",
                "message": str(exc),
                "retry_after": None,
            }
        except Exception as exc:
            return {
                "platform": "unknown",
                "confirmed_shopify": False,
                "status": "error",
                "message": f"Platform check failed: {exc}",
                "retry_after": None,
            }
