"""CLI output, with the SEC directory and the ingestion service faked."""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from invest_ai import cli
from invest_ai.ingestion import service
from invest_ai.ingestion.resolver import parse_tickers, resolve
from invest_ai.ingestion.service import IngestError, IngestResult, StepReport

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "sec" / "company_tickers.json"
runner = CliRunner()


class FakeDirectory:
    def __init__(self, *_: Any) -> None:
        self.entries = parse_tickers(json.loads(FIXTURE.read_text(encoding="utf-8")))

    def resolve(self, query: str) -> Any:
        return resolve(query, self.entries)


class FakeSec:
    def __enter__(self) -> "FakeSec":
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli.SecClient, "from_settings", classmethod(lambda cls: FakeSec()))
    monkeypatch.setattr(cli, "default_directory", FakeDirectory)


def test_resolve_exact_ticker() -> None:
    result = runner.invoke(cli.app, ["resolve", "aapl"])

    assert result.exit_code == 0
    assert "AAPL" in result.output and "Apple Inc." in result.output
    assert "Not investment advice" in result.output


def test_resolve_name_lists_matches_to_confirm() -> None:
    result = runner.invoke(cli.app, ["resolve", "coca cola"])

    assert result.exit_code == 0
    assert "confirm one" in result.output and "KO" in result.output


def test_ingest_prints_steps_and_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    class Deps:
        sec = FakeSec()

    def fake_ingest(ticker: str, deps: Any, refresh: bool = False) -> IngestResult:
        assert refresh is True
        return IngestResult(
            ticker="AAPL",
            job_id=7,
            steps=[
                StepReport("price", "cached", "345.67"),
                StepReport("documents", "fetched", "2 new"),
            ],
            warnings=["price history: throttled"],
        )

    monkeypatch.setattr(service, "default_deps", lambda: Deps())
    monkeypatch.setattr(service, "ingest", fake_ingest)

    result = runner.invoke(cli.app, ["ingest", "aapl", "--refresh"])

    assert result.exit_code == 0
    assert "ingestion job 7" in result.output
    assert "cached" in result.output and "fetched" in result.output
    assert "throttled" in result.output


def test_ingest_unknown_ticker_exits_1(monkeypatch: pytest.MonkeyPatch) -> None:
    class Deps:
        sec = FakeSec()

    def fail(*_: Any, **__: Any) -> IngestResult:
        raise IngestError("'NOPE' is not a known ticker")

    monkeypatch.setattr(service, "default_deps", lambda: Deps())
    monkeypatch.setattr(service, "ingest", fail)

    result = runner.invoke(cli.app, ["ingest", "nope"])

    assert result.exit_code == 1
    assert "not a known ticker" in result.output
