import pytest

from invest_ai.research.llm import LlmRequest, Tool, Usage
from invest_ai.research.spend import (
    UnknownModelPrice,
    call_cost,
    day_start,
    estimate_cost,
    model_prices,
)

HAIKU = (0.10, 0.50)  # USD per million tokens


def test_cost_is_tokens_times_price() -> None:
    # 50k in at $0.10/M + 10k out at $0.50/M = $0.005 + $0.005
    assert call_cost(Usage(50_000, 10_000), HAIKU) == pytest.approx(0.01)


def test_cache_reads_and_writes() -> None:
    # 10k cached reads at 0.1x and 10k writes at 1.25x of $0.10/M
    usage = Usage(0, 0, cache_read_tokens=10_000, cache_write_tokens=10_000)
    assert call_cost(usage, HAIKU) == pytest.approx((1_000 + 12_500) * 0.10 / 1e6)


def test_batches_cost_half() -> None:
    usage = Usage(50_000, 2_000)
    assert call_cost(usage, HAIKU, batch=True) == pytest.approx(call_cost(usage, HAIKU) / 2)


def test_long_context_rate_applies_above_100k_input_tokens() -> None:
    assert call_cost(Usage(100_001, 0), HAIKU) == pytest.approx(100_001 * 0.50 / 1e6)
    assert call_cost(Usage(100_000, 0), HAIKU) == pytest.approx(100_000 * 0.10 / 1e6)


def test_estimate_is_worst_case() -> None:
    tool = Tool("t", "t", {"type": "object"})
    request = LlmRequest("profile", "claude-haiku-5-5", "s" * 300, "p" * 2700, tool, 8000)
    tokens_in = request.estimated_input_tokens()

    expected = (tokens_in * 1.25 * 0.10 + 8000 * 0.50) / 1e6
    assert estimate_cost(request, HAIKU) == pytest.approx(expected)


def test_unknown_model_cannot_run() -> None:
    with pytest.raises(UnknownModelPrice, match="claude-sonnet-5-5"):
        model_prices({"claude-haiku-5-5": HAIKU}, "claude-sonnet-5-5")


def test_day_starts_at_utc_midnight() -> None:
    from datetime import UTC, datetime, timedelta, timezone

    singapore = timezone(timedelta(hours=8))
    start = day_start(datetime(2026, 12, 26, 3, 0, tzinfo=singapore))  # 25 Dec 19:00 UTC

    assert start == datetime(2026, 12, 25, tzinfo=UTC)
