"""invest-ai command line (Typer + Rich)."""

from __future__ import annotations

from pathlib import Path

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
    colours = {"cached": "green", "fetched": "cyan", "failed": "red"}
    for step in result.steps:
        table.add_row(step.step, f"[{colours[step.action]}]{step.action}[/]", step.detail)
    console.print(table)
    for warning in result.warnings:
        console.print(f"[yellow]warning:[/yellow] {warning}")
    console.print(f"[dim]{DISCLAIMER}[/dim]")


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Run Alembic migrations against DATABASE_URL."""
    from alembic.config import Config

    from alembic import command

    root = Path(__file__).resolve().parents[2]
    command.upgrade(Config(str(root / "alembic.ini")), "head")
    console.print("Database is at the latest migration.")


if __name__ == "__main__":
    app()
