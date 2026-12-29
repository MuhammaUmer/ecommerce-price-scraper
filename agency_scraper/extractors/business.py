from datetime import datetime, timezone
import logging

from engines.exceptions import (
    AccessRestrictedError,
    RateLimitError,
    ScraperRequestError,
)
from extractors.base_extractor import BaseExtractor

logger = logging.getLogger(__name__)


class BusinessExtractor(BaseExtractor):
    """Extracts structured B2B business listings using user-configured CSS selectors."""

    def extract(
        self,
        url,
        selectors,
        max_records=250,
        progress_callback=None,
    ):
        self.reset_stats()
        self.last_stats["platform"] = "business_listings"
        self.last_stats["status"] = "running"

        if not isinstance(selectors, dict):
            raise ValueError("Business selectors configuration must be a dictionary.")

        container_selector = str(
            selectors.get("business_container") or ""
        ).strip()
        if not container_selector:
            raise ValueError("Business container selector is required.")

        field_configs = selectors.get("fields")
        if not isinstance(field_configs, dict) or not field_configs:
            field_configs = {
                k: v
                for k, v in selectors.items()
                if k not in ("business_container", "next_page") and v
            }

        if not field_configs:
            raise ValueError("At least one field selector is required.")

        records = []
        current_url = url
        visited = set()
        next_page_selector = str(selectors.get("next_page") or "").strip()

        while current_url and len(records) < max_records and current_url not in visited:
            visited.add(current_url)
            try:
                html = self.fetch_html(current_url)
            except RateLimitError as exc:
                self.last_stats["rate_limited"] = True
                self.last_stats["retry_after"] = exc.retry_after
                self.last_stats["failed"] += 1
                self.last_stats["failed_urls"][current_url] = str(exc)
                self.last_stats["status"] = "rate_limited"
                self.last_stats["message"] = str(exc)
                return records[:max_records]
            except AccessRestrictedError as exc:
                self.last_stats["access_restricted"] = True
                self.last_stats["failed"] += 1
                self.last_stats["failed_urls"][current_url] = str(exc)
                self.last_stats["status"] = "restricted"
                self.last_stats["message"] = str(exc)
                return records[:max_records]
            except ScraperRequestError as exc:
                self.last_stats["failed"] += 1
                self.last_stats["failed_urls"][current_url] = str(exc)
                self.last_stats["status"] = "failed" if not records else "partial"
                self.last_stats["message"] = str(exc)
                return records[:max_records]

            soup = self.make_soup(html)
            containers = soup.select(container_selector)
            self.last_stats["discovered"] += len(containers)

            for container in containers:
                if len(records) >= max_records:
                    break
                record = {}
                has_value = False
                for field_name, cfg in field_configs.items():
                    val = self.extract_selector_value(
                        container,
                        cfg,
                        base_url=current_url,
                        field_name=field_name,
                    )
                    record[field_name] = val
                    if val not in (None, ""):
                        has_value = True

                if has_value:
                    record["source_url"] = self.normalize_url(current_url) or current_url
                    record["scraped_at"] = datetime.now(timezone.utc).isoformat()
                    records.append(record)
                    self.last_stats["extracted"] = len(records)
                    if progress_callback:
                        progress_callback(
                            len(records),
                            max_records,
                            f"Extracted business {len(records)}: {record.get('name') or ''}",
                        )
                else:
                    self.last_stats["skipped"] += 1

            next_url = None
            if next_page_selector:
                next_el = soup.select_one(next_page_selector)
                if next_el and next_el.get("href"):
                    next_url = self.normalize_url(
                        next_el.get("href"), base_url=current_url
                    )
            current_url = next_url

        self.last_stats["status"] = "completed"
        self.last_stats["message"] = (
            f"Discovered {self.last_stats['discovered']}, "
            f"extracted {self.last_stats['extracted']}, "
            f"skipped {self.last_stats['skipped']}, "
            f"failed {self.last_stats['failed']}."
        )
        return records[:max_records]
