"""The Streamlit app, run headless with fake services (no database, S3 or network)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import streamlit as st
from pydantic import SecretStr
from streamlit.testing.v1 import AppTest

from invest_ai.presentation import DISCLAIMER
from invest_ai.presentation.services import Match
from tests.unit.presentation.views import make_view

APP = str(Path(__file__).resolve().parents[3] / "app" / "streamlit_app.py")
CODE = "let me in"


class FakeServices:
    def __init__(self) -> None:
        self.refreshed: list[str] = []
        self.loaded = {"KO"}

    def get_view(self, deps: Any, ticker: str, day: date) -> Any:
        return make_view() if ticker in self.loaded else None

    def search(self, deps: Any, query: str) -> list[Match]:
        return [Match("MNST", "Monster Beverage Corp", 865752, "MNST" in self.loaded)]

    def refresh(self, deps: Any, ticker: str, day: date, on_stage: Callable[[str], None]) -> Any:
        for stage in ("ingest", "value", "research"):
            on_stage(stage)
        self.refreshed.append(ticker)
        self.loaded.add(ticker)
        stats = SimpleNamespace(calls=12, reused=0, cost_usd=0.0312)
        return SimpleNamespace(research=SimpleNamespace(stopped=None, stats=stats))


@pytest.fixture
def fake() -> Iterator[FakeServices]:
    st.cache_data.clear()
    st.cache_resource.clear()
    services = FakeServices()
    settings = SimpleNamespace(app_access_code=SecretStr(CODE))
    with (
        patch("invest_ai.presentation.services.make_deps", lambda: object()),
        patch("invest_ai.presentation.services.list_companies", lambda d: [("KO", "COCA COLA CO")]),
        patch("invest_ai.presentation.services.get_view", services.get_view),
        patch("invest_ai.presentation.services.search", services.search),
        patch("invest_ai.presentation.services.refresh", services.refresh),
        patch("invest_ai.presentation.services.job_progress", lambda d, since: None),
        patch("invest_ai.config.get_settings", lambda: settings),
    ):
        yield services


def run_app() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def captions(at: AppTest) -> list[str]:
    return [c.value for c in at.caption]


def test_home_page_lists_companies_and_carries_the_disclaimer(fake: FakeServices) -> None:
    at = run_app()

    assert at.title[0].value == "US stock research"
    assert at.sidebar.button[0].label == "KO · Coca Cola Co"
    assert f"**{DISCLAIMER}**" in captions(at)


def test_opening_a_company_shows_valuation_and_research(fake: FakeServices) -> None:
    at = run_app()
    at.sidebar.button(key="pick_KO").click().run()

    assert not at.exception
    assert at.title[0].value == "Coca Cola Co (KO)"
    assert [t.label for t in at.tabs] == ["Valuation", "Research"]
    headers = [h.value for h in at.subheader]
    assert "Value per share by method" in headers and "Business profile" in headers
    assert any(c.startswith("As of: price 2026-12-24") for c in captions(at))
    # Locked: no research button, and no sliders change anything until moved.
    assert not any("Run research" in b.label for b in at.button)


def test_sliders_re_value_without_saving(fake: FakeServices) -> None:
    at = run_app()
    at.sidebar.button(key="pick_KO").click().run()
    before = at.dataframe[0].value["Base"].tolist()

    at.sidebar.slider(key="erp_KO").set_value(7.0).run()

    assert not at.exception
    assert at.dataframe[0].value["Base"].tolist() != before
    assert any("slider settings" in i.value for i in at.info)
    assert any("not your slider settings" in c for c in captions(at))


def test_cost_of_equity_slider_replaces_the_erp(fake: FakeServices) -> None:
    at = run_app()
    at.sidebar.button(key="pick_KO").click().run()
    assert not at.sidebar.slider(key="erp_KO").disabled

    at.sidebar.slider(key="ke_KO").set_value(11.0).run()

    assert not at.exception
    assert at.sidebar.slider(key="erp_KO").disabled
    assert any("ERP slider is not used" in c for c in captions(at))
    table = next(d.value for d in at.dataframe if "Assumption" in d.value.columns)
    ke = table[table["Assumption"] == "Cost of equity"].iloc[0]
    assert (ke["Value"], ke["Source"]) == ("11.00%", "user override")


def test_new_ticker_needs_the_access_code(fake: FakeServices) -> None:
    at = run_app()
    at.sidebar.text_input[0].input("monster")
    at.sidebar.button[-1].click().run()  # the form's Search button

    assert any("needs the access code" in c for c in captions(at))
    assert not any(b.label.startswith("Load") for b in at.button)

    code_box = next(t for t in at.sidebar.text_input if t.label == "Access code")
    code_box.input("wrong").run()
    assert any("not right" in e.value for e in at.sidebar.error)
    assert fake.refreshed == []


def test_unlocked_user_can_load_a_new_ticker(fake: FakeServices) -> None:
    at = run_app()
    next(t for t in at.sidebar.text_input if t.label == "Access code").input(CODE).run()
    assert any("Unlocked" in s.value for s in at.sidebar.success)

    at.sidebar.text_input[0].input("monster")
    at.sidebar.button[-1].click().run()
    load = next(b for b in at.button if b.label.startswith("Load"))
    load.click().run()

    assert not at.exception
    assert fake.refreshed == ["MNST"]
    assert any("MNST is ready: 12 new LLM calls" in s.value for s in at.success)
