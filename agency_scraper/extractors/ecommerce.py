import logging

from extractors.base_extractor import BaseExtractor
from extractors.platform_detector import PlatformDetector
from extractors.platforms.bigcommerce import BigCommercePlatform
from extractors.platforms.generic import GenericPlatform
from extractors.platforms.magento import MagentoPlatform
from extractors.platforms.woocommerce import WooCommercePlatform
from extractors.shopify import ShopifyExtractor
from processors.progress_manager import ProgressManager

logger = logging.getLogger(__name__)


class EcommerceExtractor(BaseExtractor):
    """Multi-platform e-commerce orchestrator supporting auto-detection, adapters, and custom selectors."""

    def __init__(self, engine, progress_manager=None, browser_engine=None):
        super().__init__(engine)
        self.progress_manager = progress_manager or ProgressManager()
        self.detector = PlatformDetector()
        self.browser_engine = browser_engine

    def extract(
        self,
        url,
        max_products=250,
        platform=None,
        selectors=None,
        job_name=None,
        resume=False,
        progress_callback=None,
        use_browser=False,
    ):
        # Support positional (url, selectors) signature used by legacy callers/tests
        if isinstance(max_products, dict):
            selectors = max_products
            max_products = 250

        self.reset_stats()

        # Custom CSS selector mode takes precedence when product_container is configured
        if selectors and str(selectors.get("product_container") or "").strip():
            adapter = GenericPlatform(self.engine)
            products = adapter.extract(
                url,
                max_products=max_products,
                selectors=selectors,
                progress_callback=progress_callback,
            )
            self.last_stats = dict(adapter.last_stats)
            if platform:
                self.last_stats["platform"] = str(platform).lower()
            return products

        selected_platform = (platform or "").strip().lower()
        if not selected_platform or selected_platform == "auto detect":
            selected_platform = self.detector.detect(url, self.engine)
            logger.info("Auto-detected platform '%s' for %s", selected_platform, url)

        if selected_platform == "shopify":
            adapter = ShopifyExtractor(
                self.engine,
                progress_manager=self.progress_manager,
                browser_engine=self.browser_engine,
            )
            extract_kwargs = {
                "max_products": max_products,
                "job_name": job_name,
                "resume": resume,
                "progress_callback": progress_callback,
            }
            if use_browser:
                extract_kwargs["use_browser"] = True
            products = adapter.extract(url, **extract_kwargs)
            self.last_stats = dict(adapter.last_stats)
            return products

        adapter_map = {
            "woocommerce": WooCommercePlatform,
            "magento": MagentoPlatform,
            "bigcommerce": BigCommercePlatform,
            "generic": GenericPlatform,
        }
        adapter_cls = adapter_map.get(selected_platform, GenericPlatform)
        adapter = adapter_cls(self.engine)

        products = adapter.extract(
            url,
            max_products=max_products,
            progress_callback=progress_callback,
        )
        self.last_stats = dict(adapter.last_stats)
        return products
