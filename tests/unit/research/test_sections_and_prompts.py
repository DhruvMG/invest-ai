from datetime import date

import pytest

from invest_ai.research.prompt_files import PROMPT_DIR, load_prompt, versions
from invest_ai.research.sections import (
    SourceSection,
    chunk_sections,
    fingerprint,
    pack_chunks,
    render_chunks,
    split_text,
)


def section(text: str, key: str = "item_1", acc: str = "A-1") -> SourceSection:
    return SourceSection(
        acc, "10-K", date(2026, 2, 1), date(2025, 12, 31), key, "Business", text, ""
    )


def test_split_text_at_line_breaks() -> None:
    text = "\n".join(["a" * 30, "b" * 30, "c" * 30])
    assert split_text(text, max_chars=70) == ["a" * 30 + "\n" + "b" * 30, "c" * 30]
    assert split_text("x" * 25, max_chars=10) == ["x" * 10, "x" * 10, "x" * 5]


def test_long_sections_split_and_small_ones_pack_together() -> None:
    chunks = chunk_sections([section("a" * 50 + "\n" + "b" * 50), section("c" * 20, "item_7")], 60)

    assert [(c.section.key, c.part, c.parts) for c in chunks] == [
        ("item_1", 1, 2),
        ("item_1", 2, 2),
        ("item_7", 1, 1),
    ]
    assert [len(g) for g in pack_chunks(chunks, 75)] == [1, 2]


def test_render_names_accession_section_and_part() -> None:
    chunks = chunk_sections([section("a" * 50 + "\n" + "b" * 50)], 60)
    text = render_chunks(chunks[:1])
    assert text.startswith(
        '<section accession="A-1" section="item_1" form="10-K" filed="2026-02-01" '
        'period="2025-12-31" title="Business" part="1 of 2">'
    )


def test_fingerprint_changes_with_text() -> None:
    assert fingerprint([section("x")]) == fingerprint([section("x")])
    assert fingerprint([section("x")]) != fingerprint([section("y")])
    assert fingerprint([section("x")]) != fingerprint([section("x")], "sic=3571")


LATEST = {"peers": 3}  # prompts revised since v1
PLACEHOLDERS = {
    "profile": {"sections", "retry_notes"},
    "profile_combine": {"notes", "retry_notes"},
    "competitors": {"sections", "retry_notes"},
    "peers": {"company", "ticker", "profile", "size", "candidates"},
    "risks": {"paragraphs", "new_label", "old_label", "retry_notes"},
    "risks_first": {"sections", "retry_notes"},
    "risks_first_combine": {"notes", "retry_notes"},
    "themes": {"sections", "retry_notes"},
    "themes_combine": {"notes", "retry_notes"},
    "explainer": {"company", "ticker", "results"},
}


@pytest.mark.parametrize("name", sorted(PLACEHOLDERS))
def test_every_prompt_renders_with_its_values(name: str) -> None:
    prompt = load_prompt(name)
    rendered = prompt.render(**{key: f"<{key}>" for key in PLACEHOLDERS[name]})
    assert "$" not in rendered
    assert prompt.version == f"{name}_v{LATEST.get(name, 1)}"


def test_every_prompt_file_is_covered() -> None:
    names = {p.name.rsplit("_v", 1)[0] for p in PROMPT_DIR.glob("*_v*.md")}
    assert names == set(PLACEHOLDERS) | {"system"}


def test_version_key_lists_system_first() -> None:
    assert versions("profile", "profile_combine") == "system_v1+profile_v1+profile_combine_v1"
