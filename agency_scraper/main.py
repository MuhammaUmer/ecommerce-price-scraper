import logging

import config
from engines.playwright_engine import PlaywrightEngine
from engines.requests_engine import RequestsEngine
from exporters.csv_exporter import CSVExporter
from exporters.excel_exporter import ExcelExporter
from extractors.business import BusinessExtractor
from extractors.ecommerce import EcommerceExtractor
from extractors.shopify import ShopifyExtractor
from processors.cleaner import DataCleaner
from processors.deduplicator import DataDeduplicator
from processors.validator import DataValidator

config.LOG_DIR.mkdir(parents=True, exist_ok=True)
config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

_root_logger = logging.getLogger()
if not _root_logger.handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        handlers=[
            logging.FileHandler(
                config.LOG_DIR / "scraper.log", encoding="utf-8"
            ),
            logging.StreamHandler(),
        ],
    )

logger = logging.getLogger(__name__)


class AgencyScraper:
    """High-level orchestration facade for Shopify, E-commerce, and Business scraping."""

    def __init__(self):
        # Production: disk cache on (politeness + resume), identifying UA,
        # per-domain rate limit from config.
        self.requests_engine = RequestsEngine(cache_enabled=True)
        self.playwright_engine = PlaywrightEngine()

        self.cleaner = DataCleaner()
        self.deduplicator = DataDeduplicator()
        self.validator = DataValidator()

        self.csv_exporter = CSVExporter()
        self.excel_exporter = ExcelExporter()

        self.last_run_stats = {}
        self.last_error = None

        logger.info("Agency Scraper initialized.")

    def _capture_extractor_stats(self, extractor, extracted_count):
        raw_stats = getattr(extractor, "last_stats", None)
        if isinstance(raw_stats, dict):
            self.last_run_stats = dict(raw_stats)
        else:
            self.last_run_stats = {
                "discovered": extracted_count,
                "extracted": extracted_count,
                "skipped": 0,
                "failed": 0,
                "rate_limited": False,
                "access_restricted": False,
                "status": "completed",
                "message": "",
                "failed_urls": {},
            }

    # --------------------------------------------------
    # SHOPIFY EXTRACTION
    # --------------------------------------------------

    def scrape_shopify(
        self,
        url,
        output_format="csv",
        max_products=250,
        currency="USD",
        job_name=None,
        resume=True,
        progress_callback=None,
        use_browser=False,
        output_filename="shopify_products",
    ):
        logger.info("Starting Shopify extraction: %s", url)
        self.last_error = None

        extractor = ShopifyExtractor(
            self.requests_engine,
            browser_engine=self.playwright_engine,
        )

        extract_kwargs = {
            "max_products": max_products,
            "job_name": job_name,
            "resume": resume,
            "currency": currency,  # P0 v3: pin Shopify JSON prices to this currency
        }
        if progress_callback is not None:
            extract_kwargs["progress_callback"] = progress_callback
        if use_browser:
            extract_kwargs["use_browser"] = True

        products = extractor.extract(url, **extract_kwargs)
        self._capture_extractor_stats(
            extractor, len(products) if products else 0
        )

        if not products:
            logger.warning("No Shopify products extracted.")
            return []

        processed = self.process_data(
            products,
            unique_fields=["product_url"],
            required_fields=["product_name", "product_url"],
        )

        if not processed:
            logger.warning("Shopify records failed validation.")
            return []

        exported_file = self.export_data(
            processed,
            output_filename or "shopify_products",
            output_format,
        )
        self.last_run_stats["exported_file"] = exported_file

        logger.info(
            "Shopify extraction completed: %s products | File: %s",
            len(processed),
            exported_file,
        )

        return processed

    # --------------------------------------------------
    # MULTI-PLATFORM E-COMMERCE EXTRACTION
    # --------------------------------------------------

    def scrape_ecommerce(
        self,
        url,
        selectors=None,
        use_browser=False,
        max_products=250,
        platform=None,
        output_format="csv",
        filename="ecommerce_products",
        job_name=None,
        resume=False,
        progress_callback=None,
    ):
        logger.info("Starting e-commerce extraction: %s", url)
        self.last_error = None

        is_shopify_explicit = (platform or "").strip().lower() == "shopify"
        engine = (
            self.playwright_engine
            if (use_browser and not is_shopify_explicit)
            else self.requests_engine
        )

        extractor = EcommerceExtractor(
            engine,
            browser_engine=self.playwright_engine,
        )

        extract_kwargs = {
            "max_products": max_products,
            "platform": platform,
            "selectors": selectors,
        }
        if job_name is not None:
            extract_kwargs["job_name"] = job_name
            extract_kwargs["resume"] = resume
        if progress_callback is not None:
            extract_kwargs["progress_callback"] = progress_callback
        if use_browser:
            extract_kwargs["use_browser"] = True

        products = extractor.extract(url, **extract_kwargs)
        self._capture_extractor_stats(
            extractor, len(products) if products else 0
        )

        if not products:
            logger.warning("No e-commerce products extracted: %s", url)
            return []

        processed = self.process_data(
            products,
            unique_fields=["product_url"],
            required_fields=["product_name", "product_url"],
        )

        if not processed:
            logger.warning("E-commerce records failed validation.")
            return []

        exported_file = self.export_data(
            processed,
            filename,
            output_format,
        )
        self.last_run_stats["exported_file"] = exported_file

        logger.info(
            "E-commerce extraction completed: %s products | File: %s",
            len(processed),
            exported_file,
        )

        return processed

    # --------------------------------------------------
    # BUSINESS DATA EXTRACTION
    # --------------------------------------------------

    def scrape_businesses(
        self,
        url,
        selectors,
        use_browser=False,
        max_records=250,
        progress_callback=None,
    ):
        logger.info("Starting business listing extraction: %s", url)
        self.last_error = None

        engine = (
            self.playwright_engine
            if use_browser
            else self.requests_engine
        )

        extractor = BusinessExtractor(engine)

        extract_kwargs = {"max_records": max_records}
        if progress_callback is not None:
            extract_kwargs["progress_callback"] = progress_callback

        records = extractor.extract(url, selectors, **extract_kwargs)
        self._capture_extractor_stats(
            extractor, len(records) if records else 0
        )

        return records

    # --------------------------------------------------
    # DATA PROCESSING
    # --------------------------------------------------

    def process_data(
        self,
        records,
        unique_fields=None,
        required_fields=None,
    ):
        if not records:
            return []

        cleaned = self.cleaner.clean_records(records)

        unique = self.deduplicator.remove_duplicates(
            cleaned,
            unique_fields=unique_fields,
        )

        validated = self.validator.validate_records(
            unique,
            required_fields=required_fields,
        )

        logger.info(
            "Data processing: input=%s cleaned=%s unique=%s valid=%s",
            len(records),
            len(cleaned),
            len(unique),
            len(validated),
        )

        return validated

    # --------------------------------------------------
    # EXPORT
    # --------------------------------------------------

    def export_data(
        self,
        records,
        filename,
        output_format="xlsx",
    ):
        if not records:
            raise ValueError("Cannot export an empty dataset.")

        output_format = output_format.lower().strip()

        if output_format == "csv":
            return self.csv_exporter.export(records, filename)

        if output_format in ("xlsx", "excel"):
            return self.excel_exporter.export(records, filename)

        raise ValueError("Supported formats are CSV and XLSX.")

    # --------------------------------------------------
    # MULTI-STORE INTELLIGENCE ORCHESTRATION
    # --------------------------------------------------

    def run_multi_store_intelligence(
        self,
        client_url,
        competitors,
        client_limit=500,
        currency="USD",
        job_prefix="multi_intel",
        resume=True,
        use_browser=False,
        strict_shopify_check=True,
        output_dir=None,
        package="Starter",
        on_store_update=None,
        on_product_progress=None,
        on_stage=None,
    ):
        from exporters.intelligence_excel_exporter import IntelligenceExcelExporter
        from intelligence.intelligence_engine import IntelligenceEngine
        from intelligence.multi_store_manager import MultiStoreJobManager
        from intelligence.store_manager import StoreManager

        configs, errors = StoreManager.build_store_configs(
            client_url=client_url,
            client_limit=client_limit,
            currency=currency,
            competitors=competitors,
            job_prefix=job_prefix,
            resume=resume,
            use_browser=use_browser,
            strict_shopify_check=strict_shopify_check,
        )
        if errors:
            raise ValueError(" | ".join(errors))

        if on_stage:
            on_stage("Extracting client and competitor Shopify catalogs...", 10)

        job_manager = MultiStoreJobManager()
        store_results = job_manager.run_stores(
            configs,
            on_store_update=on_store_update,
            on_product_progress=on_product_progress,
        )

        intel_engine = IntelligenceEngine()
        intel_result = intel_engine.analyze(store_results, on_stage=on_stage)

        if on_stage:
            on_stage("Generating customer-ready Excel workbooks...", 97)

        exporter = IntelligenceExcelExporter(output_dir=output_dir, package=package)
        workbook_paths = exporter.export_all(intel_result)

        if on_stage:
            on_stage("Completed multi-store intelligence job.", 100)

        return intel_result, workbook_paths

    # --------------------------------------------------
    # RESOURCE CLEANUP
    # --------------------------------------------------

    def close(self):
        try:
            self.requests_engine.close()
        except Exception:
            logger.exception("Error closing RequestsEngine.")

        try:
            self.playwright_engine.close()
        except Exception:
            logger.exception("Error closing PlaywrightEngine.")

        logger.info("Agency Scraper closed.")


if __name__ == "__main__":
    print("Agency Scraper Engine")
    print("Run the application using Streamlit.")
    print("Command: streamlit run app.py")
