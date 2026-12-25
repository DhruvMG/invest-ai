from invest_ai.research.explainer import check_explanation, number_allowed, numbers_in

RESULTS = {
    "methods": [
        {"method": "dcf", "status": "ok", "low": 67.17, "base": 114.85, "high": 200.19},
        {
            "method": "ddm",
            "status": "not_applicable",
            "reason": "3-year payout ratio 14% is not between 30% and 100%",
        },
    ],
    "assumptions": {"wacc": {"value": 0.0991}, "net_debt": {"value": 24_400_000_000.0}},
    "reverse_dcf": {"implied_growth": 0.179},
    "price_date": "2026-12-24",
    "flags": [],
    "is_bank": True,
}


def test_numbers_are_found_with_units() -> None:
    found = numbers_in("Base $114.85, WACC 9.9%, net debt $24.4 billion, 10 years, 1,234.5.")

    assert [(n.value, n.decimals, n.unit) for n in found] == [
        (114.85, 2, ""),
        (9.9, 1, "%"),
        (24.4, 1, "billion"),
        (10.0, 0, ""),
        (1234.5, 1, ""),
    ]


def test_rounding_and_percent_and_scale_matches() -> None:
    values = [114.85, 0.0991, 24_400_000_000.0, 0.179]
    for sentence in ["115", "114.9", "9.9%", "9.91%", "$24.4 billion", "17.9%", "18%"]:
        (n,) = numbers_in(sentence)
        assert number_allowed(n, values), sentence


def test_unmatched_numbers_fail() -> None:
    values = [114.85, 0.0991]
    for sentence in ["116", "114.7", "10.5%", "$24 billion"]:
        (n,) = numbers_in(sentence)
        assert not number_allowed(n, values), sentence


def test_sentences_with_wrong_numbers_are_removed() -> None:
    text = (
        "The DCF gives a base value of $114.85 per share. "
        "The DDM was skipped because the payout ratio of 14% is below 30%. "
        "The discount rate is 12.5%, which drives most of the range. "
        "The reverse DCF implies 17.9% growth a year."
    )

    result = check_explanation([text], RESULTS)

    assert result.paragraphs == (
        "The DCF gives a base value of $114.85 per share. "
        "The DDM was skipped because the payout ratio of 14% is below 30%. "
        "The reverse DCF implies 17.9% growth a year.",
    )
    assert result.removed == ("The discount rate is 12.5%, which drives most of the range.",)


def test_dates_and_numbers_inside_strings_count() -> None:
    result = check_explanation(["Prices are as of 2026-12-24."], RESULTS)

    assert result.removed == ()


def test_sentence_without_numbers_is_kept_and_empty_paragraphs_drop() -> None:
    result = check_explanation(["Methods disagree.", "Value is 999."], RESULTS)

    assert result.paragraphs == ("Methods disagree.",)
    assert result.removed == ("Value is 999.",)


def test_booleans_are_not_numbers() -> None:
    result = check_explanation(["It is 1 bank."], {"is_bank": True})

    assert result.removed == ("It is 1 bank.",)
