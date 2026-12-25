"""Freshness rules: TTL per data type, plus the new-filing trigger for XBRL."""

from datetime import UTC, datetime, timedelta

import pytest

from invest_ai.ingestion.freshness import (
    TTL,
    DataKind,
    is_fresh,
    new_periodic_report_since,
    xbrl_is_fresh,
)

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def test_ttls_match_the_spec() -> None:
    assert {
        DataKind.PRICE: timedelta(days=1),
        DataKind.PRICE_HISTORY: timedelta(days=7),
        DataKind.RISK_FREE: timedelta(days=1),
        DataKind.XBRL: timedelta(days=7),
        DataKind.FILING_LIST: timedelta(days=1),
    } == TTL


@pytest.mark.parametrize("kind", list(DataKind))
def test_fresh_within_ttl_and_stale_at_ttl(kind: DataKind) -> None:
    ttl = TTL[kind]

    assert is_fresh(kind, NOW - ttl + timedelta(seconds=1), NOW)
    assert not is_fresh(kind, NOW - ttl, NOW)


def test_never_fetched_is_stale() -> None:
    assert not is_fresh(DataKind.PRICE, None, NOW)


def test_new_10q_makes_xbrl_stale_within_ttl() -> None:
    fetched = NOW - timedelta(days=2)
    filings = [("8-K", NOW - timedelta(hours=1)), ("10-Q", NOW - timedelta(days=1))]

    assert new_periodic_report_since(filings, fetched)
    assert not xbrl_is_fresh(fetched, filings, NOW)


def test_old_filings_and_other_forms_keep_xbrl_fresh() -> None:
    fetched = NOW - timedelta(days=2)
    filings = [("10-K", NOW - timedelta(days=30)), ("8-K", NOW - timedelta(hours=1))]

    assert xbrl_is_fresh(fetched, filings, NOW)


def test_xbrl_stale_after_seven_days_even_with_no_new_filing() -> None:
    assert not xbrl_is_fresh(NOW - timedelta(days=7), [], NOW)
    assert not xbrl_is_fresh(None, [], NOW)
