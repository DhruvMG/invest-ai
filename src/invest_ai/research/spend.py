"""LLM cost from token counts, and the daily spend cap.

Cost = tokens x price from config. Cache reads cost 0.1x the input price,
cache writes 1.25x, Message Batches half. Above 100,000 input tokens Haiku 5.5
is billed at 5x; requests are kept under that, but the rate is applied if one
gets through. The cap is checked before every call (and before a batch) against
today's spend (UTC) plus a worst-case estimate for the call.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from invest_ai.db.models import Company, LlmCall
from invest_ai.research.llm import MAX_INPUT_TOKENS, LlmRequest, Usage

CACHE_READ_FACTOR = 0.1
CACHE_WRITE_FACTOR = 1.25
BATCH_FACTOR = 0.5
LONG_CONTEXT_FACTOR = 5.0

Prices = Mapping[str, tuple[float, float]]


class BudgetExceeded(RuntimeError):
    pass


class UnknownModelPrice(RuntimeError):
    pass


def model_prices(prices: Prices, model: str) -> tuple[float, float]:
    try:
        return prices[model]
    except KeyError:
        raise UnknownModelPrice(
            f"no price for {model} in LLM_PRICES, so its spend can't be counted against "
            "the daily cap; add it before using this model"
        ) from None


def call_cost(usage: Usage, prices: tuple[float, float], *, batch: bool = False) -> float:
    price_in, price_out = prices
    total_input = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
    rate = LONG_CONTEXT_FACTOR if total_input > MAX_INPUT_TOKENS else 1.0
    input_units = (
        usage.input_tokens
        + CACHE_READ_FACTOR * usage.cache_read_tokens
        + CACHE_WRITE_FACTOR * usage.cache_write_tokens
    )
    cost = (input_units * price_in + usage.output_tokens * price_out) * rate / 1e6
    return cost * (BATCH_FACTOR if batch else 1.0)


def estimate_cost(
    request: LlmRequest, prices: tuple[float, float], *, batch: bool = False
) -> float:
    """Worst case: every input token written to cache, the full max_tokens out."""
    usage = Usage(
        input_tokens=0,
        output_tokens=request.max_tokens,
        cache_write_tokens=request.estimated_input_tokens(),
    )
    return call_cost(usage, prices, batch=batch)


def day_start(now: datetime) -> datetime:
    return datetime.combine(now.astimezone(UTC).date(), time.min, tzinfo=UTC)


def spent_today(session: Session, now: datetime) -> float:
    total = session.scalar(
        select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)).where(
            LlmCall.created_at >= day_start(now)
        )
    )
    return float(total or 0.0)


@dataclass(frozen=True)
class CompanySpend:
    ticker: str
    calls: int
    batch_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float


def spend_by_company(session: Session, ticker: str | None = None) -> list[CompanySpend]:
    """All logged LLM calls, totalled per company (peer ranking counts towards the
    company being researched), most expensive first."""
    query = (
        select(
            Company.ticker,
            func.count(LlmCall.id),
            func.count(LlmCall.id).filter(LlmCall.batch.is_(True)),
            func.coalesce(func.sum(LlmCall.input_tokens), 0),
            func.coalesce(func.sum(LlmCall.output_tokens), 0),
            func.coalesce(func.sum(LlmCall.cost_usd), 0.0),
        )
        .join(Company, Company.id == LlmCall.company_id)
        .group_by(Company.ticker)
        .order_by(func.sum(LlmCall.cost_usd).desc())
    )
    if ticker:
        query = query.where(Company.ticker == ticker.strip().upper())
    return [
        CompanySpend(t, int(c), int(b), int(i), int(o), float(cost))
        for t, c, b, i, o, cost in session.execute(query)
    ]


def check_budget(
    session: Session,
    requests: Iterable[LlmRequest],
    prices: Prices,
    cap_usd: float,
    now: datetime,
    *,
    batch: bool = False,
) -> None:
    estimate = sum(estimate_cost(r, model_prices(prices, r.model), batch=batch) for r in requests)
    spent = spent_today(session, now)
    if spent + estimate > cap_usd:
        raise BudgetExceeded(
            f"Daily LLM budget of ${cap_usd:.2f} reached (${spent:.4f} spent today, this step "
            f"could cost up to ${estimate:.4f}). New research is paused until tomorrow (UTC); "
            "cached results are still shown."
        )
