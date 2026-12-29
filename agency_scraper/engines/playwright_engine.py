import logging
import time

import config
from engines.exceptions import (
    AccessRestrictedError,
    NetworkTimeoutError,
    NotFoundError,
    RateLimitError,
    ScraperRequestError,
    ServerError,
)

logger = logging.getLogger(__name__)


class PlaywrightEngine:
    """Headless browser rendering engine using Playwright."""

    def __init__(self, headless=None, timeout_ms=None, delay=None):
        self.headless = (
            config.BROWSER_HEADLESS if headless is None else headless
        )
        self.timeout_ms = (
            getattr(config, "BROWSER_TIMEOUT_MS", 30000)
            if timeout_ms is None
            else timeout_ms
        )
        self.delay = config.REQUEST_DELAY if delay is None else delay
        self._playwright = None
        self._browser = None
        self._context = None
        self._last_request_ts = None
        self.last_status_code = None
        self.last_error = None

    def _ensure_browser(self):
        if self._browser is not None and self._context is not None:
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise ScraperRequestError(
                "Playwright is not installed. Run 'pip install playwright && playwright install chromium'."
            ) from exc

        try:
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(
                headless=self.headless
            )
            self._context = self._browser.new_context(
                user_agent=config.USER_AGENT
            )
        except Exception as exc:
            self.close()
            raise ScraperRequestError(
                f"Unable to start Playwright browser: {exc}. "
                "Ensure Chromium is installed via 'playwright install chromium'."
            ) from exc

    def _apply_polite_delay(self):
        if self.delay and self.delay > 0 and self._last_request_ts is not None:
            elapsed = time.monotonic() - self._last_request_ts
            remaining = self.delay - elapsed
            if remaining > 0:
                time.sleep(remaining)

    def get_html(self, url, wait_until="domcontentloaded"):
        self.last_error = None
        self.last_status_code = None
        self._apply_polite_delay()
        self._ensure_browser()

        page = self._context.new_page()
        self._last_request_ts = time.monotonic()
        try:
            response = page.goto(
                url,
                wait_until=wait_until,
                timeout=self.timeout_ms,
            )
            status = response.status if response is not None else None
            self.last_status_code = status

            if status == 429:
                retry_after = None
                if response is not None:
                    ra_header = response.headers.get("retry-after")
                    if ra_header:
                        try:
                            retry_after = float(ra_header)
                        except ValueError:
                            retry_after = None
                msg = f"Rate limited (HTTP 429) in browser for {url}"
                self.last_error = msg
                raise RateLimitError(
                    msg, url=url, status_code=429, retry_after=retry_after
                )

            if status in (401, 403):
                msg = (
                    f"Access restricted (HTTP {status}) for {url}. "
                    "No authentication or access-control bypass attempted."
                )
                self.last_error = msg
                raise AccessRestrictedError(msg, url=url, status_code=status)

            if status == 404:
                msg = f"Resource not found (HTTP 404): {url}"
                self.last_error = msg
                raise NotFoundError(msg, url=url, status_code=404)

            if status is not None and 500 <= status < 600:
                msg = f"Server error (HTTP {status}) for {url}"
                self.last_error = msg
                raise ServerError(msg, url=url, status_code=status)

            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass

            return page.content()

        except (
            RateLimitError,
            AccessRestrictedError,
            NotFoundError,
            ServerError,
        ):
            raise
        except Exception as exc:
            err_str = str(exc).lower()
            if "timeout" in err_str:
                msg = f"Browser navigation timed out for {url}"
                self.last_error = msg
                raise NetworkTimeoutError(msg, url=url) from exc
            msg = f"Browser request failed for {url}: {exc}"
            self.last_error = msg
            raise ScraperRequestError(msg, url=url) from exc
        finally:
            try:
                page.close()
            except Exception:
                pass

    def close(self):
        for resource_name in ("_context", "_browser", "_playwright"):
            resource = getattr(self, resource_name, None)
            if resource is not None:
                try:
                    if resource_name == "_playwright":
                        resource.stop()
                    else:
                        resource.close()
                except Exception:
                    logger.debug(
                        "Ignoring error closing Playwright %s.", resource_name
                    )
                setattr(self, resource_name, None)
