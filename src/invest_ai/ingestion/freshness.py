"""Freshness rules (SPEC.md "Freshness rules"): is this data fresh enough?

Each data type has a time-to-live. XBRL financials also go stale as soon as the
filing list shows a 10-K or 10-Q accepted after the last companyfacts fetch.
Filing documents never go stale: only new accession numbers are downloaded.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from enum import StrEnum

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


class DataKind(StrEnum):
    PRICE = "price"
    PRICE_HISTORY = "price_history"  # also beta
    RISK_FREE = "risk_free"
    XBRL = "xbrl"
    FILING_LIST = "filing_list"


TTL: dict[DataKind, timedelta] = {
    DataKind.PRICE: timedelta(days=1),
    DataKind.PRICE_HISTORY: timedelta(days=7),
    DataKind.RISK_FREE: timedelta(days=1),
    DataKind.XBRL: timedelta(days=7),
    DataKind.FILING_LIST: timedelta(days=1),
}

PERIODIC_REPORT_FORMS = frozenset({"10-K", "10-K/A", "10-Q", "10-Q/A"})


def is_fresh(kind: DataKind, fetched_at: datetime | None, now: datetime) -> bool:
    """True if the data was fetched less than its TTL ago. Never fetched = stale."""
    return fetched_at is not None and now - fetched_at < TTL[kind]


def new_periodic_report_since(
    filings: Iterable[tuple[str, datetime]], fetched_at: datetime
) -> bool:
    """True if any (form, accepted_at) is a 10-K/10-Q accepted after `fetched_at`."""
    return any(
        form in PERIODIC_REPORT_FORMS and accepted > fetched_at for form, accepted in filings
    )


def xbrl_is_fresh(
    fetched_at: datetime | None,
    filings: Iterable[tuple[str, datetime]],
    now: datetime,
) -> bool:
    if fetched_at is None or not is_fresh(DataKind.XBRL, fetched_at, now):
        return False
    return not new_periodic_report_since(filings, fetched_at)
