import logging

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)


class PlatformDetector:
    """Detects the e-commerce platform from HTML markers and response metadata."""

    SUPPORTED_PLATFORMS = (
        "shopify",
        "woocommerce",
        "magento",
        "bigcommerce",
        "generic",
    )

    @classmethod
    def detect_from_html(cls, html, headers=None):
        if not html and not headers:
            return "generic"

        low_html = (html or "").lower()
        header_text = " ".join(
            f"{k}:{v}" for k, v in (headers or {}).items()
        ).lower()

        # Shopify signals
        if (
            "cdn.shopify.com" in low_html
            or "shopify.theme" in low_html
            or "shopifyanalytics" in low_html
            or "x-shopid" in header_text
            or "myshopify.com" in low_html
        ):
            return "shopify"

        # WooCommerce signals
        if (
            "wp-content/plugins/woocommerce" in low_html
            or "woocommerce-page" in low_html
            or "wc-block" in low_html
            or "woocommerce" in low_html
            and "wp-content" in low_html
        ):
            return "woocommerce"

        # BigCommerce signals
        if (
            "cdn11.bigcommerce.com" in low_html
            or "bigcommerce" in low_html
            and ("bcdata" in low_html or "stencil" in low_html)
            or "x-bc-" in header_text
        ):
            return "bigcommerce"

        # Magento signals
        if (
            "text/x-magento-init" in low_html
            or "mage/cookies" in low_html
            or "/static/version" in low_html
            and "magento" in low_html
            or "var mage" in low_html
        ):
            return "magento"

        # Check generator meta tag
        soup = BeautifulSoup(html or "", "html.parser")
        gen = soup.find("meta", attrs={"name": "generator"})
        if gen and gen.get("content"):
            gen_val = gen.get("content").lower()
            if "shopify" in gen_val:
                return "shopify"
            if "woocommerce" in gen_val:
                return "woocommerce"
            if "magento" in gen_val:
                return "magento"
            if "bigcommerce" in gen_val:
                return "bigcommerce"

        return "generic"

    def detect(self, url, engine):
        try:
            if hasattr(engine, "fetch"):
                resp = engine.fetch(url)
                return self.detect_from_html(
                    resp.text, headers=getattr(resp, "headers", None)
                )
            html = engine.get_html(url)
            return self.detect_from_html(html)
        except Exception as exc:
            logger.info(
                "Platform auto-detection fell back to generic for %s (%s)",
                url,
                exc,
            )
            return "generic"
