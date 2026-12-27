from dataclasses import replace

from invest_ai.presentation import DISCLAIMER
from invest_ai.presentation.markdown import render
from invest_ai.presentation.research import STALE_EXPLAINER
from tests.unit.presentation.views import URL, ko_peers, make_view


def test_report_carries_the_disclaimer_at_top_and_bottom() -> None:
    text = render(make_view())

    lines = text.splitlines()
    assert lines[0] == "# Coca Cola Co (KO)"
    assert f"> {DISCLAIMER}" in lines[:4]
    assert lines[-1] == f"*{DISCLAIMER}*"


def test_valuation_section_lists_methods_and_skipped_reasons() -> None:
    text = render(make_view(peers=ko_peers()))

    assert "| DCF | $" in text
    assert "| Peer P/E | $" in text
    assert "- Justified P/B: not used for general companies" in text
    assert "### DCF scenarios" in text and "| Bear |" in text
    assert "### Peer P/E: peer multiples" in text and "| P1 |" in text
    assert "| Risk-free rate | 4.50% | FRED |" in text
    assert "The current price implies" in text


def test_sensitivity_table_marks_the_base_cell() -> None:
    text = render(make_view())

    table = text.split("### DCF sensitivity")[1].split("###")[0]
    assert table.count("**$") == 1


def test_claims_get_numbered_footnotes_with_sec_links() -> None:
    text = render(make_view())

    assert "- **Business model.** Sells concentrates | syrups.[^1]" in text
    assert (
        f'[^1]: "Our concentrate operations generate revenue." — 10-K filed 2026-02-20, '
        f"Item 1 ([sec.gov]({URL}))"
    ) in text
    # A citation to a filing we have no record of still shows, without a link.
    assert '[^2]: "more than 200 countries" — filing 0000000000-00-000000, Item 1' in text
    assert "Exhibit 99.1" in text and "Item 1A" in text


def test_research_sections() -> None:
    text = render(make_view())

    assert "*partially verified · 2 of 4 claims passed the citation check*" in text
    assert "Compared with the previous 10-K: 3 paragraphs added, 1 removed, 2 reworded." in text
    assert "- **New.** New talent risk." in text
    assert "- **Guidance change.** *2026 outlook:* Outlook raised." in text
    assert "| PEP | PEPSICO INC | Named competitor. | 10-K, SIC |" in text
    assert "- DEO (DIAGEO PLC): no XBRL financials" in text
    assert "- **Named competitor.** PepsiCo, Inc.[^" in text


def test_explainer_shown_only_when_it_matches_the_numbers() -> None:
    current = render(make_view())
    stale = render(make_view(explainer_current=False))

    assert "The DCF gave a base value." in current
    assert "The DCF gave a base value." not in stale
    assert STALE_EXPLAINER in stale


def test_missing_research_says_so() -> None:
    text = render(make_view(research={}))

    assert text.count("Not available yet.") == 4
    assert "## Sources" not in text
    assert "No research yet." in text


def test_company_without_methods() -> None:
    text = render(make_view("ANT", sic=7372, research={}))

    assert "No valuation method could run for this company." in text
    assert "limited history" in text


def test_report_names_the_price_source() -> None:
    view = make_view()
    tiingo = replace(
        view, inputs=replace(view.inputs, market=replace(view.inputs.market, price_source="Tiingo"))
    )

    assert "(from Yahoo)" in render(view)
    assert "(from Tiingo)" in render(tiingo)
