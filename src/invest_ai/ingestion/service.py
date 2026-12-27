"""`ingest(ticker)`: fetch what is stale, store it, and record the job.

Steps, in order: resolve, filing list, XBRL financials, documents, risk-free
rate, price history and beta, price. Each step reports whether it used stored
data ("cached") or went to the source ("fetched"). The job row records the
current step; a background thread updates its heartbeat every 30 seconds.
Market data and FRED failures are warnings: stored data is kept.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal

from sqlalchemy.orm import Session, sessionmaker

from invest_ai.config import get_settings
from invest_ai.db import repositories as repo
from invest_ai.db.models import Company
from invest_ai.db.session import connect_engine
from invest_ai.financials.normalized import NormalizedFinancials
from invest_ai.financials.xbrl_mapping import normalize
from invest_ai.ingestion.beta import beta_from_closes
from invest_ai.ingestion.filings import (
    OLDER_PAGES_YEARS,
    Filing,
    archive_url,
    filings_complete,
    find_ex99_1,
    foreign_annual_form,
    headers_url,
    merge_older_filings,
    older_filings_pages,
    parse_submissions,
    select_earnings_releases,
    select_primary,
)
from invest_ai.ingestion.freshness import Clock, DataKind, is_fresh, utc_now, xbrl_is_fresh
from invest_ai.ingestion.resolver import TickerDirectory, default_directory
from invest_ai.ingestion.text_extract import html_to_text, split_sections
from invest_ai.sources.fred import FredClient, FredError
from invest_ai.sources.market import (
    MARKET_PROXY,
    MarketData,
    MarketDataError,
    MonthlyClose,
    PriceHistory,
    default_market,
    source_label,
)
from invest_ai.sources.sec_edgar import SecClient, SecError
from invest_ai.storage.s3 import S3Storage, filing_key, raw_key, shared_raw_key, text_key
from invest_ai.valuation.wacc import BetaEstimate

logger = logging.getLogger(__name__)

SOURCE_SUBMISSIONS = "sec_submissions"
SOURCE_COMPANYFACTS = "sec_companyfacts"
SOURCE_MARKET = "yahoo_history"  # name kept for stored rows; the payload records its source
SOURCE_MARKET_PROXY = "market_proxy_history"  # shared by all companies
RF_SERIES = "DGS10"
RF_FIRST_FETCH_YEARS = 5
RF_OVERLAP = timedelta(days=10)  # re-fetch recent days in case FRED revised them
PRICE_HISTORY_YEARS = 6  # 60 complete monthly returns need 61+ months
HEARTBEAT_SECONDS = 30.0

Action = Literal["cached", "fetched", "failed", "skipped"]


class IngestError(RuntimeError):
    pass


@dataclass(frozen=True)
class StepReport:
    step: str
    action: Action
    detail: str


@dataclass
class IngestResult:
    ticker: str
    job_id: int
    company_id: int | None = None
    steps: list[StepReport] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def fetched_anything(self) -> bool:
        return any(s.action == "fetched" for s in self.steps)


@dataclass
class IngestDeps:
    session_factory: Callable[[], Session]
    sec: SecClient
    storage: S3Storage
    market: MarketData
    fred: FredClient | None
    tickers: TickerDirectory
    clock: Clock = utc_now
    heartbeat_seconds: float = HEARTBEAT_SECONDS


def default_deps() -> IngestDeps:
    settings = get_settings()
    engine = connect_engine(settings.require_database_url())
    sec = SecClient.from_settings()
    fred = FredClient.from_settings() if settings.fred_api_key else None
    return IngestDeps(
        session_factory=sessionmaker(bind=engine, expire_on_commit=False),
        sec=sec,
        storage=S3Storage.from_settings(settings),
        market=default_market(),
        fred=fred,
        tickers=default_directory(sec),
    )


class _Heartbeat:
    """Updates the job's heartbeat from a separate session until stopped."""

    def __init__(self, deps: IngestDeps, job_id: int) -> None:
        self._deps = deps
        self._job_id = job_id
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> _Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.wait(self._deps.heartbeat_seconds):
            try:
                with self._deps.session_factory() as session:
                    repo.heartbeat(session, self._job_id, self._deps.clock())
                    session.commit()
            except Exception:  # a missed heartbeat must not kill the job
                logger.exception("heartbeat failed for job %s", self._job_id)


# --- entry point ----------------------------------------------------------------


def ingest(
    ticker: str, deps: IngestDeps, refresh: bool = False, include_documents: bool = True
) -> IngestResult:
    """Ingest one ticker. Peers use `include_documents=False`: financials and
    price only, no documents or price history (SPEC.md peer pipeline, step 6)."""
    with deps.session_factory() as session:
        now = deps.clock()
        repo.fail_stale_jobs(session, now)
        job = repo.create_job(session, ticker, now)
        session.commit()
        result = IngestResult(ticker=ticker.upper(), job_id=job.id)
        run = _Run(deps, session, result, refresh, include_documents)
        with _Heartbeat(deps, job.id):
            try:
                run.all_steps()
            except Exception as exc:
                session.rollback()
                # The company row may have been rolled back with the failed step.
                if (
                    result.company_id is not None
                    and session.get(Company, result.company_id) is None
                ):
                    result.company_id = None
                repo.finish_job(
                    session, job.id, deps.clock(), error=str(exc), company_id=result.company_id
                )
                session.commit()
                raise
        repo.finish_job(session, job.id, deps.clock(), company_id=result.company_id)
        session.commit()
        return result


@dataclass
class _Run:
    deps: IngestDeps
    session: Session
    result: IngestResult
    refresh: bool
    include_documents: bool = True
    company: Company | None = None
    filings: list[Filing] = field(default_factory=list)
    beta: BetaEstimate | None = None
    history_source: str | None = None

    @property
    def now(self) -> datetime:
        return self.deps.clock()

    def report(self, step: str, action: Action, detail: str) -> None:
        self.result.steps.append(StepReport(step, action, detail))

    def begin(self, step: str) -> None:
        repo.set_job_step(self.session, self.result.job_id, step, self.now)
        self.session.commit()

    def all_steps(self) -> None:
        self.begin("resolve")
        entry = self.deps.tickers.resolve(self.result.ticker).exact
        if entry is None:
            raise IngestError(
                f"{self.result.ticker!r} is not a known ticker; use `invest-ai resolve` first"
            )
        action: Action = "fetched" if self.deps.tickers.last_call_fetched else "cached"
        self.report("resolve", action, f"{entry.ticker}: {entry.title} (CIK {entry.cik})")
        self.submissions(entry.ticker, entry.cik)
        self.companyfacts()
        if self.include_documents:
            self.documents()
        else:
            self.report("documents", "skipped", "peer: financials and market data only")
        self.risk_free()
        if self.include_documents:
            self.price_history()
        else:
            self.report("price history", "skipped", "peer: price only (beta is not used)")
        self.price()

    @property
    def company_row(self) -> Company:
        assert self.company is not None
        return self.company

    def store_raw(self, source: str, payload: dict[str, Any]) -> None:
        fetched_at = self.now
        data = json.dumps(payload).encode()
        stored = self.deps.storage.put(
            raw_key(self.company_row.cik, source, fetched_at), data, "application/json"
        )
        repo.add_raw_payload(self.session, self.company_row.id, source, fetched_at, stored)

    def fresh_raw(self, source: str, kind: DataKind) -> dict[str, Any] | None:
        """The stored payload for `source` if it is fresh, read back from S3."""
        if self.company is None or self.refresh:
            return None
        row = repo.latest_raw_payload(self.session, self.company.id, source)
        if row is None or not is_fresh(kind, row.fetched_at, self.now):
            return None
        payload: dict[str, Any] = json.loads(self.deps.storage.get(row.storage_uri))
        return payload

    # --- steps ------------------------------------------------------------------

    def submissions(self, ticker: str, cik: int) -> None:
        self.begin("filing list")
        self.company = repo.get_company(self.session, ticker)
        self.result.company_id = self.company.id if self.company else None
        payload = self.fresh_raw(SOURCE_SUBMISSIONS, DataKind.FILING_LIST)
        action: Action = "cached"
        if payload is None:
            payload = self.deps.sec.submissions(cik)
            since = self.now.date() - timedelta(days=365 * OLDER_PAGES_YEARS)
            for page in older_filings_pages(payload, since):
                payload = merge_older_filings(payload, self.deps.sec.submissions_page(page))
                if filings_complete(payload):
                    break
            action = "fetched"
        profile, self.filings = parse_submissions(payload)
        foreign = foreign_annual_form(self.filings)
        if foreign is not None:
            raise IngestError(
                f"{profile.name} ({ticker}) files {foreign} annual reports as a foreign "
                "company. Only US companies that file 10-K reports are supported."
            )
        if action == "fetched":
            self.company = repo.upsert_company(
                self.session,
                ticker=ticker,
                cik=profile.cik,
                name=profile.name,
                exchange=profile.exchanges[0] if profile.exchanges else None,
                sic=profile.sic,
                sic_description=profile.sic_description,
                fiscal_year_end=profile.fiscal_year_end,
            )
            self.result.company_id = self.company.id
            self.session.commit()  # the company's identity stands even if a later step fails
            self.store_raw(SOURCE_SUBMISSIONS, payload)
        self.session.commit()
        self.report("filing list", action, f"{len(self.filings)} recent filings, SIC {profile.sic}")

    def companyfacts(self) -> None:
        self.begin("financials")
        company = self.company_row
        row = repo.latest_raw_payload(self.session, company.id, SOURCE_COMPANYFACTS)
        accepted = [(f.form, f.accepted_at) for f in self.filings]
        if (
            not self.refresh
            and row is not None
            and xbrl_is_fresh(row.fetched_at, accepted, self.now)
        ):
            facts = repo.count_financial_facts(self.session, company.id)
            self.report(
                "financials", "cached", f"{facts} stored facts, fetched {row.fetched_at:%Y-%m-%d}"
            )
            return
        payload = self.deps.sec.companyfacts(company.cik)
        self.store_raw(SOURCE_COMPANYFACTS, payload)
        normalized = normalize(payload)
        stored = repo.upsert_financial_facts(self.session, company.id, _all_facts(normalized))
        self.session.commit()
        self.result.warnings.extend(f"financials: {w}" for w in normalized.warnings)
        self.report(
            "financials",
            "fetched",
            f"{stored} facts, {len(normalized.fiscal_years)} fiscal years "
            f"({normalized.years_of_history()} with revenue and cash flow)",
        )

    def documents(self) -> None:
        self.begin("documents")
        company = self.company_row
        have = repo.document_accessions(self.session, company.id)
        wanted = [
            *select_primary(self.filings),
            *select_earnings_releases(self.filings, self.now.date()),
        ]
        new = [f for f in wanted if f.accession not in have]
        added = 0
        for filing in new:
            try:
                self._ingest_document(filing)
                self.session.commit()
                added += 1
            except (SecError, ValueError) as exc:
                self.session.rollback()
                self.result.warnings.append(f"documents: {filing.form} {filing.accession}: {exc}")
        detail = f"{added} new, {len(wanted) - len(new)} already stored"
        if len(new) > added:
            detail += f", {len(new) - added} failed"
        self.report("documents", "fetched" if new else "cached", detail)

    def _ingest_document(self, filing: Filing) -> None:
        company = self.company_row
        document = filing.primary_document
        if filing.form == "8-K":
            headers = self.deps.sec.get_bytes(headers_url(company.cik, filing.accession))
            found = find_ex99_1(headers.decode("latin-1"))
            if found is None:
                raise ValueError("no Exhibit 99.1 in the filing index")
            document = found
        url = archive_url(company.cik, filing.accession, document)
        raw = self.deps.sec.get_bytes(url)
        stored = self.deps.storage.put(
            filing_key(company.cik, filing.form, filing.accession, document), raw, "text/html"
        )
        text = html_to_text(raw)
        sections = split_sections(text, filing.form)
        text_obj = self.deps.storage.put(
            text_key(company.cik, filing.accession), text.encode(), "text/plain; charset=utf-8"
        )
        repo.add_document(
            self.session,
            company_id=company.id,
            accession=filing.accession,
            form=filing.form,
            filed_at=filing.filed,
            period_of_report=filing.report_date,
            item_codes=filing.items or None,
            source_url=url,
            storage_uri=stored.uri,
            text_uri=text_obj.uri,
            sha256=stored.sha256,
            sections={s.key: s.as_json() for s in sections},
        )

    def risk_free(self) -> None:
        self.begin("risk-free rate")
        last_fetch = repo.latest_risk_free_fetch(self.session, RF_SERIES)
        if not self.refresh and is_fresh(DataKind.RISK_FREE, last_fetch, self.now):
            self.report(
                "risk-free rate", "cached", f"FRED {RF_SERIES}, fetched {last_fetch:%Y-%m-%d}"
            )
            return
        if self.deps.fred is None:
            self._rf_failed("FRED_API_KEY is not set")
            return
        latest = repo.latest_risk_free_date(self.session, RF_SERIES)
        start = (
            latest - RF_OVERLAP
            if latest
            else self.now.date().replace(year=self.now.year - RF_FIRST_FETCH_YEARS)
        )
        try:
            observations = self.deps.fred.observations(start, RF_SERIES)
        except FredError as exc:
            self._rf_failed(str(exc))
            return
        count = repo.upsert_risk_free_rates(
            self.session, RF_SERIES, [(o.day, o.value) for o in observations], self.now
        )
        self.session.commit()
        newest = max((o.day for o in observations), default=None)
        self.report(
            "risk-free rate", "fetched", f"{count} {RF_SERIES} observations, latest {newest}"
        )

    def _rf_failed(self, reason: str) -> None:
        self.result.warnings.append(f"risk-free rate: {reason}; keeping stored rates")
        self.report("risk-free rate", "failed", reason)

    def price_history(self) -> None:
        self.begin("price history")
        payload = self.fresh_raw(SOURCE_MARKET, DataKind.PRICE_HISTORY)
        if payload is not None:
            # Work the beta out again (no network): a new price row needs it, and an
            # earlier run may have stored this history without ever saving a price.
            stored_stock = _closes_from_json(payload["closes"])
            stored_market = _closes_from_json(payload["market_closes"])
            self.beta = beta_from_closes(stored_stock, stored_market, self.now.date())
            self.history_source = str(payload.get("source", "yahoo"))
            self.report("price history", "cached", "monthly closes and beta are fresh")
            return
        ticker = self.company_row.ticker
        try:
            stock = self.deps.market.history(ticker, PRICE_HISTORY_YEARS)
            market, market_source = self.market_proxy_closes()
        except MarketDataError as exc:
            self.result.warnings.append(f"price history: {exc}; keeping stored beta")
            self.report("price history", "failed", str(exc))
            return
        self.beta = beta_from_closes(stock.closes, market, self.now.date())
        self.history_source = stock.source
        self.store_raw(
            SOURCE_MARKET,
            {
                "ticker": ticker,
                "source": stock.source,
                "closes": _closes_json(stock.closes),
                "market_proxy": MARKET_PROXY,
                "market_source": market_source,
                "market_closes": _closes_json(market),
                "dividends": [[d.paid.isoformat(), d.amount] for d in stock.dividends],
            },
        )
        snapshot = repo.latest_market_snapshot(self.session, self.company_row.id)
        if snapshot is not None:  # the price may still be fresh: update its beta
            self._apply_beta(snapshot)
        self.session.commit()
        self.result.warnings.extend(f"beta: {flag}" for flag in self.beta.flags)
        self.report(
            "price history",
            "fetched",
            f"{len(stock.closes)} monthly closes from {source_label(stock.source)}; "
            f"beta {self.beta.adjusted.value:.2f}",
        )

    def market_proxy_closes(self) -> tuple[list[MonthlyClose], str]:
        """SPY's monthly closes, shared by every company for 7 days."""
        row = repo.latest_raw_payload(self.session, None, SOURCE_MARKET_PROXY)
        if (
            not self.refresh
            and row is not None
            and is_fresh(DataKind.PRICE_HISTORY, row.fetched_at, self.now)
        ):
            payload = json.loads(self.deps.storage.get(row.storage_uri))
            return _closes_from_json(payload["closes"]), str(payload["source"])
        history: PriceHistory = self.deps.market.history(MARKET_PROXY, PRICE_HISTORY_YEARS)
        fetched_at = self.now
        stored = self.deps.storage.put(
            shared_raw_key(SOURCE_MARKET_PROXY, fetched_at),
            json.dumps(
                {
                    "ticker": MARKET_PROXY,
                    "source": history.source,
                    "closes": _closes_json(history.closes),
                }
            ).encode(),
            "application/json",
        )
        repo.add_raw_payload(self.session, None, SOURCE_MARKET_PROXY, fetched_at, stored)
        return history.closes, history.source

    def _apply_beta(self, snapshot: Any) -> None:
        assert self.beta is not None
        snapshot.beta_raw = self.beta.raw
        snapshot.beta_adjusted = self.beta.adjusted.value
        note = self.beta.adjusted.note
        if self.history_source is not None:
            note = f"{note}; prices from {source_label(self.history_source)}"
        snapshot.beta_note = note

    def price(self) -> None:
        self.begin("price")
        company = self.company_row
        latest = repo.latest_market_snapshot(self.session, company.id)
        if (
            not self.refresh
            and latest is not None
            and is_fresh(DataKind.PRICE, latest.as_of, self.now)
        ):
            self.report(
                "price", "cached", f"{latest.price:.2f}, fetched {latest.as_of:%Y-%m-%d %H:%M}"
            )
            return
        try:
            quote = self.deps.market.quote(company.ticker)
        except MarketDataError as exc:
            kept = (
                f"using stored price {latest.price:.2f} from {latest.as_of:%Y-%m-%d}"
                if latest
                else "no stored price"
            )
            self.result.warnings.append(f"price: {exc}; {kept}")
            self.report("price", "failed", str(exc))
            return
        snapshot = repo.add_market_snapshot(
            self.session,
            company_id=company.id,
            as_of=self.now,
            quoted_at=quote.as_of,
            price=quote.price,
            shares_outstanding=quote.shares_outstanding,
            market_cap=quote.market_cap,
            beta_raw=latest.beta_raw if latest else None,
            beta_adjusted=latest.beta_adjusted if latest else None,
            beta_note=latest.beta_note if latest else None,
            price_source=quote.source,
        )
        if self.beta is not None:
            self._apply_beta(snapshot)
        self.session.commit()
        currency = f" {quote.currency}" if quote.currency else ""
        self.report(
            "price", "fetched", f"{quote.price:.2f}{currency} from {source_label(quote.source)}"
        )


def _all_facts(normalized: NormalizedFinancials) -> list[Any]:
    annual = [f for values in normalized.annual.values() for f in values.values()]
    quarterly = [f for values in normalized.quarterly.values() for f in values]
    return annual + quarterly


def _closes_json(closes: list[MonthlyClose]) -> list[list[Any]]:
    return [[c.month.isoformat(), c.close] for c in closes]


def _closes_from_json(rows: list[list[Any]]) -> list[MonthlyClose]:
    return [MonthlyClose(date.fromisoformat(month), float(close)) for month, close in rows]


def latest_rate_on(session: Session, day: date) -> tuple[date, float] | None:
    """The stored DGS10 rate for a valuation date (the last observation on or before it)."""
    row = repo.risk_free_rate_on(session, RF_SERIES, day)
    return (row.observation_date, row.value) if row else None
