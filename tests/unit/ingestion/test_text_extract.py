"""HTML to text and section splitting."""

from invest_ai.ingestion.text_extract import html_to_text, split_sections


def test_html_to_text_drops_hidden_xbrl_scripts_and_numeric_tables() -> None:
    html = """
    <html><head><style>p {color: red}</style><script>var x = 1;</script></head><body>
    <div style="display:none"><ix:header>hidden facts</ix:header></div>
    <p>Revenue grew <ix:nonFraction name="us-gaap:Revenues">12</ix:nonFraction>% this year.</p>
    <table><tr><td>Revenue</td><td>$ 391,035</td><td>$ 383,285</td></tr>
           <tr><td>Net income</td><td>93,736</td><td>(96,995)</td></tr></table>
    <table><tr><td>Name</td><td>Position</td></tr><tr><td>Jane Doe</td><td>CEO</td></tr></table>
    </body></html>
    """

    text = html_to_text(html)

    assert "Revenue grew 12 % this year." in text.replace("\n", " ")
    assert "hidden facts" not in text
    assert "var x" not in text and "color" not in text
    assert "391,035" not in text  # numeric table removed
    assert "Jane Doe" in text  # text table kept


TEN_K = "\n".join(
    [
        "Table of Contents",
        "Item 1. Business 1",
        "Item 1A. Risk Factors 5",
        "Item 7. Management's Discussion and Analysis 20",
        "Item 7A. Quantitative and Qualitative Disclosures About Market Risk 30",
        "Item 8. Financial Statements 31",
        "PART I",
        "Item 1. Business",
        "We make phones. " * 20,
        "Item 1A. Risk Factors",
        "Risks abound. " * 30,
        "Item 1B. Unresolved Staff Comments",
        "None.",
        "Item 7. Management's Discussion and Analysis of Financial Condition",
        "Sales rose. " * 25,
        "Item 7A. Quantitative and Qualitative Disclosures About Market Risk",
        "Rates moved. " * 10,
        "Item 8. Financial Statements and Supplementary Data",
        "See below.",
    ]
)


def test_10k_sections_skip_the_table_of_contents() -> None:
    sections = {s.key: s for s in split_sections(TEN_K, "10-K")}

    assert list(sections) == ["item_1", "item_1a", "item_7", "item_7a"]
    body = TEN_K[sections["item_1a"].start : sections["item_1a"].end]
    assert body.startswith("Item 1A. Risk Factors\nRisks abound.")
    assert "Unresolved" not in body
    assert TEN_K[sections["item_7a"].start : sections["item_7a"].end].strip().endswith("moved.")
    assert sections["item_1a"].title == "Risk Factors"


TEN_Q = "\n".join(
    [
        "PART I. FINANCIAL INFORMATION",
        "Item 1. Financial Statements",
        "Numbers. " * 5,
        "Item 2. Management's Discussion and Analysis",
        "Quarter was good. " * 20,
        "Item 3. Quantitative and Qualitative Disclosures About Market Risk",
        "No change. " * 5,
        "Item 4. Controls and Procedures",
        "Effective.",
        "PART II. OTHER INFORMATION",
        "Item 1. Legal Proceedings",
        "Some suits.",
        "Item 1A. Risk Factors",
        "New risk. " * 8,
        "Item 2. Unregistered Sales of Equity Securities",
        "None.",
    ]
)


def test_10q_sections_use_parts() -> None:
    sections = {s.key: s for s in split_sections(TEN_Q, "10-Q")}

    assert list(sections) == ["part1_item_2", "part1_item_3", "part2_item_1a"]
    mdna = TEN_Q[sections["part1_item_2"].start : sections["part1_item_2"].end]
    assert "Quarter was good." in mdna and "No change" not in mdna
    risks = TEN_Q[sections["part2_item_1a"].start : sections["part2_item_1a"].end]
    assert "New risk." in risks and "Unregistered" not in risks


PROSPECTUS = "\n".join(
    [
        "TABLE OF CONTENTS",
        "Prospectus Summary",
        "Risk Factors",
        "Business",
        "PROSPECTUS SUMMARY",
        "We build AI. " * 5,
        "RISK FACTORS",
        "Investing is risky. " * 30,
        "USE OF PROCEEDS",
        "General purposes.",
        "MANAGEMENT\u2019S DISCUSSION AND ANALYSIS OF FINANCIAL CONDITION AND RESULTS OF "
        "OPERATIONS",
        "Revenue grew. " * 20,
        "BUSINESS",
        "Our mission. " * 20,
        "MANAGEMENT",
        "Our leaders.",
    ]
)


def test_prospectus_sections_by_heading() -> None:
    sections = {s.key: s for s in split_sections(PROSPECTUS, "424B4")}

    assert list(sections) == ["risk_factors", "mdna", "business"]
    business = PROSPECTUS[sections["business"].start : sections["business"].end]
    assert "Our mission." in business and "leaders" not in business


def test_earnings_release_has_no_sections() -> None:
    assert split_sections("Apple reports results.", "8-K") == []


def test_section_json() -> None:
    section = split_sections(TEN_K, "10-K")[0]
    assert section.as_json() == {"title": "Business", "start": section.start, "end": section.end}


def test_inline_xbrl_xhtml_parses_without_warnings() -> None:
    import warnings

    xhtml = (
        "<?xml version='1.0' encoding='ASCII'?><html xmlns='http://www.w3.org/1999/xhtml'>"
        "<body><p>The Company&#8217;s results.</p></body></html>"
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        text = html_to_text(xhtml)

    assert text == "The Company\u2019s results."
