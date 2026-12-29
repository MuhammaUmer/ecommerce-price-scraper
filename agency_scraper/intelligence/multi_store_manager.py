from datetime import datetime, timezone
import logging
import time
from typing import Callable, List, Optional

from main import AgencyScraper
from intelligence.models import StoreConfig, StoreJobResult
from intelligence.store_manager import StoreManager

logger = logging.getLogger(__name__)


class MultiStoreJobManager:
    """
    Coordinates conservative per-store execution for Client + Competitor Shopify stores.
    Reuses AgencyScraper.scrape_shopify() without duplicating scraping or cleaning logic.
    """

    def __init__(self, scraper_factory: Optional[Callable[[], AgencyScraper]] = None):
        self.scraper_factory = scraper_factory or AgencyScraper

    @staticmethod
    def _classify_store_status(stats, records_count):
        if stats.get("rate_limited"):
            return "rate_limited"
        if stats.get("access_restricted"):
            return "partial" if records_count > 0 else "restricted"
        if stats.get("status") in ("partial", "interrupted") or stats.get("failed", 0) > 0:
            return "partial" if records_count > 0 else "failed"
        if records_count > 0 or stats.get("status") == "completed":
            return "completed"
        return stats.get("status") or "completed"

    def run_stores(
        self,
        store_configs: List[StoreConfig],
        on_store_update: Optional[Callable[[StoreJobResult, int, int], None]] = None,
        on_product_progress: Optional[
            Callable[[StoreConfig, int, int, str], None]
        ] = None,
    ) -> List[StoreJobResult]:
        results: List[StoreJobResult] = []
        total_stores = len(store_configs)
        scraper = self.scraper_factory()

        try:
            for idx, cfg in enumerate(store_configs, start=1):
                # Ensure complete session cookie & run-stats isolation between stores
                if getattr(scraper, "requests_engine", None) and getattr(
                    scraper.requests_engine, "session", None
                ):
                    scraper.requests_engine.session.cookies.clear()
                scraper.last_run_stats = None

                started_at = datetime.now(timezone.utc).isoformat()
                t0 = time.monotonic()

                job_res = StoreJobResult(
                    store_id=cfg.store_id,
                    store_url=cfg.store_url,
                    store_domain=cfg.store_domain,
                    store_name=cfg.store_name,
                    store_role=cfg.store_role,
                    requested_limit=cfg.product_limit,
                    status="running",
                    started_at=started_at,
                    resume_job_name=cfg.job_name,
                )
                if on_store_update:
                    on_store_update(job_res, idx, total_stores)

                # Step 1: Verify platform via existing PlatformDetector
                platform_check = StoreManager.verify_shopify_platform(
                    cfg.store_url, scraper.requests_engine
                )
                job_res.platform_detected = platform_check["platform"]

                if platform_check["status"] == "rate_limited":
                    job_res.status = "rate_limited"
                    job_res.rate_limited = True
                    job_res.retry_after = platform_check.get("retry_after")
                    job_res.error_count = 1
                    job_res.error_message = platform_check["message"]
                    job_res.completed_at = datetime.now(timezone.utc).isoformat()
                    job_res.duration_seconds = round(time.monotonic() - t0, 2)
                    results.append(job_res)
                    if on_store_update:
                        on_store_update(job_res, idx, total_stores)
                    continue

                if platform_check["status"] == "restricted":
                    job_res.status = "restricted"
                    job_res.access_restricted = True
                    job_res.error_count = 1
                    job_res.error_message = platform_check["message"]
                    job_res.completed_at = datetime.now(timezone.utc).isoformat()
                    job_res.duration_seconds = round(time.monotonic() - t0, 2)
                    results.append(job_res)
                    if on_store_update:
                        on_store_update(job_res, idx, total_stores)
                    continue

                if platform_check["status"] == "non_shopify":
                    job_res.status = "non_shopify"
                    job_res.error_count = 1
                    job_res.error_message = platform_check["message"]
                    job_res.completed_at = datetime.now(timezone.utc).isoformat()
                    job_res.duration_seconds = round(time.monotonic() - t0, 2)
                    results.append(job_res)
                    if on_store_update:
                        on_store_update(job_res, idx, total_stores)
                    continue

                if (
                    platform_check["status"] == "unconfirmed"
                    and cfg.strict_shopify_check
                ):
                    job_res.status = "non_shopify"
                    job_res.error_count = 1
                    job_res.error_message = platform_check["message"]
                    job_res.completed_at = datetime.now(timezone.utc).isoformat()
                    job_res.duration_seconds = round(time.monotonic() - t0, 2)
                    results.append(job_res)
                    if on_store_update:
                        on_store_update(job_res, idx, total_stores)
                    continue

                if platform_check["status"] == "error":
                    job_res.status = "failed"
                    job_res.error_count = 1
                    job_res.error_message = platform_check["message"]
                    job_res.completed_at = datetime.now(timezone.utc).isoformat()
                    job_res.duration_seconds = round(time.monotonic() - t0, 2)
                    results.append(job_res)
                    if on_store_update:
                        on_store_update(job_res, idx, total_stores)
                    continue

                # Step 2: Run existing AgencyScraper.scrape_shopify() pipeline
                def _cb(current, total, message="", _cfg=cfg):
                    if on_product_progress:
                        on_product_progress(_cfg, current, total, message)

                try:
                    records = scraper.scrape_shopify(
                        url=cfg.store_url,
                        output_format="csv",
                        max_products=cfg.product_limit,
                        currency=cfg.currency,  # P0 v3: pinned currency
                        job_name=cfg.job_name,
                        resume=cfg.resume,
                        progress_callback=_cb,
                        use_browser=cfg.use_browser,
                        output_filename=f"raw_{cfg.job_name}",
                    )
                    stats = dict(scraper.last_run_stats or {})
                    job_res.records = list(records or [])
                    job_res.extracted_count = len(job_res.records)
                    # P0 v3: record the currency actually observed in the
                    # extracted products and flag any mismatch vs the pin.
                    from collections import Counter as _Counter
                    _curr = _Counter(
                        (r.get("currency") or "").upper()
                        for r in job_res.records if r.get("currency")
                    )
                    job_res.currencies_observed = sorted(_curr)
                    job_res.currency = _curr.most_common(1)[0][0] if _curr else None
                    job_res.currency_mismatch = bool(
                        job_res.currency and job_res.currency != cfg.currency
                    )
                    if job_res.currency_mismatch:
                        logger.warning(
                            "Currency mismatch for %s: observed %s, pinned %s.",
                            cfg.store_domain, job_res.currency, cfg.currency,
                        )
                    job_res.stats = stats
                    job_res.error_count = int(stats.get("failed", 0))
                    job_res.rate_limited = bool(stats.get("rate_limited"))
                    job_res.access_restricted = bool(stats.get("access_restricted"))
                    job_res.retry_after = stats.get("retry_after")
                    job_res.output_location = stats.get("exported_file")
                    job_res.status = self._classify_store_status(
                        stats, job_res.extracted_count
                    )
                    if job_res.status in ("rate_limited", "restricted", "partial", "failed"):
                        job_res.error_message = stats.get("message") or (
                            f"Extraction finished with status '{job_res.status}'."
                        )
                    elif job_res.extracted_count == 0:
                        job_res.error_message = (
                            "Store returned 0 public products (empty catalog or hidden storefront feed)."
                        )
                    else:
                        job_res.error_message = None
                except Exception as exc:
                    logger.exception(
                        "Store extraction failed for %s (%s)",
                        cfg.store_domain,
                        cfg.store_url,
                    )
                    job_res.status = "failed"
                    job_res.error_count += 1
                    job_res.error_message = str(exc)

                job_res.completed_at = datetime.now(timezone.utc).isoformat()
                job_res.duration_seconds = round(time.monotonic() - t0, 2)
                results.append(job_res)
                if on_store_update:
                    on_store_update(job_res, idx, total_stores)
        finally:
            scraper.close()

        return results
