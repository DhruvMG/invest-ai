"""Runs LLM requests: reuse, spend check, logging.

Every call is logged in `llm_calls` with its tokens, cost and response. A request
already answered (same request hash) is served from that log at no cost, so an
interrupted run picks up where it stopped.

Two modes:
- direct: missing requests are sent one at a time, each checked against the cap;
- collect (batch mode): missing requests are gathered and `PendingCalls` is
  raised; `submit_pending` then sends them as one Message Batch. Running the
  research again reuses the batch's answers and moves to the next step.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from invest_ai.db.models import LlmCall
from invest_ai.research.llm import LlmBackend, LlmError, LlmRequest, LlmResponse
from invest_ai.research.spend import Prices, call_cost, check_budget, model_prices


class PendingCalls(Exception):
    def __init__(self, requests: Sequence[LlmRequest]) -> None:
        super().__init__(f"{len(requests)} LLM requests waiting for a batch")
        self.requests = list(requests)


@dataclass
class CallStats:
    calls: int = 0
    reused: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass
class CallRunner:
    session: Session
    backend: LlmBackend
    prices: Prices
    cap_usd: float
    clock: Callable[[], datetime]
    company_id: int | None = None
    collect: bool = False
    stats: CallStats = field(default_factory=CallStats)
    pending: dict[str, LlmRequest] = field(default_factory=dict)

    def run(self, request: LlmRequest) -> dict[str, Any]:
        return self.run_many([request])[0]

    def run_many(self, requests: Sequence[LlmRequest]) -> list[dict[str, Any]]:
        answers: dict[str, dict[str, Any]] = {}
        missing: dict[str, LlmRequest] = {}
        for request in requests:
            key = request.request_hash
            if key in answers or key in missing:
                continue
            stored = self._stored(key)
            if stored is None:
                missing[key] = request
            else:
                answers[key] = stored
                self.stats.reused += 1
        if missing and self.collect:
            self.pending.update(missing)
            raise PendingCalls(list(missing.values()))
        for key, request in missing.items():
            check_budget(self.session, [request], self.prices, self.cap_usd, self.clock())
            self._end_transaction()
            response = self.backend.complete(request)
            self._record(request, response)
            answers[key] = response.data
        return [answers[r.request_hash] for r in requests]

    def submit_pending(self) -> list[str]:
        """Send the collected requests as one batch. Returns errors, one per failed request."""
        if not self.pending:
            return []
        requests = dict(self.pending)
        check_budget(
            self.session, requests.values(), self.prices, self.cap_usd, self.clock(), batch=True
        )
        self._end_transaction()
        results = self.backend.complete_batch(requests)
        errors = []
        for key, request in requests.items():
            outcome = results.get(key, LlmError("missing from batch results"))
            if isinstance(outcome, LlmError):
                errors.append(f"{request.task}: {outcome}")
            else:
                self._record(request, outcome)
        self.pending.clear()
        return errors

    def _end_transaction(self) -> None:
        """Close the transaction before waiting on the API.

        A batch can take longer than Neon's 5-minute idle-in-transaction timeout,
        which would end the connection. With the transaction closed the connection
        goes back to the pool, and the next query gets a checked one (pre-ping).
        """
        self.session.commit()

    def _stored(self, request_hash: str) -> dict[str, Any] | None:
        response = self.session.scalar(
            select(LlmCall.response)
            .where(LlmCall.request_hash == request_hash, LlmCall.response.is_not(None))
            .order_by(LlmCall.id.desc())
            .limit(1)
        )
        if response is None:
            return None
        data = response.get("data")
        return data if isinstance(data, dict) else None

    def _record(self, request: LlmRequest, response: LlmResponse) -> None:
        usage = response.usage
        cost = call_cost(usage, model_prices(self.prices, request.model), batch=response.batch)
        self.session.add(
            LlmCall(
                company_id=self.company_id,
                task=request.task,
                model=request.model,
                request_hash=request.request_hash,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                batch=response.batch,
                cost_usd=cost,
                response={"data": response.data},
                created_at=self.clock(),
            )
        )
        self.session.commit()
        self.stats.calls += 1
        self.stats.input_tokens += (
            usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
        )
        self.stats.output_tokens += usage.output_tokens
        self.stats.cost_usd += cost
