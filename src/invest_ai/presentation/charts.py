"""Plotly figures: the football-field chart and the DCF sensitivity heatmap.

Colours follow the dataviz reference palette, with light and dark steps chosen
separately (the app passes the active theme). Text uses text inks, never the
series colour.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import plotly.graph_objects as go

from invest_ai.presentation.format import method_label, money, pct


@dataclass(frozen=True)
class Theme:
    series: str
    text: str
    muted: str
    grid: str
    ramp: tuple[str, ...]  # sequential, low to high value


LIGHT = Theme(
    series="#257de0",
    text="#191919",
    muted="#666666",
    grid="#e6e6e6",
    ramp=("#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"),
)
DARK = Theme(
    series="#338ced",
    text="#efefef",
    muted="#9c9c9c",
    grid="#333333",
    ramp=("#0e3d7e", "#1757ac", "#2370cd", "#338ced", "#6aabf1", "#9dc8f7", "#cce3fd"),
)
FONT = "system-ui, -apple-system, Segoe UI, sans-serif"


def theme(dark: bool) -> Theme:
    return DARK if dark else LIGHT


def _layout(fig: go.Figure, t: Theme, height: int) -> None:
    fig.update_layout(
        height=height,
        margin={"l": 10, "r": 20, "t": 30, "b": 40},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"family": FONT, "color": t.text, "size": 13},
        showlegend=False,
        hoverlabel={"font": {"family": FONT}},
    )
    # Grow the margins to fit tick labels, so names like "DCF" are never clipped.
    fig.update_xaxes(automargin=True)
    fig.update_yaxes(automargin=True)


def football_field(run: Mapping[str, Any], dark: bool = False) -> go.Figure | None:
    """One bar per method from low to high, a marker at base, a line at the price.
    None when no method produced a value."""
    ok = [m for m in run["methods"] if m["status"] == "ok"]
    if not ok:
        return None
    t = theme(dark)
    labels = [method_label(m["method"]) for m in ok]
    hover = [
        f"<b>{method_label(m['method'])}</b><br>Low {money(m['low'])}<br>"
        f"Base {money(m['base'])}<br>High {money(m['high'])}"
        for m in ok
    ]
    fig = go.Figure()
    fig.add_bar(
        y=labels,
        x=[m["high"] - m["low"] for m in ok],
        base=[m["low"] for m in ok],
        orientation="h",
        marker={"color": t.series},
        width=0.45,
        hovertext=hover,
        hovertemplate="%{hovertext}<extra></extra>",
    )
    fig.add_scatter(
        y=labels,
        x=[m["base"] for m in ok],
        mode="markers+text",
        marker={"symbol": "line-ns", "size": 22, "line": {"width": 3, "color": t.text}},
        text=[money(m["base"]) for m in ok],
        textposition="top center",
        textfont={"color": t.text, "size": 12},
        hovertext=hover,
        hovertemplate="%{hovertext}<extra></extra>",
    )
    price = run.get("price")
    if price:
        fig.add_vline(
            x=price,
            line={"color": t.muted, "dash": "dash", "width": 2},
            annotation={
                "text": f"Price {money(price)}",
                "font": {"color": t.text},
                "yanchor": "bottom",
            },
            annotation_position="top",
        )
    _layout(fig, t, height=120 + 70 * len(ok))
    fig.update_layout(barcornerradius=4)
    fig.update_yaxes(autorange="reversed", showgrid=False, ticks="")
    fig.update_xaxes(
        title={"text": "Value per share (USD)", "font": {"color": t.muted}},
        tickprefix="$",
        gridcolor=t.grid,
        zeroline=False,
        tickfont={"color": t.muted},
    )
    return fig


def _label_colour(share: float, dark: bool) -> str:
    # Dark ink on the light end of the ramp, light ink on the dark end.
    light_end = share < 0.5 if not dark else share >= 0.5
    return "#191919" if light_end else "#ffffff"


def sensitivity_heatmap(
    sensitivity: Mapping[str, Sequence[Any]],
    base_wacc: float,
    base_g: float,
    dark: bool = False,
) -> go.Figure:
    """WACC rows by terminal-growth columns; '—' where WACC - gT is too small.
    The base cell is outlined."""
    t = theme(dark)
    waccs = list(sensitivity["wacc"])
    gs = list(sensitivity["g_terminal"])
    values: list[list[float | None]] = [list(row) for row in sensitivity["values"]]
    present = [v for row in values for v in row if v is not None]
    low, high = (min(present), max(present)) if present else (0.0, 1.0)
    span = (high - low) or 1.0

    x = [pct(g) for g in gs]
    y = [pct(w, 2) for w in waccs]
    text = [[money(v) if v is not None else "—" for v in row] for row in values]
    scale = [[i / (len(t.ramp) - 1), c] for i, c in enumerate(t.ramp)]
    fig = go.Figure(
        go.Heatmap(
            z=values,
            x=x,
            y=y,
            text=text,
            colorscale=scale,
            showscale=False,
            xgap=2,
            ygap=2,
            hovertemplate="WACC %{y}, terminal growth %{x}: %{text}<extra></extra>",
        )
    )
    for i, row in enumerate(values):
        for j, v in enumerate(row):
            share = 0.0 if v is None else (v - low) / span
            fig.add_annotation(
                x=x[j],
                y=y[i],
                text=text[i][j],
                showarrow=False,
                font={"color": t.muted if v is None else _label_colour(share, dark)},
            )
    row_i = next((i for i, w in enumerate(waccs) if abs(w - base_wacc) < 1e-9), None)
    col_j = next((j for j, g in enumerate(gs) if abs(g - base_g) < 1e-9), None)
    if row_i is not None and col_j is not None:
        fig.add_shape(
            type="rect",
            x0=col_j - 0.5,
            x1=col_j + 0.5,
            y0=row_i - 0.5,
            y1=row_i + 0.5,
            line={"color": t.text, "width": 3},
        )
    _layout(fig, t, height=80 + 52 * len(waccs))
    fig.update_xaxes(
        type="category", side="top", title={"text": "Terminal growth"}, tickfont={"color": t.muted}
    )
    fig.update_yaxes(
        type="category", autorange="reversed", title={"text": "WACC"}, tickfont={"color": t.muted}
    )
    return fig
