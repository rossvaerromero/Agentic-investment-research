"""Shared infrastructure for all fetchers."""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)

# -- Rate limit constants (seconds to sleep between calls) -------------------
FRED_RATE_LIMIT      = 0.5   # 120/min
COINGECKO_RATE_LIMIT = 2.1   # 30/min free tier


# -- HTTP session with backoff -----------------------------------------------

class RetryableHTTPError(Exception):
    """Wraps a 429/5xx response so tenacity retries it."""


def _check_status(resp: requests.Response) -> requests.Response:
    if resp.status_code in (429, 500, 502, 503, 504):
        raise RetryableHTTPError(f"{resp.status_code} {resp.reason} for {resp.url}")
    resp.raise_for_status()
    return resp


@retry(
    retry=retry_if_exception_type((RetryableHTTPError, requests.ConnectionError, requests.Timeout)),
    wait=wait_exponential(multiplier=1, min=2, max=60),
    stop=stop_after_attempt(5),
    reraise=True,
)
def http_get(session: requests.Session, url: str, **kwargs) -> requests.Response:
    """GET with exponential backoff on 429/5xx/network errors."""
    resp = session.get(url, timeout=kwargs.pop("timeout", 30), **kwargs)
    return _check_status(resp)


def get_http_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": "investment-system/1.0",
        "Accept": "application/json, text/xml, */*",
    })
    return s


# -- Watermark helpers (re-exports from database for fetcher convenience) ----

from src.database import read_watermark, write_watermark  # noqa: E402,F401


# -- FetchResult dataclass ---------------------------------------------------

@dataclass
class FetchResult:
    provider: str
    key: str
    rows_written: int = 0
    status: str = "ok"          # 'ok' | 'error' | 'skipped' | 'rate_limited'
    error: Optional[str] = None

    def __str__(self) -> str:
        if self.status == "ok":
            return f"  [{self.provider:14}] {self.key:30} +{self.rows_written} rows"
        return f"  [{self.provider:14}] {self.key:30} {self.status.upper()} — {self.error}"


# -- Lockfile for fetch.py concurrency guard ---------------------------------

LOCK_TTL_SECONDS = 30 * 60   # 30 minutes


class FetchLockError(RuntimeError):
    pass


def acquire_lock(lock_path: Path) -> None:
    """Raise if another fetch is in progress (lockfile < 30 min old). Otherwise create lockfile."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.exists():
        age = time.time() - lock_path.stat().st_mtime
        if age < LOCK_TTL_SECONDS:
            raise FetchLockError(
                f"Another fetch appears to be running (lockfile {lock_path} is {age:.0f}s old). "
                f"If you're sure no fetch is running, delete the file and retry."
            )
        logger.warning("Stale lockfile (%.0fs old) — removing and continuing", age)
        lock_path.unlink()
    lock_path.write_text(f"pid={os.getpid()} started={datetime.now().isoformat()}\n")


def release_lock(lock_path: Path) -> None:
    if lock_path.exists():
        try:
            lock_path.unlink()
        except OSError:
            pass


# -- Watchlist loader --------------------------------------------------------

def load_watchlist(path: Path) -> dict:
    import yaml
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}
