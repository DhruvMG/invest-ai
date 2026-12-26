"""Research end to end with a fake LLM: citation checks, cache, peers, explainer,
daily cap and batch mode. SEC, S3 and Yahoo are mocked; no API calls."""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
import respx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from invest_ai.config import Settings
from invest_ai.db.models import Company, LlmCall, Peer, ResearchOutput
from invest_ai.ingestion.service import IngestDeps, ingest
from invest_ai.ingestion.valuation_inputs import NotIngestedError
from invest_ai.research.llm import LlmError, LlmRequest, LlmResponse, Tool, Usage
from invest_ai.research.peers import PeerSources
from invest_ai.research.runner import CallRunner, PendingCalls
from invest_ai.research.service import ResearchDeps, research, validate_peer
from invest_ai.research.tasks import ResearchContext
from tests.integration.mocks import ARCHIVE, submissions

ACC = "0000320193-26-000100"
COMPETITION = "We compete with Coca-Cola Co, NVIDIA Corp and Microsoft Corp in some markets."
SERVICES = "Services revenue comes from advertising, the App Store and cloud services."
SUPPLY = "The Company depends on outsourcing partners located primarily in Asia."
DEMAND = "Net sales rose because demand for iPhone was strong in every region."
FILLER = "This sentence is filler that makes each section long enough to be real text."

RICH_10K = (
    "<html><body><p>Item 1. Business</p>"
    f"<p>{SERVICES}</p><p>{COMPETITION}</p>{f'<p>{FILLER}</p>' * 30}"
    "<p>Item 1A. Risk Factors</p>"
    f"<p>{SUPPLY}</p>{f'<p>{FILLER}</p>' * 30}"
    "<p>Item 7. Management's Discussion and Analysis</p>"
    f"<p>{DEMAND}</p>{f'<p>{FILLER}</p>' * 30}"
    "<p>Item 8. Financial Statements</p></body></html>"
)


OLD_ACC = "0000320193-25-000079"
AI_RISK = "The Company's use of artificial intelligence may expose it to new legal claims."
CRYPTO_RISK = "The Company holds digital assets whose value may fall sharply at any time."


def ten_k(risks: list[str]) -> str:
    risk_text = "".join(f"<p>{r}</p>" for r in risks)
    return (
        "<html><body><p>Item 1. Business</p>"
        f"<p>{SERVICES}</p><p>{COMPETITION}</p>{f'<p>{FILLER}</p>' * 30}"
        f"<p>Item 1A. Risk Factors</p>{risk_text}{f'<p>{FILLER}</p>' * 30}"
        "<p>Item 7. Management's Discussion and Analysis</p>"
        f"<p>{DEMAND}</p>{f'<p>{FILLER}</p>' * 30}"
        "<p>Item 8. Financial Statements</p></body></html>"
    )


def cite(section: str, quote: str) -> list[dict[str, str]]:
    return [{"accession": ACC, "section": section, "quote": quote}]


def answer(request: LlmRequest) -> dict[str, Any]:
    """Canned replies by tool. Each claims task has one fabricated quote."""
    tool = request.tool.name
    if tool == "record_profile":
        return {
            "claims": [
                {
                    "topic": "business_model",
                    "claim": "Services earn fees.",
                    "citations": cite("item_1", SERVICES),
                },
                {
                    "topic": "customers",
                    "claim": "Sells to governments.",
                    "citations": cite("item_1", "The Company sells mainly to governments."),
                },
            ]
        }
    if tool == "record_main_risks":
        return {
            "risks": [
                {
                    "title": "Supply",
                    "claim": "Relies on Asian partners.",
                    "citations": cite("item_1a", SUPPLY),
                }
            ]
        }
    if tool == "record_risk_changes":
        return {
            "changes": [
                {
                    "change": "added",
                    "claim": "A new AI risk.",
                    "citations": cite("item_1a", AI_RISK),
                },
                {
                    "change": "removed",
                    "claim": "Digital assets risk dropped.",
                    "citations": [
                        {"accession": OLD_ACC, "section": "item_1a", "quote": CRYPTO_RISK}
                    ],
                },
            ]
        }
    if tool == "record_themes":
        return {
            "findings": [
                {
                    "kind": "theme",
                    "title": "Demand",
                    "claim": "Demand was strong.",
                    "citations": cite("item_7", DEMAND),
                }
            ]
        }
    if tool == "record_competitors":
        return {
            "competitors": [
                {"name": name, "citations": cite("item_1", COMPETITION)}
                for name in ("Coca-Cola Co", "NVIDIA Corp", "Microsoft Corp")
            ]
        }
    if tool == "record_peers":
        return {
            "peers": [
                {"ticker": "KO", "reason": "Consumer brand.", "sources": ["10-K", "SIC"]},
                {"ticker": "NVDA", "reason": "Chips.", "sources": ["10-K"]},
                {"ticker": "MSFT", "reason": "Software.", "sources": ["10-K"]},
                {"ticker": "ZZZZ", "reason": "Not a candidate.", "sources": ["10-K"]},
            ]
        }
    if tool == "record_explanation":
        return {
            "paragraphs": ["Several methods were tried. The base value is 123456.78 per share."]
        }
    raise AssertionError(f"unexpected tool {tool}")


class FakeBackend:
    def __init__(self, respond: Callable[[LlmRequest], dict[str, Any]] = answer) -> None:
        self.respond = respond
        self.requests: list[LlmRequest] = []
        self.batches: list[int] = []

    def complete(self, request: LlmRequest) -> LlmResponse:
        self.requests.append(request)
        return LlmResponse(self.respond(request), Usage(2_000, 300))

    def complete_batch(
        self, requests: Mapping[str, LlmRequest]
    ) -> dict[str, LlmResponse | LlmError]:
        self.batches.append(len(requests))
        return {
            key: LlmResponse(self.respond(r), Usage(2_000, 300), batch=True)
            for key, r in requests.items()
        }


@pytest.fixture
def ingested(deps: IngestDeps, sec_mock: respx.MockRouter) -> IngestDeps:
    sec_mock.routes["10k"].respond(text=RICH_10K)
    ingest("AAPL", deps)
    return deps


def peer_sources(deps: IngestDeps) -> Callable[[ResearchContext], PeerSources]:
    def build(ctx: ResearchContext) -> PeerSources:
        return PeerSources(
            entries=deps.tickers.entries,
            companies_by_sic=lambda sic: [21344],  # KO, as if it shared Apple's SIC
            public_float=lambda: {21344: 250e9},
            full_text_filers=lambda name, cik: [],
            validate=lambda ticker: validate_peer(ticker, deps),
            target_size=None,
        )

    return build


def research_deps(deps: IngestDeps, backend: FakeBackend, **settings: Any) -> ResearchDeps:
    return ResearchDeps(
        deps, backend, Settings(_env_file=None, **settings), peer_sources=peer_sources(deps)
    )


def output(session: Session, kind: str) -> ResearchOutput:
    return session.scalars(select(ResearchOutput).where(ResearchOutput.kind == kind)).one()


def test_research_needs_an_ingested_company(deps: IngestDeps) -> None:
    with pytest.raises(NotIngestedError, match="AAPL has not been ingested"):
        research("AAPL", research_deps(deps, FakeBackend()))


def test_full_research_checks_citations_and_saves_everything(
    ingested: IngestDeps, session: Session
) -> None:
    backend = FakeBackend()

    report = research("aapl", research_deps(ingested, backend))

    assert [(t.kind, t.action) for t in report.tasks] == [
        ("profile", "ran"),
        ("risks", "ran"),
        ("themes", "ran"),
        ("peers", "ran"),
        ("explainer", "ran"),
    ]
    # Profile: one of two claims had a fabricated quote, so it was re-run once
    # (same answer) and saved with half its claims and a "partially verified" badge.
    profile = output(session, "profile")
    assert [c["claim"] for c in profile.output["claims"]] == ["Services earn fees."]
    assert profile.citations_valid == 0.5
    assert profile.output["badge"] == "partially verified"
    retries = [r for r in backend.requests if r.tool.name == "record_profile"]
    assert len(retries) == 2 and "previous answer" in retries[1].prompt

    risks = output(session, "risks")
    assert risks.output["mode"] == "first_disclosure"
    assert risks.output["note"] == "first annual disclosure; no year-on-year comparison yet"
    assert output(session, "themes").citations_valid == 1.0

    peers = output(session, "peers").output
    assert peers["dropped_not_candidates"] == ["ZZZZ"]  # the ranker can't add companies
    status = {p["ticker"]: p["validated"] for p in peers["peers"]}
    assert status == {"KO": True, "NVDA": True, "MSFT": False}  # MSFT can't be ingested
    saved = session.execute(
        select(Company.ticker, Peer.rank, Peer.validated)
        .join(Peer, Peer.peer_company_id == Company.id)
        .order_by(Company.ticker)
    ).all()
    assert [tuple(r) for r in saved] == [("KO", 1, True), ("NVDA", 2, True)]

    explanation = output(session, "explainer").output
    assert explanation["paragraphs"] == ["Several methods were tried."]
    assert explanation["sentences_removed"] == ["The base value is 123456.78 per share."]

    calls = session.scalar(select(func.count()).select_from(LlmCall))
    assert calls == len(backend.requests) == report.stats.calls
    assert report.stats.cost_usd == pytest.approx(calls * (2_000 * 0.10 + 300 * 0.50) / 1e6)


def test_second_run_is_a_cache_hit_with_no_llm_calls(ingested: IngestDeps) -> None:
    research("AAPL", research_deps(ingested, FakeBackend()))
    again = FakeBackend()

    report = research("AAPL", research_deps(ingested, again))

    assert again.requests == []
    assert {t.action for t in report.tasks} == {"cached"}


def test_only_runs_the_named_tasks(ingested: IngestDeps) -> None:
    report = research("AAPL", research_deps(ingested, FakeBackend()), only=["themes"])
    assert [t.kind for t in report.tasks] == ["themes"]
    with pytest.raises(ValueError, match="unknown research task"):
        research("AAPL", research_deps(ingested, FakeBackend()), only=["valuation"])


def test_daily_cap_stops_new_research(ingested: IngestDeps, session: Session) -> None:
    session.add(
        LlmCall(
            task="profile",
            model="claude-haiku-5-5",
            request_hash="x",
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_write_tokens=0,
            batch=False,
            cost_usd=0.999,
            created_at=ingested.clock(),
        )
    )
    session.commit()
    backend = FakeBackend()

    report = research("AAPL", research_deps(ingested, backend, llm_daily_budget_usd=1.0))

    assert backend.requests == []
    assert report.stopped is not None and "Daily LLM budget of $1.00 reached" in report.stopped
    assert [t.kind for t in report.tasks] == ["profile"]


def test_model_without_a_price_is_refused(ingested: IngestDeps) -> None:
    backend = FakeBackend()
    report = research(
        "AAPL", research_deps(ingested, backend, llm_model="claude-sonnet-5-5"), only=["profile"]
    )
    assert backend.requests == []
    assert report.stopped is not None and "no price for claude-sonnet-5-5" in report.stopped


def test_batch_mode_runs_in_rounds(ingested: IngestDeps, session: Session) -> None:
    backend = FakeBackend()

    report = research("AAPL", research_deps(ingested, backend), batch=True)

    assert backend.requests == []  # nothing went out one at a time
    assert report.batch_rounds == len(backend.batches) >= 3  # extract, re-run/rank, explainer
    assert {t.action for t in report.tasks} <= {"ran", "cached"}
    assert session.scalar(select(func.count()).where(LlmCall.batch.is_(True))) == sum(
        backend.batches
    )
    assert output(session, "peers").output["peers"][0]["ticker"] == "KO"


def test_risk_changes_compare_the_last_two_10ks(
    deps: IngestDeps, sec_mock: respx.MockRouter, session: Session
) -> None:
    payload = submissions()
    recent = payload["filings"]["recent"]
    for column, value in {
        "accessionNumber": OLD_ACC,
        "form": "10-K",
        "filingDate": "2025-10-31",
        "reportDate": "",
        "acceptanceDateTime": "2025-10-31T20:00:00.000Z",
        "items": "",
        "primaryDocument": "aapl-10k-2025.htm",
    }.items():
        recent[column].append(value)
    sec_mock.routes["submissions"].respond(json=payload)
    sec_mock.routes["10k"].respond(text=ten_k([SUPPLY, AI_RISK]))
    sec_mock.get(f"{ARCHIVE}/000032019325000079/aapl-10k-2025.htm").respond(
        text=ten_k([SUPPLY, CRYPTO_RISK])
    )
    ingest("AAPL", deps)
    backend = FakeBackend()

    research("AAPL", research_deps(deps, backend), only=["risks"])

    risks = output(session, "risks").output
    assert (risks["mode"], risks["newer"], risks["older"]) == ("comparison", ACC, OLD_ACC)
    assert (risks["paragraphs_added"], risks["paragraphs_removed"]) == (1, 1)
    assert [c["change"] for c in risks["changes"]] == ["added", "removed"]
    (request,) = backend.requests
    assert AI_RISK in request.prompt and CRYPTO_RISK in request.prompt
    assert SUPPLY not in request.prompt  # unchanged paragraphs are not sent


def test_a_failing_candidate_source_is_noted_not_fatal(
    ingested: IngestDeps, session: Session
) -> None:
    from invest_ai.sources.sec_edgar import SecError

    def failing_search(name: str, cik: int) -> list[int]:
        raise SecError("SEC request failed: 500 Internal Server Error")

    def build(ctx: ResearchContext) -> PeerSources:
        sources = peer_sources(ingested)(ctx)
        sources.full_text_filers = failing_search
        return sources

    deps = ResearchDeps(ingested, FakeBackend(), Settings(_env_file=None), peer_sources=build)
    report = research("AAPL", deps, only=["peers"])

    assert [(t.kind, t.action) for t in report.tasks] == [("peers", "ran")]
    peers = output(session, "peers").output
    assert peers["source_notes"] == [
        "full-text search unavailable: SEC request failed: 500 Internal Server Error"
    ]
    assert [p["ticker"] for p in peers["peers"] if p["validated"]] == ["KO", "NVDA"]


def test_spend_is_totalled_per_company(ingested: IngestDeps, session: Session) -> None:
    from invest_ai.research.spend import spend_by_company

    report = research("AAPL", research_deps(ingested, FakeBackend()))

    rows = spend_by_company(session)
    assert [r.ticker for r in rows] == ["AAPL"]  # peer ranking counts towards AAPL
    assert rows[0].calls == report.stats.calls and rows[0].batch_calls == 0
    assert rows[0].cost_usd == pytest.approx(report.stats.cost_usd)
    assert spend_by_company(session, "ko") == []


class TransactionProbe(FakeBackend):
    """Records whether the session held a transaction open while waiting on the API.

    Neon ends a connection idle in a transaction for 5 minutes, and a batch can
    take longer than that, so no transaction may be open during a call.
    """

    def __init__(self, session: Session) -> None:
        super().__init__(lambda request: {})
        self.session = session
        self.open_during_call: list[bool] = []

    def complete(self, request: LlmRequest) -> LlmResponse:
        self.open_during_call.append(self.session.in_transaction())
        return super().complete(request)

    def complete_batch(
        self, requests: Mapping[str, LlmRequest]
    ) -> dict[str, LlmResponse | LlmError]:
        self.open_during_call.append(self.session.in_transaction())
        return super().complete_batch(requests)


def probe_request(prompt: str) -> LlmRequest:
    tool = Tool("record", "Record the answer.", {"type": "object", "properties": {}})
    return LlmRequest("profile", "claude-haiku-5-5", "System rules.", prompt, tool, 1000)


@pytest.mark.parametrize("collect", [False, True])
def test_no_transaction_is_open_while_waiting_on_the_api(
    session_factory: Callable[[], Session], collect: bool
) -> None:
    with session_factory() as runner_session:
        backend = TransactionProbe(runner_session)
        runner = CallRunner(
            session=runner_session,
            backend=backend,
            prices=Settings(_env_file=None).llm_prices,
            cap_usd=1.0,
            clock=lambda: datetime(2026, 12, 26, tzinfo=UTC),
            collect=collect,
        )
        requests = [probe_request("first"), probe_request("second")]
        if collect:
            with pytest.raises(PendingCalls):
                runner.run_many(requests)
            assert runner.submit_pending() == []
        else:
            runner.run_many(requests)

    assert backend.open_during_call  # the API was called
    assert not any(backend.open_during_call)
