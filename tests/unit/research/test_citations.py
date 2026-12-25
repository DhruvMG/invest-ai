from invest_ai.research.citations import (
    Citation,
    Claim,
    check_claims,
    normalise,
    parse_claims,
    quote_in_text,
)

ACC = "0000320193-26-000105"
ITEM_7 = (
    "Services net sales increased during 2026 compared to 2025 primarily due to higher\n"
    "net sales from advertising,  the App Store and cloud services. The Company\u2019s\n"
    "gross margin percentage for Services was 75.4%."
)
ITEM_1 = "The Company designs, manufactures and markets smartphones, personal computers."
SECTIONS = {(ACC, "item_7"): ITEM_7, (ACC, "item_1"): ITEM_1}


def claim(text: str, *cites: tuple[str, str, str]) -> Claim:
    return Claim(text, tuple(Citation(a, s, q) for a, s, q in cites))


def test_normalise_whitespace_quotes_and_dashes() -> None:
    assert normalise("  The Company\u2019s \u201cServices\u201d\n\tgrew \u2014 fast ") == (
        'The Company\'s "Services" grew - fast'
    )


def test_exact_quote_after_normalisation() -> None:
    assert quote_in_text("advertising, the App Store and cloud services", ITEM_7)
    assert quote_in_text("The Company's gross margin percentage", ITEM_7)


def test_fuzzy_quote_allows_a_small_encoding_slip() -> None:
    # One character differs in a long quote: ratio is above 95.
    assert quote_in_text("net sales from advertising, the App Store and cloud servises", ITEM_7)


def test_fabricated_quote_fails() -> None:
    assert not quote_in_text("Services revenue doubled thanks to the new AI product line", ITEM_7)


def test_short_or_empty_quotes_fail() -> None:
    assert not quote_in_text("", ITEM_7)
    assert not quote_in_text("the", ITEM_7)


def test_fabricated_quotes_are_removed_and_rate_counted() -> None:
    claims = [
        claim("Services grew on advertising.", (ACC, "item_7", "net sales from advertising")),
        claim("Margins are high.", (ACC, "item_7", "gross margin percentage for Services")),
        claim("It sells cars.", (ACC, "item_1", "The Company designs and sells electric cars")),
        claim("No citation at all."),
    ]

    result = check_claims(claims, SECTIONS)

    assert [c.claim for c in result.kept] == ["Services grew on advertising.", "Margins are high."]
    assert [r.claim.claim for r in result.removed] == ["It sells cars.", "No citation at all."]
    assert result.removed[0].reason == "quote not found in item_1 of " + ACC
    assert result.removed[1].reason == "no citation"
    assert result.citations_valid == 0.5


def test_wrong_section_or_unknown_filing_is_invalid() -> None:
    claims = [
        claim("In the wrong section.", (ACC, "item_1", "net sales from advertising")),
        claim("Unknown filing.", ("0000000000-00-000000", "item_7", "net sales from advertising")),
    ]

    result = check_claims(claims, SECTIONS)

    assert result.kept == ()
    assert result.removed[1].reason == "section item_7 of 0000000000-00-000000 was not supplied"
    assert result.citations_valid == 0.0


def test_kept_claim_drops_only_its_bad_citations() -> None:
    mixed = claim(
        "Services grew.",
        (ACC, "item_7", "net sales from advertising"),
        (ACC, "item_7", "made-up words that are not in the filing at all"),
    )

    result = check_claims([mixed], SECTIONS)

    assert result.kept[0].citations == (Citation(ACC, "item_7", "net sales from advertising"),)
    assert result.citations_valid == 1.0


def test_no_claims_is_fully_valid() -> None:
    assert check_claims([], SECTIONS).citations_valid == 1.0


def test_parse_claims_from_tool_output() -> None:
    raw = [
        {
            "claim": "Services grew.",
            "citations": [{"accession": ACC, "section": "item_7", "quote": "advertising"}],
        }
    ]

    assert parse_claims(raw) == [claim("Services grew.", (ACC, "item_7", "advertising"))]
