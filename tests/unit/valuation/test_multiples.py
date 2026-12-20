import pytest

from invest_ai.valuation.multiples import (
    Multiple,
    PeerMultiple,
    filter_peer_multiples,
    implied_price,
    multiple_method,
)

from .helpers import make_company


def peers(*values: float | None) -> list[PeerMultiple]:
    return [PeerMultiple(f"P{i}", v) for i, v in enumerate(values)]


def test_filter_drops_missing_non_positive_and_outliers() -> None:
    result = filter_peer_multiples(peers(10, 12, None, -3, 0, 15, 18, 20, 60), iqr_k=1.5)

    assert [p.ticker for p in result.kept] == ["P0", "P1", "P5", "P6", "P7"]
    assert [p.ticker for p in result.dropped_missing] == ["P2"]
    assert [p.ticker for p in result.dropped_non_positive] == ["P3", "P4"]
    assert [p.ticker for p in result.dropped_outliers] == ["P8"]


def test_filter_drops_low_outliers() -> None:
    result = filter_peer_multiples(peers(0.5, 10, 11, 12, 13), iqr_k=1.5)
    assert [p.ticker for p in result.dropped_outliers] == ["P0"]


def test_filter_handles_empty() -> None:
    assert filter_peer_multiples([], iqr_k=1.5).kept == ()


@pytest.mark.parametrize(
    ("kind", "multiple", "expected"),
    [
        (Multiple.PE, 10.0, 50.0),  # 10 x EPS 5
        (Multiple.EV_EBITDA, 10.0, (10 * 500 - 200) / 100),
        (Multiple.EV_SALES, 2.0, (2 * 1000 - 200) / 100),
        (Multiple.PB, 1.5, 75.0),  # 1.5 x BVPS 50
    ],
)
def test_implied_price(kind: Multiple, multiple: float, expected: float) -> None:
    assert implied_price(kind, multiple, make_company()) == pytest.approx(expected)


def test_method_lists_every_peer() -> None:
    result = multiple_method(Multiple.PB, peers(1.0, 1.2, 1.4, 1.6, None), make_company())

    assert result.method == "peer_pb"
    assert result.status == "ok"
    assert result.details["peers"] == [
        {"ticker": "P0", "multiple": 1.0, "status": "kept"},
        {"ticker": "P1", "multiple": 1.2, "status": "kept"},
        {"ticker": "P2", "multiple": 1.4, "status": "kept"},
        {"ticker": "P3", "multiple": 1.6, "status": "kept"},
        {"ticker": "P4", "multiple": None, "status": "missing"},
    ]
    assert result.details["percentiles"] == pytest.approx([1.15, 1.3, 1.45])


def test_insufficient_peers() -> None:
    result = multiple_method(Multiple.PE, peers(10, 12, 15, -1), make_company())

    assert result.status == "not_applicable"
    assert result.reason == "insufficient peers: 3 with a valid P/E, need at least 4"


@pytest.mark.parametrize(
    ("kind", "company_kw", "reason"),
    [
        (Multiple.PE, {"eps_ttm": -1.0}, "TTM diluted EPS is not positive"),
        (Multiple.PE, {"eps_ttm": None}, "TTM diluted EPS is not available"),
        (Multiple.EV_EBITDA, {"ebitda_ttm": 0.0}, "TTM EBITDA is not positive"),
        (Multiple.EV_SALES, {"revenue_ttm": None}, "TTM revenue is not available"),
        (
            Multiple.PB,
            {"book_value_per_share": -2.0},
            "negative book value, often from large buybacks",
        ),
    ],
)
def test_method_needs_positive_company_metric(
    kind: Multiple, company_kw: dict[str, object], reason: str
) -> None:
    result = multiple_method(kind, peers(10, 11, 12, 13), make_company(**company_kw))
    assert result.status == "not_applicable"
    assert result.reason == reason
