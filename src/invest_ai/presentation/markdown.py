"""The Markdown report: valuation, research and every citation, from a CompanyView."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from invest_ai.presentation import DATA_SOURCES, DISCLAIMER
from invest_ai.presentation import research as r
from invest_ai.presentation.format import (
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
from invest_ai.presentation.view import CompanyView, StoredResearch


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _table(header: Iterable[str], rows: Iterable[Iterable[object]]) -> list[str]:
    head = list(header)
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return [*lines, ""]


class _Footnotes:
    """Numbered citations, listed once at the end of the report."""

    def __init__(self) -> None:
        self.notes: list[str] = []

    def refs(self, sources: Iterable[r.CitedSource]) -> str:
        marks = []
        for s in sources:
            link = f" ([sec.gov]({s.url}))" if s.url else ""
            self.notes.append(f'"{_cell(s.quote)}" — {s.label}{link}')
            marks.append(f"[^{len(self.notes)}]")
        return "".join(marks)

    def lines(self) -> list[str]:
        return [f"[^{i}]: {note}" for i, note in enumerate(self.notes, 1)]


def _item_lines(items: Iterable[r.ResearchItem], notes: _Footnotes) -> list[str]:
    lines = []
    for item in items:
        label = f"**{item.label}.** " if item.label else ""
        title = f"*{item.title}:* " if item.title else ""
        lines.append(f"- {label}{title}{item.text}{notes.refs(item.sources)}")
    return [*lines, ""]


def _valuation(view: CompanyView) -> list[str]:
    run = view.run.to_json()
    ok = [m for m in run["methods"] if m["status"] == "ok"]
    skipped = [m for m in run["methods"] if m["status"] != "ok"]
    lines = ["## Valuation", "", "Value per share by method. The methods are never averaged.", ""]
    if ok:
        lines += _table(
            ["Method", "Low", "Base", "High", "Notes"],
            [
                [
                    method_label(m["method"]),
                    money(m["low"]),
                    money(m["base"]),
                    money(m["high"]),
                    "; ".join(m["warnings"]),
                ]
                for m in ok
            ],
        )
    else:
        lines += ["No valuation method could run for this company.", ""]
    if skipped:
        lines += ["**Methods not used:**", ""]
        lines += [f"- {method_label(m['method'])}: {m['reason']}" for m in skipped]
        lines.append("")
    lines += [f"> **Note:** {flag}" for flag in run["flags"]]
    if run["flags"]:
        lines.append("")

    reverse = run["reverse_dcf"]
    if reverse:
        sentence = run["reverse_dcf_sentence"] or f"Not available: {reverse['reason']}"
        lines += ["### Reverse DCF", "", sentence, ""]

    dcf = next((m for m in ok if m["method"] == "dcf"), None)
    if dcf:
        lines += _dcf(dcf)
    for m in ok:
        if m["method"].startswith("peer_"):
            lines += _peer_multiples(m)
    lines += _assumptions(run)
    if run["warnings"]:
        lines += ["### Data warnings", ""] + [f"- {w}" for w in run["warnings"]] + [""]
    return lines


def _dcf(dcf: Mapping[str, Any]) -> list[str]:
    details = dcf["details"]
    values = {"bear": dcf["low"], "base": dcf["base"], "bull": dcf["high"]}
    lines = ["### DCF scenarios", ""]
    lines += _table(
        ["Scenario", "Starting growth", "FCFF margin", "WACC", "Terminal growth", "Value"],
        [
            [
                s["name"].capitalize(),
                pct(s["g1"]),
                pct(s["margin"]),
                pct(s["wacc"]),
                pct(s["g_terminal"]),
                money(values.get(s["name"])),
            ]
            for s in details["scenarios"]
        ],
    )
    share = details["base"]["terminal_value_share"]
    lines += [f"Terminal value is {pct(share)} of enterprise value in the base case.", ""]

    sens = details.get("sensitivity")
    if sens:
        base_wacc = details["scenarios"][1]["wacc"]
        base_g = details["scenarios"][1]["g_terminal"]
        lines += [
            "### DCF sensitivity (value per share)",
            "",
            "Rows are WACC, columns terminal growth; the base case is in bold.",
            "",
        ]
        rows = []
        for w, row in zip(sens["wacc"], sens["values"], strict=True):
            cells = []
            for g, v in zip(sens["g_terminal"], row, strict=True):
                text = money(v)
                if abs(w - base_wacc) < 1e-9 and abs(g - base_g) < 1e-9 and v is not None:
                    text = f"**{text}**"
                cells.append(text)
            rows.append([pct(w, 2), *cells])
        lines += _table(["WACC", *(pct(g) for g in sens["g_terminal"])], rows)
    return lines


def _peer_multiples(m: Mapping[str, Any]) -> list[str]:
    peers = m["details"].get("peers", [])
    status = {
        "kept": "used",
        "missing": "not available",
        "non_positive": "not positive",
        "outlier": "outlier, dropped",
    }
    lines = [f"### {method_label(m['method'])}: peer multiples", ""]
    lines += _table(
        ["Peer", "Multiple", "Status"],
        [
            [
                p["ticker"],
                "—" if p["multiple"] is None else f"{p['multiple']:.1f}x",
                status.get(p["status"], p["status"]),
            ]
            for p in peers
        ],
    )
    return lines


def _assumptions(run: Mapping[str, Any]) -> list[str]:
    lines = ["### Assumptions and where they came from", ""]
    lines += _table(
        ["Assumption", "Value", "Source", "Note"],
        [
            [ASSUMPTION_LABELS.get(k, k), assumption_value(k, a["value"]), a["source"], a["note"]]
            for k, a in run["assumptions"].items()
        ],
    )
    inputs = run["company_inputs"]
    lines += _table(
        ["Company input", "Value", "Source"],
        [
            [label, input_value(k, inputs["values"].get(k)), inputs["sources"].get(k, "")]
            for k, label in INPUT_LABELS.items()
        ],
    )
    return lines


def _research(view: CompanyView, notes: _Footnotes) -> list[str]:
    lines: list[str] = []
    explainer = view.research.get("explainer")
    if explainer and view.explainer_current:
        lines += [
            "## " + r.TITLES["explainer"],
            "",
            "*Written by an LLM from the valuation results; every number was checked "
            "against them.*",
            "",
        ]
        for paragraph in explainer.output.get("paragraphs", []):
            lines += [paragraph, ""]
    elif explainer:
        lines += ["## " + r.TITLES["explainer"], "", f"*{r.STALE_EXPLAINER}*", ""]

    for kind in ("profile", "peers", "risks", "themes"):
        stored = view.research.get(kind)
        lines += ["## " + r.TITLES[kind], ""]
        if stored is None:
            lines += ["Not available yet.", ""]
            continue
        badge = r.badge(stored)
        summary = r.citation_summary(stored)
        if badge or summary:
            lines += [f"*{' · '.join(x for x in (badge, summary) if x)}*", ""]
        if stored.output.get("note"):
            lines += [f"*{stored.output['note']}*", ""]
        if kind == "peers":
            lines += _peers(stored, view, notes)
            continue
        if kind == "risks" and (s := r.risk_summary(stored)):
            lines += [s, ""]
        lines += _item_lines(r.items(stored, view.filings), notes)
        if kind == "themes":
            lines += _theme_sources(stored)
    return lines


def _peers(stored: StoredResearch, view: CompanyView, notes: _Footnotes) -> list[str]:
    rows = r.peer_rows(stored)
    used = [p for p in rows if p.validated]
    dropped = [p for p in rows if not p.validated]
    lines: list[str] = []
    if used:
        lines += _table(
            ["Peer", "Company", "Why", "Found in"],
            [[p.ticker, p.name, p.reason, ", ".join(p.sources)] for p in used],
        )
    if dropped:
        lines += ["**Considered but not used:**", ""]
        lines += [f"- {p.ticker} ({p.name}): {p.not_used_because}" for p in dropped] + [""]
    named = r.competitors(stored, view.filings)
    if named:
        lines += ["**Competitors named in the company's filings:**", ""]
        lines += _item_lines(named, notes)
    return lines


def _theme_sources(stored: StoredResearch) -> list[str]:
    sources = stored.output.get("sources", [])
    if not sources:
        return []
    listed = ", ".join(
        f"{s['form']} {r.section_label(s['section'])} ({s['filed']})" for s in sources
    )
    return [f"*Read from: {listed}.*", ""]


def render(view: CompanyView) -> str:
    run = view.run
    notes = _Footnotes()
    company_type = COMPANY_TYPES.get(run.company_type.value, run.company_type.value)
    price_date = f" on {run.price_date:%Y-%m-%d}" if run.price_date else ""
    price_date += f" (from {view.inputs.market.price_source})"
    sector = f", SIC {view.sic} ({view.sic_description})" if view.sic else ""
    lines = [
        f"# {company_name(view.name)} ({view.ticker})",
        "",
        f"> {DISCLAIMER}",
        "",
        f"{company_type}{sector}. Price {money(run.company.price)}{price_date}. "
        f"Valued on {run.valuation_date:%Y-%m-%d}.",
        "",
    ]
    lines += _valuation(view)
    lines += _research(view, notes)
    if notes.notes:
        lines += ["## Sources", "", *notes.lines(), ""]
    a = view.as_of
    lines += [
        "## Data",
        "",
        f"- Sources: {DATA_SOURCES}.",
        f"- Price as of {a.price or '—'}; financials to {a.financials or '—'}; "
        f"latest filing {a.latest_filing or '—'}; risk-free rate as of {a.risk_free or '—'}.",
        f"- Research generated {a.research:%Y-%m-%d}." if a.research else "- No research yet.",
        "",
        f"*{DISCLAIMER}*",
        "",
    ]
    return "\n".join(lines)
