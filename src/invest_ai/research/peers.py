"""Peer pipeline (SPEC.md "Peer pipeline").

1. Named competitors: the LLM lists companies the 10-K's Item 1 names as
   competitors, each with a checked quote; names are matched to tickers.
2. Same industry: companies with the same 4-digit SIC code (3-digit if fewer
   than 5), ranked by closeness of public float to the company's size.
3. Named by others: filers of recent 10-Ks that mention the company near
   "competitors" (EDGAR full-text search).
4. Rank: the LLM picks up to 10 peers from the candidates only (anything else is
   dropped), leaving out candidates that aren't comparable even if fewer than 5 remain.
5. Validate: each peer is ingested (financials and market data, no documents)
   and must have XBRL financials; the rest are dropped.
6. Validated peers are saved to `peers` for the multiples method.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from invest_ai.db import repositories as repo
from invest_ai.db.models import Peer
from invest_ai.ingestion.resolver import TickerEntry, resolve
from invest_ai.research.llm import Tool
from invest_ai.research.profile import business_sections
from invest_ai.research.prompt_files import versions
from invest_ai.research.sections import (
    chunk_sections,
    fingerprint,
    pack_chunks,
    render_chunks,
    section_texts,
)
from invest_ai.research.tasks import (
    RequestMaker,
    ResearchContext,
    Tally,
    TaskPlan,
    TaskResult,
    build_request,
    checked_calls,
    item_schema,
    list_tool,
    retry_block,
)
from invest_ai.sources.sec_edgar import SecError

KIND = "peers"
SOURCE_10K = "10-K"
SOURCE_SIC = "SIC"
SOURCE_FULL_TEXT = "full-text"
SOURCES = [SOURCE_10K, SOURCE_SIC, SOURCE_FULL_TEXT]
MIN_PEERS = 5
MAX_PEERS = 10
MIN_SIC_CANDIDATES = 5
SIC_CANDIDATES = 10
FULL_TEXT_CANDIDATES = 10
NAME_MATCH_MIN = 90.0

COMPETITORS_TOOL = list_tool(
    "record_competitors",
    "Record the companies the filing names as competitors, each with a quote naming it.",
    "competitors",
    item_schema(claim_field="name"),
)
RANK_TOOL = Tool(
    "record_peers",
    "Record the chosen peers, best first.",
    {
        "type": "object",
        "properties": {
            "peers": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ticker": {"type": "string"},
                        "reason": {"type": "string"},
                        "sources": {"type": "array", "items": {"type": "string", "enum": SOURCES}},
                    },
                    "required": ["ticker", "reason", "sources"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["peers"],
        "additionalProperties": False,
    },
)

_NAME_SUFFIX = re.compile(
    r"[,.]|\b(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|pbc|holdings?|"
    r"group|the|n\.?v|s\.?a|ag|llc|lp)\b",
    re.IGNORECASE,
)


@dataclass
class Candidate:
    cik: int
    ticker: str
    name: str
    sources: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)

    def add(self, source: str, evidence: str) -> None:
        if source not in self.sources:
            self.sources.append(source)
        if evidence not in self.evidence:
            self.evidence.append(evidence)


@dataclass(frozen=True)
class RankedPeer:
    ticker: str
    reason: str
    sources: tuple[str, ...]


@dataclass
class PeerSources:
    """Network lookups, injected so tests can replace them."""

    entries: Callable[[], Sequence[TickerEntry]]
    companies_by_sic: Callable[[int], list[int]]
    public_float: Callable[[], dict[int, float]]
    full_text_filers: Callable[[str, int], list[int]]  # (name, own CIK) -> CIKs
    validate: Callable[[str], str | None]  # ticker -> None if usable, else why not
    target_size: float | None = None  # market cap when the company has no public float yet


# --- pure steps ---------------------------------------------------------------------


def short_name(name: str) -> str:
    """The name as people write it: "COCA COLA CO" -> "COCA COLA"."""
    cleaned = _NAME_SUFFIX.sub(" ", name.replace("&", " "))
    return re.sub(r"\s+", " ", cleaned).strip() or name


def first_ticker_by_cik(entries: Iterable[TickerEntry]) -> dict[int, TickerEntry]:
    """One listing per company: the first (main) ticker in SEC order."""
    by_cik: dict[int, TickerEntry] = {}
    for entry in entries:
        by_cik.setdefault(entry.cik, entry)
    return by_cik


def match_name(name: str, entries: Sequence[TickerEntry]) -> TickerEntry | None:
    found = resolve(name, entries, limit=1)
    if found.exact is not None:
        return found.exact
    if found.candidates and found.candidates[0].score >= NAME_MATCH_MIN:
        return found.candidates[0].entry
    return None


def rank_by_size(
    ciks: Iterable[int], floats: Mapping[int, float], target: float | None, limit: int
) -> list[int]:
    """Companies closest in size (public float) to the target; those with no float are left out."""
    sized = [(cik, floats[cik]) for cik in dict.fromkeys(ciks) if floats.get(cik, 0) > 0]
    if target and target > 0:
        sized.sort(key=lambda pair: abs(math.log(pair[1] / target)))
    else:
        sized.sort(key=lambda pair: -pair[1])
    return [cik for cik, _ in sized[:limit]]


def apply_ranking(
    raw: Sequence[Mapping[str, Any]], candidates: Mapping[str, Candidate]
) -> tuple[list[RankedPeer], list[str]]:
    """The ranker's picks that are in the candidate list (max 10); the rest are dropped."""
    kept: list[RankedPeer] = []
    dropped: list[str] = []
    for item in raw:
        ticker = str(item.get("ticker", "")).strip().upper()
        if ticker not in candidates:
            dropped.append(ticker)
            continue
        if any(p.ticker == ticker for p in kept) or len(kept) >= MAX_PEERS:
            continue
        sources = tuple(s for s in item.get("sources") or [] if s in candidates[ticker].sources)
        kept.append(
            RankedPeer(
                ticker, str(item.get("reason", "")), sources or tuple(candidates[ticker].sources)
            )
        )
    return kept, dropped


def render_candidates(candidates: Iterable[Candidate]) -> str:
    lines = []
    for c in candidates:
        evidence = "; ".join(c.evidence)[:400]
        lines.append(f"- {c.ticker} | {c.name} | sources: {', '.join(c.sources)} | {evidence}")
    return "\n".join(lines)


def _money(value: float) -> str:
    return f"${value / 1e9:,.1f}bn" if value >= 1e9 else f"${value / 1e6:,.0f}m"


# --- the task -----------------------------------------------------------------------


@dataclass
class _Candidates:
    by_ticker: dict[str, Candidate] = field(default_factory=dict)

    def add(self, entry: TickerEntry, source: str, evidence: str) -> None:
        if entry.ticker not in self.by_ticker:
            self.by_ticker[entry.ticker] = Candidate(entry.cik, entry.ticker, entry.title)
        self.by_ticker[entry.ticker].add(source, evidence)


def _named_competitors(
    ctx: ResearchContext, sections: Sequence[Any]
) -> tuple[list[dict[str, Any]], Tally]:
    texts = section_texts(sections)
    groups = pack_chunks(chunk_sections(sections))
    task = KIND if len(groups) == 1 else f"{KIND}.competitors"

    def maker(text: str) -> RequestMaker:
        return lambda notes: build_request(
            ctx,
            KIND,
            task,
            "competitors",
            COMPETITORS_TOOL,
            sections=text,
            retry_notes=retry_block(notes),
        )

    tally = Tally()
    found: dict[str, dict[str, Any]] = {}
    for kept, result in checked_calls(
        ctx, [maker(render_chunks(g)) for g in groups], "competitors", texts, "name"
    ):
        tally.add(result)
        for item in kept:
            found.setdefault(str(item["name"]).strip().lower(), item)
    return list(found.values()), tally


SOURCE_ERRORS = (SecError, ET.ParseError, KeyError, ValueError)


def _best_effort[T](notes: list[str], label: str, fetch: Callable[[], T], default: T) -> T:
    """A candidate source that fails is noted and skipped; the others still count."""
    try:
        return fetch()
    except SOURCE_ERRORS as exc:
        notes.append(f"{label} unavailable: {str(exc)[:200]}")
        return default


def gather_candidates(
    ctx: ResearchContext,
    competitors: Sequence[Mapping[str, Any]],
    sources: PeerSources,
    notes: list[str] | None = None,
) -> tuple[dict[str, Candidate], list[str]]:
    notes = notes if notes is not None else []
    company = ctx.company
    entries = sources.entries()
    by_cik = first_ticker_by_cik(entries)
    pool = _Candidates()
    unmatched = []

    for item in competitors:
        entry = match_name(str(item["name"]), list(by_cik.values()))
        if entry is None or entry.cik == company.cik:
            unmatched.append(str(item["name"]))
            continue
        quote = item["citations"][0]["quote"] if item.get("citations") else ""
        pool.add(entry, SOURCE_10K, f'named as a competitor: "{quote[:200]}"')

    if company.sic:
        sic = company.sic
        codes = [sic]

        def by_sic(code: int) -> list[int]:
            no_ciks: list[int] = []
            found = _best_effort(
                notes, f"SIC {code} list", lambda: sources.companies_by_sic(code), no_ciks
            )
            return [c for c in found if c in by_cik and c != company.cik]

        ciks = by_sic(sic)
        if len(set(ciks)) < MIN_SIC_CANDIDATES:
            base = sic // 10 * 10
            codes = list(range(base, base + 10))
            for code in codes:
                if code != sic:
                    ciks += by_sic(code)
        no_floats: dict[int, float] = {}
        floats = _best_effort(notes, "public float", sources.public_float, no_floats)
        target = floats.get(company.cik) or sources.target_size
        industry = str(company.sic) if len(codes) == 1 else f"{company.sic // 10}x"
        for cik in rank_by_size(ciks, floats, target, SIC_CANDIDATES):
            pool.add(
                by_cik[cik],
                SOURCE_SIC,
                f"same industry (SIC {industry}), public float {_money(floats[cik])}",
            )

    name = short_name(company.name)
    no_filers: list[int] = []
    filers = _best_effort(
        notes, "full-text search", lambda: sources.full_text_filers(name, company.cik), no_filers
    )
    for cik in filers[:FULL_TEXT_CANDIDATES]:
        if cik in by_cik:
            pool.add(by_cik[cik], SOURCE_FULL_TEXT, f'its 10-K mentions "{name}" with competitors')

    pool.by_ticker.pop(company.ticker, None)
    return pool.by_ticker, unmatched


def save_peers(
    session: Session,
    company_id: int,
    ranked: Sequence[RankedPeer],
    candidates: Mapping[str, Candidate],
    validation: Mapping[str, str | None],
) -> None:
    """Replace the company's peer set: earlier rows are marked not validated, then
    the new ones are upserted (nothing is deleted)."""
    session.execute(
        update(Peer).where(Peer.company_id == company_id).values(validated=False, rank=None)
    )
    rank = 0
    for peer in ranked:
        peer_company = repo.get_company(session, peer.ticker)
        if peer_company is None:
            continue
        valid = validation.get(peer.ticker) is None
        rank += 1 if valid else 0
        row = session.scalar(
            select(Peer).where(
                Peer.company_id == company_id, Peer.peer_company_id == peer_company.id
            )
        )
        if row is None:
            row = Peer(company_id=company_id, peer_company_id=peer_company.id)
            session.add(row)
        row.source = ",".join(peer.sources)[:32]
        row.evidence = " | ".join(candidates[peer.ticker].evidence)
        row.rank = rank if valid else None
        row.validated = valid
    session.commit()


def plan(ctx: ResearchContext, sources: PeerSources, profile: str = "") -> TaskPlan | None:
    """`profile` is the business profile text, if already written; the ranker reads it."""
    sections = business_sections(ctx)
    if not sections:
        return None
    industry = f"Industry: {ctx.company.sic_description or 'unknown'} (SIC {ctx.company.sic})."

    def execute() -> TaskResult:
        competitors, tally = _named_competitors(ctx, sections)
        notes: list[str] = []
        candidates, unmatched = gather_candidates(ctx, competitors, sources, notes)
        output: dict[str, Any] = {
            "competitors": competitors,
            "unmatched_names": unmatched,
            "source_notes": notes,
            "candidates": len(candidates),
            **tally.summary(),
        }
        if not candidates:
            return TaskResult(
                {**output, "peers": [], "note": "no peer candidates found"}, tally.rate
            )
        request = build_request(
            ctx,
            KIND,
            f"{KIND}.rank",
            "peers",
            RANK_TOOL,
            company=ctx.company.name,
            ticker=ctx.company.ticker,
            profile=f"{industry}\n{profile}".strip(),
            size=_money(sources.target_size) if sources.target_size else "not known",
            candidates=render_candidates(candidates.values()),
        )
        ranked, dropped = apply_ranking(ctx.runner.run(request).get("peers") or [], candidates)
        validation = {p.ticker: sources.validate(p.ticker) for p in ranked}
        save_peers(ctx.session, ctx.company.id, ranked, candidates, validation)
        peers = [
            {
                "ticker": p.ticker,
                "name": candidates[p.ticker].name,
                "reason": p.reason,
                "sources": list(p.sources),
                "evidence": candidates[p.ticker].evidence,
                "validated": validation[p.ticker] is None,
                "not_used_because": validation[p.ticker],
            }
            for p in ranked
        ]
        valid = sum(1 for p in peers if p["validated"])
        if valid < MIN_PEERS:
            output["note"] = (
                f"only {valid} validated peers: the other candidates were not comparable "
                f"or could not be validated (the aim is {MIN_PEERS}-{MAX_PEERS})"
            )
        return TaskResult({**output, "peers": peers, "dropped_not_candidates": dropped}, tally.rate)

    return TaskPlan(
        KIND,
        fingerprint(sections, f"sic={ctx.company.sic}"),
        versions("competitors", "peers"),
        ctx.settings.llm_model_for(KIND),
        execute,
    )
