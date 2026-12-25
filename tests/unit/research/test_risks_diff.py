from datetime import date

from invest_ai.research.risks import (
    diff_paragraphs,
    pack_items,
    paragraphs,
    render_diff_items,
)
from invest_ai.research.sections import SourceSection

SUPPLY = "The Company depends on component suppliers in Asia, and disruption could hurt sales."
RATES = "Changes in interest rates could reduce demand for the Company's products in 2025."
RATES_26 = "Changes in interest rates could reduce demand for the Company's products in 2026."
TARIFF_OLD = "Tariffs on imported goods could raise the Company's costs in some markets."
TARIFF_NEW = (
    "New tariffs imposed during 2026 on imported goods have raised the Company's costs and "
    "could reduce gross margins in all markets."
)
AI = "The Company's use of artificial intelligence may expose it to new legal claims."
CRYPTO = "The Company holds digital assets whose value may fall sharply at any time."


def test_paragraphs_drop_short_lines() -> None:
    text = f"Item 1A. Risk Factors\n{SUPPLY}\nApple Inc. | 2026 Form 10-K | 5\n{RATES}"
    assert paragraphs(text) == [SUPPLY, RATES]


def test_diff_finds_added_removed_and_reworded_and_ignores_trivial_edits() -> None:
    old = [SUPPLY, RATES, TARIFF_OLD, CRYPTO]
    new = [SUPPLY, RATES_26, TARIFF_NEW, AI]

    diff = diff_paragraphs(old, new)

    assert diff.added == [AI]
    assert diff.removed == [CRYPTO]
    assert diff.reworded == [(TARIFF_OLD, TARIFF_NEW)]  # the year change is not a rewording


def test_identical_years_have_no_diff() -> None:
    assert diff_paragraphs([SUPPLY, RATES], [RATES, SUPPLY]).empty


def test_diff_items_carry_each_years_accession() -> None:
    def section(acc: str) -> SourceSection:
        return SourceSection(acc, "10-K", date(2026, 1, 1), None, "item_1a", "Risk Factors", "", "")

    diff = diff_paragraphs([TARIFF_OLD, CRYPTO], [TARIFF_NEW, AI])
    items = render_diff_items(diff, section("OLD"), section("NEW"))

    assert items[0] == f'<added accession="NEW" section="item_1a">{AI}</added>'
    assert items[1] == f'<removed accession="OLD" section="item_1a">{CRYPTO}</removed>'
    assert 'older accession="OLD"' in items[2] and 'newer accession="NEW"' in items[2]


def test_pack_items_respects_size() -> None:
    assert pack_items(["a" * 40, "b" * 40, "c" * 40], max_chars=90) == [
        "a" * 40 + "\n\n" + "b" * 40,
        "c" * 40,
    ]
