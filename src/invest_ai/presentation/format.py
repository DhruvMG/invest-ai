"""Labels and number formats shared by the report and the app."""

from __future__ import annotations

METHOD_LABELS = {
    "dcf": "DCF",
    "reverse_dcf": "Reverse DCF",
    "peer_pe": "Peer P/E",
    "peer_ev_ebitda": "Peer EV/EBITDA",
    "peer_ev_sales": "Peer EV/Sales",
    "peer_pb": "Peer P/B",
    "ddm": "Dividend discount model",
    "justified_pb": "Justified P/B",
}

ASSUMPTION_LABELS = {
    "rf": "Risk-free rate",
    "erp": "Equity risk premium",
    "beta": "Beta",
    "cost_of_equity": "Cost of equity",
    "cost_of_debt": "Cost of debt",
    "tax_rate": "Tax rate",
    "wacc": "WACC",
    "g_terminal": "Terminal growth",
    "starting_growth": "Starting revenue growth",
    "fcff_margin": "FCFF margin",
    "dividend_growth": "Dividend growth",
    "roe": "Return on equity",
    "payout": "Payout ratio",
    "target_margin": "Target margin",
}
NOT_PERCENT = frozenset({"beta"})

INPUT_LABELS = {
    "price": "Price",
    "diluted_shares": "Diluted shares",
    "net_debt": "Net debt",
    "eps_ttm": "Diluted EPS (TTM)",
}

COMPANY_TYPES = {
    "general": "General company",
    "bank": "Bank",
    "insurer": "Insurer",
    "utility": "Utility",
    "reit": "REIT",
    "shell": "Shell company",
}


def company_name(name: str) -> str:
    """SEC stores some names in capitals (COCA COLA CO); others as written."""
    return name.title() if name.isupper() else name


def method_label(name: str) -> str:
    return METHOD_LABELS.get(name, name)


def money(x: float | None) -> str:
    return "—" if x is None else f"${x:,.2f}"


def pct(x: float | None, digits: int = 1) -> str:
    return "—" if x is None else f"{x:.{digits}%}"


def assumption_value(name: str, value: float) -> str:
    return f"{value:.2f}" if name in NOT_PERCENT else pct(value, 2)


def big(x: float | None) -> str:
    """Large amounts in millions or billions: $1.2B, $340.5M."""
    if x is None:
        return "—"
    sign = "-" if x < 0 else ""
    x = abs(x)
    if x >= 1e9:
        return f"{sign}${x / 1e9:,.1f}B"
    if x >= 1e6:
        return f"{sign}${x / 1e6:,.1f}M"
    return f"{sign}${x:,.0f}"


def input_value(name: str, value: float | None) -> str:
    if value is None:
        return "—"
    if name == "diluted_shares":
        return f"{value / 1e6:,.1f}M"
    if name == "net_debt":
        return big(value)
    return money(value)
