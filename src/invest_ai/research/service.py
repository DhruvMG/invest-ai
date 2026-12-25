"""`research(ticker)`: run the LLM research tasks for a stored company.

Order: business profile, risk-factor changes, management themes, peers, then
the valuation explainer. When the peer set changes, the company is valued
again so the multiples use it, and the explainer reads that run.

Each task first looks up `research_outputs`; a hit makes no LLM calls. With
`batch=True` the requests of each round go out as one Message Batch (half
price, can take hours); rounds repeat until every task is done, because later
steps (combining chunks, ranking peers, the explainer) need earlier answers.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from invest_ai.config import Settings, get_settings
from invest_ai.db import repositories as repo
from invest_ai.db.models import Company, ValuationRunRow
from invest_ai.financials.normalized import LineItem
from invest_ai.ingestion.service import IngestDeps, ingest
from invest_ai.ingestion.valuation_inputs import NotIngestedError, load_financials, value
from invest_ai.research import explainer, peers, profile, risks, themes
from invest_ai.research.cache import cached_output, save_output
from invest_ai.research.llm import LlmBackend, LlmError
from invest_ai.research.runner import CallRunner, CallStats, PendingCalls
from invest_ai.research.spend import BudgetExceeded, UnknownModelPrice
from invest_ai.research.tasks import ResearchContext, TaskPlan
from invest_ai.sources.edgar_search import companies_by_sic, full_text_filers, public_float
from invest_ai.sources.sec_edgar import SecError

KINDS = ("profile", "risks", "themes", "peers", "explainer")
MAX_BATCH_ROUNDS = 6

Action = Literal["cached", "ran", "waiting", "skipped", "failed"]


@dataclass(frozen=True)
class TaskReport:
    kind: str
    action: Action
    detail: str = ""
    citations_valid: float | None = None


@dataclass
class ResearchReport:
    ticker: str
    tasks: list[TaskReport] = field(default_factory=list)
    stats: CallStats = field(default_factory=CallStats)
    batch_rounds: int = 0
    batch_errors: list[str] = field(default_factory=list)
    stopped: str | None = None  # why research stopped early (the daily cap)


@dataclass
class ResearchDeps:
    ingest: IngestDeps
    backend: LlmBackend
    settings: Settings = field(default_factory=get_settings)
    peer_sources: Callable[[ResearchContext], peers.PeerSources] | None = None


def validate_peer(ticker: str, deps: IngestDeps) -> str | None:
    """None if the peer can be used for multiples, else why not."""
    try:
        ingest(ticker, deps, include_documents=False)
        with deps.session_factory() as session:
            company = repo.get_company(session, ticker)
            if company is None:
                return "not found after ingestion"
            financials = load_financials(session, deps.storage, company)
    except Exception as exc:
        return f"could not ingest: {exc}"[:300]
    if not any(item in financials.ttm for item in (LineItem.REVENUE, LineItem.NET_INCOME)):
        return "no XBRL financials"
    return None


def default_peer_sources(deps: IngestDeps) -> Callable[[ResearchContext], peers.PeerSources]:
    def build(ctx: ResearchContext) -> peers.PeerSources:
        snapshot = repo.latest_market_snapshot(ctx.session, ctx.company.id)
        target = None
        if snapshot and snapshot.shares_outstanding:
            target = snapshot.price * snapshot.shares_outstanding
        return peers.PeerSources(
            entries=deps.tickers.entries,
            companies_by_sic=lambda sic: companies_by_sic(deps.sec, sic),
            public_float=lambda: public_float(deps.sec, ctx.today),
            full_text_filers=lambda name, cik: full_text_filers(deps.sec, name, cik, ctx.today),
            validate=lambda ticker: validate_peer(ticker, deps),
            target_size=target,
        )

    return build


def latest_run(session: Session, company_id: int) -> ValuationRunRow | None:
    return session.scalar(
        select(ValuationRunRow)
        .where(ValuationRunRow.company_id == company_id)
        .order_by(ValuationRunRow.created_at.desc(), ValuationRunRow.id.desc())
        .limit(1)
    )


def _profile_text(ctx: ResearchContext, plan: TaskPlan | None) -> str:
    if plan is None:
        return ""
    row = cached_output(ctx.session, ctx.company.id, plan)
    claims = row.output.get("claims", []) if row else []
    return " ".join(str(c.get("claim", "")) for c in claims)


class _Round:
    def __init__(self, ctx: ResearchContext, deps: ResearchDeps, wanted: Collection[str]) -> None:
        self.ctx = ctx
        self.deps = deps
        self.wanted = wanted
        self.reports: list[TaskReport] = []
        self.stopped: str | None = None

    def run(self, kind: str, plan: TaskPlan | None) -> Action:
        if plan is None:
            self.reports.append(TaskReport(kind, "skipped", "no source sections in stored filings"))
            return "skipped"
        hit = cached_output(self.ctx.session, self.ctx.company.id, plan)
        if hit is not None:
            self.reports.append(TaskReport(kind, "cached", "", hit.citations_valid))
            return "cached"
        try:
            result = plan.execute()
        except PendingCalls as pending:
            self.reports.append(
                TaskReport(kind, "waiting", f"{len(pending.requests)} requests for the batch")
            )
            return "waiting"
        except (BudgetExceeded, UnknownModelPrice) as exc:
            self.ctx.session.rollback()
            self.stopped = str(exc)
            self.reports.append(TaskReport(kind, "failed", str(exc)))
            return "failed"
        except (LlmError, SecError) as exc:
            self.ctx.session.rollback()
            self.reports.append(TaskReport(kind, "failed", str(exc)[:300]))
            return "failed"
        save_output(self.ctx.session, self.ctx.company.id, plan, result)
        self.reports.append(TaskReport(kind, "ran", "", result.citations_valid))
        return "ran"

    def all(self) -> None:
        ctx = self.ctx
        profile_plan = profile.plan(ctx)
        plans: dict[str, Callable[[], TaskPlan | None]] = {
            "profile": lambda: profile_plan,
            "risks": lambda: risks.plan(ctx),
            "themes": lambda: themes.plan(ctx),
        }
        for kind in ("profile", "risks", "themes"):
            if kind in self.wanted and self.stopped is None:
                self.run(kind, plans[kind]())

        peers_action: Action = "skipped"
        if "peers" in self.wanted and self.stopped is None:
            build = self.deps.peer_sources or default_peer_sources(self.deps.ingest)
            plan = peers.plan(ctx, build(ctx), _profile_text(ctx, profile_plan))
            peers_action = self.run("peers", plan)

        if "explainer" in self.wanted and self.stopped is None:
            if peers_action == "waiting":
                self.reports.append(TaskReport("explainer", "waiting", "needs the peer set first"))
                return
            run = latest_run(ctx.session, ctx.company.id)
            if peers_action == "ran" or run is None:
                value(ctx.company.ticker, self.deps.ingest, ctx.today)
                ctx.session.expire_all()
                run = latest_run(ctx.session, ctx.company.id)
            if run is None:  # pragma: no cover - value() always saves a run
                self.reports.append(TaskReport("explainer", "skipped", "no valuation run"))
                return
            self.run("explainer", explainer.plan(ctx, run.results))


def research(
    ticker: str,
    deps: ResearchDeps,
    *,
    only: Collection[str] | None = None,
    batch: bool = False,
    today: date | None = None,
    on_round: Callable[[int, int], None] | None = None,
) -> ResearchReport:
    ticker = ticker.strip().upper()
    wanted = set(only or KINDS)
    unknown = wanted - set(KINDS)
    if unknown:
        raise ValueError(f"unknown research task(s): {', '.join(sorted(unknown))}")
    report = ResearchReport(ticker)
    settings = deps.settings
    with deps.ingest.session_factory() as session:
        company: Company | None = repo.get_company(session, ticker)
        if company is None:
            raise NotIngestedError(
                f"{ticker} has not been ingested; run `invest-ai ingest {ticker}`"
            )
        runner = CallRunner(
            session=session,
            backend=deps.backend,
            prices=settings.llm_prices,
            cap_usd=settings.llm_daily_budget_usd,
            clock=deps.ingest.clock,
            company_id=company.id,
            collect=batch,
        )
        ctx = ResearchContext(
            session=session,
            storage=deps.ingest.storage,
            runner=runner,
            settings=settings,
            company=company,
            today=today or deps.ingest.clock().date(),
        )
        for _ in range(MAX_BATCH_ROUNDS if batch else 1):
            current = _Round(ctx, deps, wanted)
            current.all()
            report.tasks = current.reports
            report.stopped = current.stopped
            if not (batch and runner.pending) or current.stopped:
                break
            report.batch_rounds += 1
            if on_round is not None:
                on_round(report.batch_rounds, len(runner.pending))
            try:
                report.batch_errors += runner.submit_pending()
            except (BudgetExceeded, UnknownModelPrice) as exc:
                report.stopped = str(exc)
                break
        report.stats = runner.stats
    return report
