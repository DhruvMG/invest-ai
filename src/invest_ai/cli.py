"""invest-ai command line (Typer + Rich)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from invest_ai.ingestion.resolver import default_directory
from invest_ai.sources.sec_edgar import SecClient

DISCLAIMER = "For educational purposes only. Not investment advice."

app = typer.Typer(help="US stock research: SEC filings, valuation ranges, cited research.")
db_app = typer.Typer(help="Database commands.")
app.add_typer(db_app, name="db")
console = Console()


def _show_target() -> None:
    """Print where data will be read and written: database host and S3 prefix only."""
    from sqlalchemy.engine import make_url

    from invest_ai.config import env_file, get_settings

    settings = get_settings()
    host = make_url(settings.database_url).host if settings.database_url else "not set"
    console.print(
        f"[dim]Target: database {host} · S3 {settings.s3_bucket or 'not set'}/"
        f"{settings.s3_prefix} · settings from {env_file()}[/dim]"
    )


@app.command()
def resolve(query: str) -> None:
    """Show the matching company for a ticker, or the top 5 name matches."""
    with SecClient.from_settings() as sec:
        result = default_directory(sec).resolve(query)
    if result.exact is not None:
        e = result.exact
        console.print(f"[bold]{e.ticker}[/bold]  {e.title}  (CIK {e.cik})")
    else:
        table = Table(title=f"Matches for {query!r}: confirm one by its ticker")
        for column in ("Ticker", "Company", "CIK", "Score"):
            table.add_column(column)
        for c in result.candidates:
            table.add_row(c.entry.ticker, c.entry.title, str(c.entry.cik), f"{c.score:.0f}")
        console.print(table)
    console.print(f"[dim]{DISCLAIMER}[/dim]")


@app.command()
def ingest(
    ticker: str,
    refresh: bool = typer.Option(False, "--refresh", help="Re-fetch everything, ignoring TTLs."),
) -> None:
    """Fetch and store filings, financials and market data for one ticker."""
    _show_target()
    from invest_ai.ingestion.service import IngestError, default_deps
    from invest_ai.ingestion.service import ingest as run_ingest

    deps = default_deps()
    try:
        with console.status(f"Ingesting {ticker.upper()}..."):
            result = run_ingest(ticker, deps, refresh=refresh)
    except IngestError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    finally:
        deps.sec.close()

    table = Table(title=f"{result.ticker}: ingestion job {result.job_id}")
    for column in ("Step", "Data", "Detail"):
        table.add_column(column)
    colours = {"cached": "green", "fetched": "cyan", "failed": "red", "skipped": "dim"}
    for step in result.steps:
        table.add_row(step.step, f"[{colours[step.action]}]{step.action}[/]", step.detail)
    console.print(table)
    for warning in result.warnings:
        console.print(f"[yellow]warning:[/yellow] {warning}")
    console.print(f"[dim]{DISCLAIMER}[/dim]")


@app.command()
def value(
    ticker: str,
    erp: float | None = typer.Option(None, "--erp", help="Equity risk premium, e.g. 0.055."),
    g_terminal: float | None = typer.Option(None, "--gT", help="Terminal growth, e.g. 0.02."),
    ke: float | None = typer.Option(
        None, "--ke", help="Cost of equity, e.g. 0.09; replaces rf + beta x ERP."
    ),
    growth_adj: float | None = typer.Option(
        None, "--growth-adj", help="Added to starting growth, e.g. 0.02 for +2 pp."
    ),
    margin_mult: float | None = typer.Option(
        None, "--margin-mult", help="Multiplies the FCFF margin, e.g. 1.1."
    ),
    peers: str | None = typer.Option(
        None, "--peers", help="Comma-separated peer tickers; ingested without documents."
    ),
) -> None:
    """Value a stored company with every applicable method and save the run."""
    _show_target()
    from datetime import date

    from invest_ai.ingestion.service import default_deps
    from invest_ai.ingestion.valuation_inputs import NotIngestedError
    from invest_ai.ingestion.valuation_inputs import value as run_value
    from invest_ai.valuation.engine import Overrides
    from invest_ai.valuation.types import InvalidAssumptions

    deps = default_deps()
    peer_list = peers.split(",") if peers else None
    try:
        with console.status(f"Valuing {ticker.upper()}..."):
            run, run_id = run_value(
                ticker,
                deps,
                date.today(),
                Overrides(
                    erp=erp,
                    g_terminal=g_terminal,
                    cost_of_equity=ke,
                    growth_adj=growth_adj,
                    margin_mult=margin_mult,
                ),
                peer_list,
            )
    except (NotIngestedError, InvalidAssumptions) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    finally:
        deps.sec.close()
    _print_valuation(run, run_id)


@app.command()
def research(
    ticker: str,
    only: str | None = typer.Option(
        None, "--only", help="Comma-separated tasks: profile, risks, themes, peers, explainer."
    ),
    batch: bool = typer.Option(False, "--batch", help="Use the Message Batches API (half price)."),
    show: bool = typer.Option(False, "--show", help="Print the research outputs."),
) -> None:
    """Run the LLM research tasks; prints citation-check rates and token cost."""
    _show_target()
    from datetime import UTC, datetime

    from invest_ai.ingestion.service import default_deps
    from invest_ai.ingestion.valuation_inputs import NotIngestedError
    from invest_ai.research.llm import AnthropicBackend
    from invest_ai.research.service import ResearchDeps
    from invest_ai.research.service import research as run_research
    from invest_ai.research.spend import spent_today

    deps = default_deps()
    tasks = [t.strip() for t in only.split(",")] if only else None
    backend = AnthropicBackend(on_wait=lambda status: console.log(status))

    def on_round(number: int, requests: int) -> None:
        console.print(f"Batch round {number}: sending {requests} requests (this can take a while)")

    try:
        with console.status(f"Researching {ticker.upper()}..."):
            report = run_research(
                ticker, ResearchDeps(deps, backend), only=tasks, batch=batch, on_round=on_round
            )
    except (NotIngestedError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    finally:
        deps.sec.close()

    table = Table(title=f"{report.ticker} research")
    for column in ("Task", "Action", "Citations valid", "Detail"):
        table.add_column(column)
    colours = {
        "cached": "green",
        "ran": "cyan",
        "waiting": "yellow",
        "skipped": "dim",
        "failed": "red",
    }
    for t in report.tasks:
        rate = "—" if t.citations_valid is None else f"{t.citations_valid:.0%}"
        table.add_row(t.kind, f"[{colours[t.action]}]{t.action}[/]", rate, t.detail)
    console.print(table)
    s = report.stats
    with deps.session_factory() as session:
        today_total = spent_today(session, datetime.now(UTC))
    console.print(
        f"LLM calls: {s.calls} new, {s.reused} reused · tokens in {s.input_tokens:,}, "
        f"out {s.output_tokens:,} · cost ${s.cost_usd:.4f} · spent today ${today_total:.4f}"
    )
    if report.batch_rounds:
        console.print(f"Batch rounds: {report.batch_rounds}")
    for error in report.batch_errors:
        console.print(f"[yellow]batch: {error}[/yellow]")
    if report.stopped:
        console.print(f"[red]{report.stopped}[/red]")
    if show:
        _print_research(report.ticker)
    console.print(f"[dim]{DISCLAIMER}[/dim]")


@app.command()
def report(
    ticker: str,
    out: str | None = typer.Option(None, "--out", help="Output file (default TICKER_report.md)."),
    stored: bool = typer.Option(
        False, "--stored", help="Use stored data only: no ingestion, valuation run or LLM calls."
    ),
) -> None:
    """Write a Markdown report: valuation, research and every citation."""
    _show_target()
    from datetime import date

    from invest_ai.ingestion.service import IngestError, default_deps
    from invest_ai.ingestion.valuation_inputs import NotIngestedError
    from invest_ai.presentation.markdown import render
    from invest_ai.presentation.pipeline import refresh_company
    from invest_ai.presentation.view import load_view
    from invest_ai.research.llm import AnthropicBackend, LlmError

    deps = default_deps()
    today = date.today()
    try:
        if not stored:
            with console.status(f"Updating {ticker.upper()}...") as status:
                result = refresh_company(
                    ticker,
                    deps,
                    AnthropicBackend(),
                    today,
                    on_stage=lambda s: status.update(f"{ticker.upper()}: {s}..."),
                )
            fetched = [s.step for s in result.ingest.steps if s.action == "fetched"]
            console.print(f"Ingestion: {'fetched ' + ', '.join(fetched) if fetched else 'cached'}")
            if result.research is not None:
                st = result.research.stats
                console.print(
                    f"Research: {st.calls} new LLM calls, {st.reused} reused, "
                    f"cost ${st.cost_usd:.4f}"
                )
                if result.research.stopped:
                    console.print(f"[red]{result.research.stopped}[/red]")
        with deps.session_factory() as session:
            view = load_view(session, deps.storage, ticker, today)
    except (IngestError, NotIngestedError, LlmError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    finally:
        deps.sec.close()

    path = Path(out or f"{view.ticker}_report.md")
    path.write_text(render(view), encoding="utf-8")
    console.print(f"Wrote {path}")
    console.print(f"[dim]{DISCLAIMER}[/dim]")


def _print_research(ticker: str) -> None:
    from invest_ai.db import repositories as repo
    from invest_ai.ingestion.service import default_deps
    from invest_ai.research.cache import latest_outputs

    deps = default_deps()
    with deps.session_factory() as session:
        company = repo.get_company(session, ticker)
        outputs = latest_outputs(session, company.id) if company else {}
    deps.sec.close()
    for kind, row in outputs.items():
        console.rule(kind)
        out = row.output
        for key in ("claims", "changes", "risks", "findings", "competitors"):
            for item in out.get(key, []):
                label = item.get("topic") or item.get("change") or item.get("kind") or ""
                title = f"{item['title']}: " if item.get("title") else ""
                text = item.get("claim") or item.get("name")
                console.print(f"- [bold]{label}[/bold] {title}{text}")
        for peer in out.get("peers", []):
            mark = "ok" if peer["validated"] else f"dropped: {peer['not_used_because']}"
            console.print(
                f"- {peer['ticker']} ({', '.join(peer['sources'])}): {peer['reason']} [{mark}]"
            )
        for paragraph in out.get("paragraphs", []):
            console.print(paragraph)
        if out.get("note"):
            console.print(f"[dim]{out['note']}[/dim]")


def _money(x: float | None) -> str:
    return "—" if x is None else f"{x:,.2f}"


def _print_valuation(run: Any, run_id: int) -> None:
    price_date = f" ({run.price_date})" if run.price_date else ""
    console.print(
        f"[bold]{run.ticker}[/bold]  {run.company_type.value}  "
        f"price {run.company.price:,.2f}{price_date}  run {run_id}"
    )
    table = Table(title="Value per share by method (never averaged)")
    for column in ("Method", "Low", "Base", "High", "Notes"):
        table.add_column(column)
    for m in run.methods:
        if m.status == "ok":
            table.add_row(
                str(m.method), _money(m.low), _money(m.base), _money(m.high), "; ".join(m.warnings)
            )
        else:
            table.add_row(f"[dim]{m.method}[/dim]", "", "", "", f"[dim]{m.reason}[/dim]")
    console.print(table)

    from invest_ai.valuation.engine import reverse_dcf_sentence

    if run.reverse_dcf is not None:
        sentence = reverse_dcf_sentence(run.reverse_dcf)
        console.print(f"Reverse DCF: {sentence or run.reverse_dcf.reason}")

    assumptions = Table(title="Assumptions")
    for column in ("Assumption", "Value", "Source", "Note"):
        assumptions.add_column(column)
    from invest_ai.valuation.engine import assumptions_json

    for name, item in assumptions_json(run.assumptions).items():
        assumptions.add_row(name, f"{item['value']:.4f}", item["source"], item["note"])
    console.print(assumptions)
    for flag in run.flags:
        console.print(f"[magenta]flag:[/magenta] {flag}")
    for warning in run.warnings:
        console.print(f"[yellow]warning:[/yellow] {warning}")
    console.print(f"[dim]{DISCLAIMER}[/dim]")


@app.command()
def spend(ticker: str | None = typer.Argument(None, help="One company; all if omitted.")) -> None:
    """LLM calls, tokens and cost per company, from the logged calls."""
    from datetime import UTC, datetime

    from invest_ai.ingestion.service import default_deps
    from invest_ai.research.spend import spend_by_company, spent_today

    _show_target()
    deps = default_deps()
    try:
        with deps.session_factory() as session:
            rows = spend_by_company(session, ticker)
            today = spent_today(session, datetime.now(UTC))
    finally:
        deps.sec.close()
    table = Table(title="LLM spend by company")
    for column in ("Company", "Calls", "Batch calls", "Input tokens", "Output tokens", "Cost"):
        table.add_column(column, justify="right" if column != "Company" else "left")
    for r in rows:
        table.add_row(
            r.ticker,
            str(r.calls),
            str(r.batch_calls),
            f"{r.input_tokens:,}",
            f"{r.output_tokens:,}",
            f"${r.cost_usd:.4f}",
        )
    console.print(table)
    console.print(f"Spent today (UTC): ${today:.4f}")


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Run Alembic migrations against DATABASE_URL."""
    _show_target()
    from alembic.config import Config

    from alembic import command

    root = Path(__file__).resolve().parents[2]
    command.upgrade(Config(str(root / "alembic.ini")), "head")
    console.print("Database is at the latest migration.")


if __name__ == "__main__":
    app()
