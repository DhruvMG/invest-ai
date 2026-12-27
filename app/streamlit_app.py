"""invest-ai Streamlit demo: search, ingestion progress, valuation and cited research.

Run locally with `streamlit run app/streamlit_app.py`. Browsing companies that are
already loaded needs no access code; loading a new ticker or running research does.
"""

from __future__ import annotations

import os
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
import streamlit as st

st.set_page_config(page_title="invest-ai: US stock research", page_icon="📈", layout="wide")


def _copy_secrets_to_env() -> None:
    """Deployed, settings come from Streamlit secrets; locally from .env."""
    try:
        secrets = dict(st.secrets)
    except Exception:  # no secrets.toml: local development
        return
    for key, value in secrets.items():
        if isinstance(value, str | int | float | bool):
            os.environ.setdefault(key.upper(), str(value))


_copy_secrets_to_env()

from invest_ai.config import get_settings  # noqa: E402
from invest_ai.presentation import DATA_SOURCES, DISCLAIMER, charts, services  # noqa: E402
from invest_ai.presentation import research as r  # noqa: E402
from invest_ai.presentation.access import access_code_ok  # noqa: E402
from invest_ai.presentation.format import (  # noqa: E402
    ASSUMPTION_LABELS,
    COMPANY_TYPES,
    INPUT_LABELS,
    assumption_value,
    company_name,
    input_value,
    method_label,
    money,
    pct,
)
from invest_ai.presentation.pipeline import STAGES  # noqa: E402
from invest_ai.presentation.view import CompanyView, revalue  # noqa: E402
from invest_ai.valuation.engine import Overrides, ValuationRun, reverse_dcf_sentence  # noqa: E402
from invest_ai.valuation.types import InvalidAssumptions  # noqa: E402

STAGE_LABELS = {
    "ingest": "Fetching filings, financials and prices",
    "value": "Valuing",
    "research": "Writing cited research (1 to 3 minutes)",
}
PEER_STATUS = {
    "kept": "used",
    "missing": "not available",
    "non_positive": "not positive",
    "outlier": "outlier, dropped",
}


# --- cached resources and reads --------------------------------------------------


@st.cache_resource
def deps() -> Any:
    return services.make_deps()


@st.cache_resource
def executor() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=1)  # one background job at a time


@st.cache_data(ttl=300, show_spinner=False)
def companies() -> list[tuple[str, str]]:
    return services.list_companies(deps())


@st.cache_resource(ttl=300, show_spinner="Loading stored data...")
def company_view(ticker: str, day: date) -> CompanyView | None:
    return services.get_view(deps(), ticker, day)


def unlocked() -> bool:
    return bool(st.session_state.get("unlocked"))


def is_dark() -> bool:
    theme = getattr(st.context, "theme", None)
    return getattr(theme, "type", None) == "dark"


# --- sidebar: access code, search, demo companies ------------------------------------


def sidebar() -> None:
    st.sidebar.title("invest-ai")
    st.sidebar.caption(DISCLAIMER)

    loaded = companies()
    if loaded:
        st.sidebar.subheader("Companies")
        for ticker, name in loaded:
            if st.sidebar.button(
                f"{ticker} · {company_name(name)}", key=f"pick_{ticker}", width="stretch"
            ):
                select(ticker)

    st.sidebar.subheader("Search")
    with st.sidebar.form("search", clear_on_submit=False):
        query = st.text_input("Company name or ticker", placeholder="e.g. Apple or AAPL")
        if st.form_submit_button("Search") and query.strip():
            try:
                st.session_state.matches = services.search(deps(), query)
                st.session_state.query = query
            except ValueError as exc:
                st.sidebar.error(str(exc))

    st.sidebar.subheader("Access")
    if unlocked():
        st.sidebar.success("Unlocked: you can load new tickers and run research.")
    else:
        code = st.sidebar.text_input("Access code", type="password")
        if code:
            if access_code_ok(code, get_settings().app_access_code):
                st.session_state.unlocked = True
                st.rerun()
            else:
                st.sidebar.error("That code is not right.")
        st.sidebar.caption("Needed only to load a new ticker or run new research.")


def select(ticker: str) -> None:
    st.session_state.ticker = ticker
    st.session_state.pop("matches", None)


def matches_panel() -> None:
    matches = st.session_state.get("matches")
    if matches is None:
        return
    st.subheader(f"Matches for “{st.session_state.get('query', '')}”")
    st.caption("Confirm the company you mean. Nothing is picked automatically.")
    for m in matches:
        cols = st.columns([1, 4, 2])
        cols[0].markdown(f"**{m.ticker}**")
        cols[1].write(f"{m.name}  ·  CIK {m.cik}")
        if m.loaded:
            if cols[2].button("Open", key=f"open_{m.ticker}"):
                select(m.ticker)
                st.rerun()
        elif unlocked():
            if cols[2].button("Load (fetch and research)", key=f"load_{m.ticker}"):
                start_refresh(m.ticker)
                st.rerun()
        else:
            cols[2].caption("Not loaded yet; needs the access code")
    if not matches:
        st.info("No matches.")


# --- background refresh (ingest, value, research) ------------------------------------


def start_refresh(ticker: str) -> None:
    progress: dict[str, str] = {"stage": "starting"}
    d = deps()

    def task() -> Any:
        return services.refresh(d, ticker, date.today(), lambda s: progress.update(stage=s))

    st.session_state.task = {
        "ticker": ticker,
        "future": executor().submit(task),
        "progress": progress,
        "since": datetime.now(UTC) - timedelta(seconds=30),
    }
    select(ticker)


def task_panel() -> bool:
    """Show the running job; True while it is still running."""
    task = st.session_state.get("task")
    if not task:
        return False
    future: Future[Any] = task["future"]
    ticker = task["ticker"]
    if not future.done():
        stage = task["progress"]["stage"]
        with st.status(f"Working on {ticker}...", expanded=True):
            reached = STAGES.index(stage) if stage in STAGES else -1
            for i, name in enumerate(STAGES):
                mark = "✅" if i < reached else ("⏳" if i == reached else "▫️")
                st.write(f"{mark} {STAGE_LABELS[name]}")
            job = services.job_progress(deps(), task["since"])
            if job and job.status == "running":
                who = "" if job.ticker == ticker else f" (peer {job.ticker})"
                st.caption(f"Current ingestion step{who}: {job.step}")
        time.sleep(1)
        st.rerun()
        return True

    st.session_state.pop("task")
    companies.clear()
    company_view.clear()
    try:
        result = future.result()
    except Exception as exc:
        st.error(f"{ticker}: {exc}")
        return False
    report = result.research
    if report is not None and report.stopped:
        st.warning(report.stopped)
    elif report is not None:
        s = report.stats
        st.success(
            f"{ticker} is ready: {s.calls} new LLM calls, {s.reused} reused, "
            f"cost ${s.cost_usd:.4f}."
        )
    return False


# --- sliders -----------------------------------------------------------------------


def slider_overrides(view: CompanyView) -> Overrides | None:
    """Sidebar sliders; None while every slider is at its default."""
    a = view.run.assumptions
    t = view.ticker
    gt_max = max(round(min(a.rf.value * 100, 4.0), 2), 0.5)
    defaults = {
        f"erp_{t}": round(a.erp.value * 100, 2),
        f"ke_{t}": min(max(round(a.cost_of_equity.value * 100, 2), 4.0), 15.0),
        f"gt_{t}": min(round(a.g_terminal.value * 100, 2), gt_max),
        f"growth_{t}": 0.0,
        f"margin_{t}": 1.0,
    }

    def reset() -> None:
        for key, value in defaults.items():
            st.session_state[key] = value

    for key, value in defaults.items():
        st.session_state.setdefault(key, value)

    st.sidebar.subheader("What if?")
    st.sidebar.caption("Re-values instantly. Nothing is saved.")
    ke_set = st.session_state[f"ke_{t}"] != defaults[f"ke_{t}"]
    erp = st.sidebar.slider(
        "Equity risk premium (%)",
        3.0,
        8.0,
        step=0.25,
        key=f"erp_{t}",
        disabled=ke_set,
        help="Sets the cost of equity as risk-free rate + beta x ERP.",
    )
    ke = st.sidebar.slider(
        "Cost of equity, the required return (%)",
        4.0,
        15.0,
        step=0.05,
        key=f"ke_{t}",
        help="Used by the DDM and justified P/B, and in WACC for the DCF. "
        "Setting it directly replaces the ERP build-up.",
    )
    if ke_set:
        st.sidebar.caption("Cost of equity is set directly, so the ERP slider is not used.")
    gt = st.sidebar.slider(
        "Terminal growth (%)",
        0.0,
        gt_max,
        step=0.25,
        key=f"gt_{t}",
        help="Capped at the risk-free rate.",
    )
    growth = st.sidebar.slider(
        "Starting growth adjustment (pp)", -5.0, 5.0, step=0.5, key=f"growth_{t}"
    )
    margin = st.sidebar.slider("FCFF margin multiplier", 0.8, 1.2, step=0.05, key=f"margin_{t}")
    st.sidebar.button("Reset to defaults", on_click=reset)

    changed = {
        "erp": erp / 100 if erp != defaults[f"erp_{t}"] and not ke_set else None,
        "cost_of_equity": ke / 100 if ke_set else None,
        "g_terminal": gt / 100 if gt != defaults[f"gt_{t}"] else None,
        "growth_adj": growth / 100 if growth else None,
        "margin_mult": margin if margin != 1.0 else None,
    }
    if all(v is None for v in changed.values()):
        return None
    return Overrides(**changed)


# --- valuation tab -----------------------------------------------------------------


def valuation_tab(view: CompanyView, run: ValuationRun, adjusted: bool) -> None:
    result = run.to_json()
    ok = [m for m in result["methods"] if m["status"] == "ok"]
    skipped = [m for m in result["methods"] if m["status"] != "ok"]

    if adjusted:
        st.info("Showing your slider settings. Defaults are restored with “Reset to defaults”.")
    for flag in result["flags"]:
        st.warning(flag, icon="⚠️")

    st.subheader("Value per share by method")
    st.caption("Each bar runs from low to high; the tick marks the base case. Never averaged.")
    figure = charts.football_field(result, dark=is_dark())
    if figure is None:
        st.info("No valuation method could run for this company.")
    else:
        st.plotly_chart(figure, theme=None, width="stretch")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Method": method_label(m["method"]),
                        "Low": money(m["low"]),
                        "Base": money(m["base"]),
                        "High": money(m["high"]),
                        "Notes": "; ".join(m["warnings"]),
                    }
                    for m in ok
                ]
            ),
            hide_index=True,
            width="stretch",
        )
    if skipped:
        st.markdown("**Methods not used**")
        for m in skipped:
            st.markdown(f"- {method_label(m['method'])}: {m['reason']}")

    if run.reverse_dcf is not None:
        st.subheader("Reverse DCF")
        st.write(
            reverse_dcf_sentence(run.reverse_dcf) or f"Not available: {run.reverse_dcf.reason}"
        )

    dcf = next((m for m in ok if m["method"] == "dcf"), None)
    if dcf:
        dcf_section(dcf)
    for m in ok:
        if m["method"].startswith("peer_"):
            with st.expander(f"{method_label(m['method'])}: peer multiples"):
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "Peer": p["ticker"],
                                "Multiple": "—"
                                if p["multiple"] is None
                                else f"{p['multiple']:.1f}x",
                                "Status": PEER_STATUS.get(p["status"], p["status"]),
                            }
                            for p in m["details"].get("peers", [])
                        ]
                    ),
                    hide_index=True,
                    width="stretch",
                )

    st.subheader("Assumptions and where they came from")
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Assumption": ASSUMPTION_LABELS.get(k, k),
                    "Value": assumption_value(k, a["value"]),
                    "Source": a["source"],
                    "Note": a["note"],
                }
                for k, a in result["assumptions"].items()
            ]
        ),
        hide_index=True,
        width="stretch",
    )
    inputs = result["company_inputs"]
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Company input": label,
                    "Value": input_value(k, inputs["values"].get(k)),
                    "Source": inputs["sources"].get(k, ""),
                }
                for k, label in INPUT_LABELS.items()
            ]
        ),
        hide_index=True,
        width="stretch",
    )
    if result["warnings"]:
        with st.expander(f"Data warnings ({len(result['warnings'])})"):
            for w in result["warnings"]:
                st.markdown(f"- {w}")

    explainer_section(view, adjusted)


def dcf_section(dcf: dict[str, Any]) -> None:
    details = dcf["details"]
    st.subheader("DCF scenarios")
    values = {"bear": dcf["low"], "base": dcf["base"], "bull": dcf["high"]}
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Scenario": s["name"].capitalize(),
                    "Starting growth": pct(s["g1"]),
                    "FCFF margin": pct(s["margin"]),
                    "WACC": pct(s["wacc"]),
                    "Terminal growth": pct(s["g_terminal"]),
                    "Value": money(values.get(s["name"])),
                }
                for s in details["scenarios"]
            ]
        ),
        hide_index=True,
        width="stretch",
    )
    share = details["base"]["terminal_value_share"]
    st.caption(f"Terminal value is {pct(share)} of enterprise value in the base case.")
    for w in dcf["warnings"]:
        st.warning(w, icon="⚠️")
    sens = details.get("sensitivity")
    if sens:
        st.subheader("DCF sensitivity")
        st.caption("Value per share. The outlined cell is the base case; “—” is not computable.")
        base = details["scenarios"][1]
        st.plotly_chart(
            charts.sensitivity_heatmap(sens, base["wacc"], base["g_terminal"], dark=is_dark()),
            theme=None,
            width="stretch",
        )


def explainer_section(view: CompanyView, adjusted: bool) -> None:
    explainer = view.research.get("explainer")
    if explainer is None:
        return
    st.subheader(r.TITLES["explainer"])
    if not view.explainer_current:
        st.caption(r.STALE_EXPLAINER)
        return
    note = "Written by an LLM from the valuation results; every number was checked."
    if adjusted:
        note += " It describes the default assumptions, not your slider settings."
    st.caption(note)
    for paragraph in explainer.output.get("paragraphs", []):
        st.write(paragraph)


# --- research tab ------------------------------------------------------------------


def sources_expander(sources: tuple[r.CitedSource, ...]) -> None:
    if not sources:
        return
    with st.expander(f"Sources ({len(sources)})"):
        for s in sources:
            st.markdown(f"> {s.quote}")
            link = f" · [open on sec.gov]({s.url})" if s.url else ""
            st.caption(f"{s.label}{link}")


def research_items(items: list[r.ResearchItem]) -> None:
    for item in items:
        label = f"**{item.label}.** " if item.label else ""
        title = f"*{item.title}:* " if item.title else ""
        st.markdown(f"{label}{title}{item.text}")
        sources_expander(item.sources)


def research_tab(view: CompanyView) -> None:
    if not view.research:
        st.info("No research yet for this company.")
    for kind in ("profile", "peers", "risks", "themes"):
        stored = view.research.get(kind)
        st.subheader(r.TITLES[kind])
        if stored is None:
            st.caption("Not available yet.")
            continue
        if badge := r.badge(stored):
            st.warning(
                f"{badge.capitalize()}: under 80% of claims passed the citation check.", icon="⚠️"
            )
        if summary := r.citation_summary(stored):
            st.caption(summary)
        if stored.output.get("note"):
            st.caption(str(stored.output["note"]))
        if kind == "peers":
            peers_section(view, stored)
            continue
        if kind == "risks" and (s := r.risk_summary(stored)):
            st.write(s)
        research_items(r.items(stored, view.filings))


def peers_section(view: CompanyView, stored: Any) -> None:
    rows = r.peer_rows(stored)
    used = [p for p in rows if p.validated]
    dropped = [p for p in rows if not p.validated]
    if used:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Peer": p.ticker,
                        "Company": p.name,
                        "Why": p.reason,
                        "Found in": ", ".join(p.sources),
                    }
                    for p in used
                ]
            ),
            hide_index=True,
            width="stretch",
        )
    for p in dropped:
        st.caption(f"Considered but not used: {p.ticker} ({p.name}): {p.not_used_because}")
    named = r.competitors(stored, view.filings)
    if named:
        with st.expander(f"Competitors named in the company's filings ({len(named)})"):
            research_items(named)


# --- page ----------------------------------------------------------------------------


def footer(view: CompanyView | None) -> None:
    st.divider()
    st.caption(f"**{DISCLAIMER}**")
    st.caption(f"Data: {DATA_SOURCES}.")
    if view is not None:
        a = view.as_of
        research = f"; research {a.research:%Y-%m-%d}" if a.research else ""
        st.caption(
            f"As of: price {a.price or '—'}; financials to {a.financials or '—'}; "
            f"latest filing {a.latest_filing or '—'}; "
            f"risk-free rate {a.risk_free or '—'}{research}."
        )


def company_page(ticker: str) -> CompanyView | None:
    view = company_view(ticker, date.today())
    if view is None:
        st.warning(f"{ticker} has not been loaded yet.")
        if unlocked() and st.button(f"Load {ticker} (fetch and research)"):
            start_refresh(ticker)
            st.rerun()
        return None

    overrides = slider_overrides(view)
    run, adjusted = view.run, False
    if overrides is not None:
        try:
            run, adjusted = revalue(view, overrides), True
        except InvalidAssumptions as exc:
            st.error(f"Those settings can't be valued: {exc}")

    exchange = f" · {view.exchange}" if view.exchange else ""
    st.title(f"{company_name(view.name)} ({view.ticker})")
    st.caption(f"CIK {view.cik}{exchange} · SIC {view.sic or '—'} {view.sic_description or ''}")
    cols = st.columns(3)
    source = view.inputs.market.price_source
    price_note = f"{source}, as of {run.price_date}" if run.price_date else source
    cols[0].metric("Price", money(run.company.price), price_note, delta_color="off")
    cols[1].metric(
        "Company type", COMPANY_TYPES.get(run.company_type.value, run.company_type.value)
    )
    cols[2].metric("Methods with a value", sum(m.status == "ok" for m in run.methods))

    needs_research = not view.research or not view.explainer_current
    if unlocked() and needs_research and st.button("Run research (uses the daily LLM budget)"):
        start_refresh(view.ticker)
        st.rerun()

    valuation, research = st.tabs(["Valuation", "Research"])
    with valuation:
        valuation_tab(view, run, adjusted)
    with research:
        research_tab(view)
    return view


def main() -> None:
    sidebar()
    running = task_panel()
    matches_panel()
    view = None
    ticker = st.session_state.get("ticker")
    if ticker and not running:
        view = company_page(ticker)
    elif not ticker and not st.session_state.get("matches"):
        st.title("US stock research")
        st.write(
            "Pick a company on the left, or search by name or ticker. Each company gets "
            "sector-appropriate valuation ranges (never a single price target) and research "
            "where every claim cites a filing on sec.gov."
        )
    footer(view)


main()
