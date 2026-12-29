from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlparse, urlunparse

import config

logger = logging.getLogger(__name__)


class ProgressManager:
    """Manages atomic checkpoint persistence and resume state for scraping jobs."""

    def __init__(self, progress_dir=None):
        self.progress_dir = Path(
            config.PROGRESS_DIR if progress_dir is None else progress_dir
        )
        self.progress_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _sanitize_job_name(job_name):
        name = (job_name or "default_job").strip()
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
        return safe or "default_job"

    def _get_progress_file(self, job_name):
        safe_name = self._sanitize_job_name(job_name)
        return self.progress_dir / f"{safe_name}.json"

    @staticmethod
    def normalize_url(url):
        if not url:
            return ""
        raw = str(url).strip()
        try:
            parsed = urlparse(raw)
            scheme = (parsed.scheme or "https").lower()
            netloc = parsed.netloc.lower()
            path = parsed.path.rstrip("/") or "/"
            return urlunparse((scheme, netloc, path, "", parsed.query, ""))
        except Exception:
            return raw

    @staticmethod
    def _empty_state(job_name):
        return {
            "job_name": job_name,
            "store_url": None,
            "job_config": {},
            "products": [],
            "completed_urls": [],
            "failed_urls": {},
            "discovered_urls": [],
            "status": "initialized",
            "rate_limited": False,
            "retry_after": None,
            "stats": {
                "discovered": 0,
                "extracted": 0,
                "skipped": 0,
                "failed": 0,
            },
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def _atomic_write(self, file_path, data):
        self.progress_dir.mkdir(parents=True, exist_ok=True)
        data["updated_at"] = datetime.now(timezone.utc).isoformat()
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{file_path.stem}_",
            suffix=".tmp",
            dir=str(self.progress_dir),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                json.dump(data, tmp_file, ensure_ascii=False, indent=2)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_name, file_path)
        except Exception:
            if os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass
            raise

    def load_progress(self, job_name):
        file_path = self._get_progress_file(job_name)
        if not file_path.exists():
            return self._empty_state(job_name)

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("Progress file root must be a JSON object.")

            base = self._empty_state(job_name)
            base.update(data)
            if not isinstance(base.get("products"), list):
                base["products"] = []
            if not isinstance(base.get("completed_urls"), list):
                base["completed_urls"] = []
            if not isinstance(base.get("failed_urls"), dict):
                base["failed_urls"] = {}
            if not isinstance(base.get("discovered_urls"), list):
                base["discovered_urls"] = []
            return base
        except Exception as exc:
            corrupt_backup = file_path.with_suffix(".corrupt.json")
            logger.warning(
                "Corrupted progress file %s (%s). Backing up to %s and starting clean.",
                file_path,
                exc,
                corrupt_backup,
            )
            try:
                os.replace(file_path, corrupt_backup)
            except OSError:
                pass
            return self._empty_state(job_name)

    def save_progress(self, job_name, state):
        file_path = self._get_progress_file(job_name)
        self._atomic_write(file_path, state)
        logger.debug(
            "Checkpoint saved for job '%s': %s products, %s completed URLs.",
            job_name,
            len(state.get("products", [])),
            len(state.get("completed_urls", [])),
        )

    def is_url_completed(self, job_name, url):
        if not url:
            return False
        state = self.load_progress(job_name)
        norm = self.normalize_url(url)
        completed = set(state.get("completed_urls", []))
        completed_norm = {self.normalize_url(u) for u in completed}
        return url in completed or norm in completed_norm

    def add_product(self, job_name, product, url):
        if not product or not url:
            return False

        state = self.load_progress(job_name)
        norm = self.normalize_url(url)
        completed = state.get("completed_urls", [])
        completed_norm = {self.normalize_url(u) for u in completed}

        if url in completed or norm in completed_norm:
            return False

        state["products"].append(product)
        state["completed_urls"].append(url)
        state.get("failed_urls", {}).pop(url, None)
        state.get("failed_urls", {}).pop(norm, None)
        self.save_progress(job_name, state)
        return True

    def add_products_batch(self, job_name, items):
        """Atomically persist a batch of (product, url) pairs in a single checkpoint write."""
        if not items:
            return 0
        state = self.load_progress(job_name)
        completed = state.get("completed_urls", [])
        completed_norm = {self.normalize_url(u) for u in completed}
        failed_urls = state.get("failed_urls", {})

        added_count = 0
        for product, url in items:
            if not product or not url:
                continue
            norm = self.normalize_url(url)
            if url in completed or norm in completed_norm:
                continue
            state["products"].append(product)
            completed.append(url)
            completed_norm.add(norm)
            failed_urls.pop(url, None)
            failed_urls.pop(norm, None)
            added_count += 1

        if added_count > 0:
            self.save_progress(job_name, state)
        return added_count

    def mark_failed(self, job_name, url, reason):
        if not url:
            return
        state = self.load_progress(job_name)
        state.setdefault("failed_urls", {})[url] = str(reason)
        self.save_progress(job_name, state)

    def save_discovered_urls(self, job_name, urls):
        state = self.load_progress(job_name)
        existing = list(state.get("discovered_urls", []))
        seen = {self.normalize_url(u) for u in existing}
        for url in urls:
            norm = self.normalize_url(url)
            if url and norm not in seen:
                seen.add(norm)
                existing.append(url)
        state["discovered_urls"] = existing
        state.setdefault("stats", {})["discovered"] = len(existing)
        self.save_progress(job_name, state)

    def update_status(self, job_name, status, **metadata):
        state = self.load_progress(job_name)
        state["status"] = status
        for key, value in metadata.items():
            state[key] = value
        self.save_progress(job_name, state)

    def clear_progress(self, job_name):
        file_path = self._get_progress_file(job_name)
        if file_path.exists():
            try:
                file_path.unlink()
                logger.info("Cleared progress checkpoint for job '%s'.", job_name)
            except OSError as exc:
                logger.warning("Could not remove progress file %s: %s", file_path, exc)
