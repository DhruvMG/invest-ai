"""SEC EDGAR client: User-Agent on every request, at most 10 requests a second,
retries on 429 and 5xx (3 attempts at most, exponential backoff).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from types import TracebackType
from typing import Any, Self

import httpx
from tenacity import (
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)
from tenacity.wait import wait_base

from invest_ai.config import get_settings

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
SUBMISSIONS_PAGE_URL = "https://data.sec.gov/submissions/{name}"
COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"

MAX_REQUESTS_PER_SECOND = 10.0
MAX_ATTEMPTS = 3


class SecError(RuntimeError):
    """An SEC request failed for good, or returned something unexpected."""


class TokenBucket:
    """Thread-safe token bucket. Capacity 1 spaces requests evenly, so no burst
    can exceed the rate in any one-second window."""

    def __init__(
        self,
        rate: float,
        capacity: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.rate = rate
        self.capacity = capacity
        self._clock = clock
        self._sleep = sleep
        self._tokens = capacity
        self._updated = clock()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            self._tokens = min(self.capacity, self._tokens + (now - self._updated) * self.rate)
            self._updated = now
            if self._tokens < 1:
                delay = (1 - self._tokens) / self.rate
                self._sleep(delay)
                self._tokens = 1.0
                self._updated = self._clock()
            self._tokens -= 1


# One limiter for every SecClient in the process.
SEC_LIMITER = TokenBucket(rate=MAX_REQUESTS_PER_SECOND)


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return code == 429 or code >= 500
    return isinstance(exc, httpx.TransportError)


class SecClient:
    def __init__(
        self,
        user_agent: str,
        *,
        http: httpx.Client | None = None,
        limiter: TokenBucket = SEC_LIMITER,
        wait: wait_base | None = None,
        timeout: float = 30.0,
    ) -> None:
        if not user_agent.strip():
            raise ValueError("SEC requests need a User-Agent with a name and email")
        self._http = http or httpx.Client(timeout=timeout, follow_redirects=True)
        self._headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
        self._limiter = limiter
        self._wait = wait if wait is not None else wait_exponential(multiplier=0.5, max=8)

    @classmethod
    def from_settings(cls) -> SecClient:
        return cls(get_settings().require_sec_user_agent())

    def _fetch(self, url: str) -> httpx.Response:
        retrying = Retrying(
            retry=retry_if_exception(_is_retryable),
            stop=stop_after_attempt(MAX_ATTEMPTS),
            wait=self._wait,
            reraise=True,
        )
        try:
            return retrying(self._get, url)
        except httpx.HTTPError as exc:
            raise SecError(f"SEC request failed: {url}: {exc}") from exc

    def get_bytes(self, url: str) -> bytes:
        """A filing document, as downloaded."""
        return self._fetch(url).content

    def get_json(self, url: str) -> dict[str, Any]:
        payload = self._fetch(url).json()
        if not isinstance(payload, dict):
            raise SecError(f"SEC returned {type(payload).__name__}, expected an object: {url}")
        return payload

    def _get(self, url: str) -> httpx.Response:
        self._limiter.acquire()
        response = self._http.get(url, headers=self._headers)
        response.raise_for_status()
        return response

    def company_tickers(self) -> dict[str, Any]:
        return self.get_json(TICKERS_URL)

    def submissions(self, cik: int) -> dict[str, Any]:
        return self.get_json(SUBMISSIONS_URL.format(cik=cik))

    def submissions_page(self, name: str) -> dict[str, Any]:
        """An older submissions page named in `filings.files`."""
        return self.get_json(SUBMISSIONS_PAGE_URL.format(name=name))

    def companyfacts(self, cik: int) -> dict[str, Any]:
        return self.get_json(COMPANYFACTS_URL.format(cik=cik))

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
