"""Risk-factor changes between the last two 10-Ks' Item 1A.

Code first lines up the two years' paragraphs: identical or near-identical
paragraphs are dropped, and only added, removed and reworded paragraphs go to
the LLM, which records the material changes with quotes from both years. This
keeps requests small (Item 1A often runs past 100,000 characters) and makes the
LLM's job a comparison it can see.

With only one annual risk disclosure (first year after listing), the main risks
are summarised instead and the output says so.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz, process

from invest_ai.research.citations import normalise
from invest_ai.research.profile import PROSPECTUS_FORMS
from invest_ai.research.prompt_files import versions
from invest_ai.research.sections import CHUNK_CHARS, SourceSection, fingerprint, load_sections
from invest_ai.research.tasks import (
    RequestMaker,
    ResearchContext,
    Tally,
    TaskPlan,
    TaskResult,
    build_request,
    checked_calls,
    item_schema,
    list_tool,
    map_combine,
    retry_block,
)

KIND = "risks"
FIRST_DISCLOSURE_NOTE = "first annual disclosure; no year-on-year comparison yet"
MIN_PARAGRAPH_CHARS = 40  # page footers and short headings
SAME_RATIO = 95.0  # at or above: an unchanged paragraph (dates, tidy-ups)
REWORDED_RATIO = 60.0  # between this and SAME_RATIO: the same risk, reworded

CHANGES_TOOL = list_tool(
    "record_risk_changes",
    "Record the material risk-factor changes, each with citations.",
    "changes",
    item_schema(change={"type": "string", "enum": ["added", "removed", "reworded"]}),
)
FIRST_TOOL = list_tool(
    "record_main_risks",
    "Record the main risks, each with a short title and citations.",
    "risks",
    item_schema(title={"type": "string"}),
)


@dataclass
class ParagraphDiff:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    reworded: list[tuple[str, str]] = field(default_factory=list)  # (old, new)

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.reworded)


def paragraphs(text: str) -> list[str]:
    return [line.strip() for line in text.split("\n") if len(line.strip()) >= MIN_PARAGRAPH_CHARS]


def diff_paragraphs(old: Sequence[str], new: Sequence[str]) -> ParagraphDiff:
    old_norm = [normalise(p) for p in old]
    unmatched_old: dict[int, str] = dict(enumerate(old_norm))
    by_text: dict[str, list[int]] = {}
    for i, text in enumerate(old_norm):
        by_text.setdefault(text, []).append(i)
    diff = ParagraphDiff()
    new_left: list[int] = []
    for j, paragraph in enumerate(new):
        same = by_text.get(normalise(paragraph))
        if same:
            del unmatched_old[same.pop(0)]
        else:
            new_left.append(j)
    for j in new_left:
        text = normalise(new[j])
        match = process.extractOne(
            text, unmatched_old, scorer=fuzz.ratio, score_cutoff=REWORDED_RATIO
        )
        if match is None:
            diff.added.append(new[j])
            continue
        _, score, i = match
        del unmatched_old[i]
        if score < SAME_RATIO:
            diff.reworded.append((old[i], new[j]))
    diff.removed = [old[i] for i in sorted(unmatched_old)]
    return diff


def render_diff_items(diff: ParagraphDiff, old: SourceSection, new: SourceSection) -> list[str]:
    def tag(name: str, section: SourceSection, text: str) -> str:
        return f'<{name} accession="{section.accession}" section="{section.key}">{text}</{name}>'

    items = [tag("added", new, p) for p in diff.added]
    items += [tag("removed", old, p) for p in diff.removed]
    items += [
        f"<reworded>\n{tag('older', old, o)}\n{tag('newer', new, n)}\n</reworded>"
        for o, n in diff.reworded
    ]
    return items


def pack_items(items: Sequence[str], max_chars: int = CHUNK_CHARS) -> list[str]:
    groups: list[list[str]] = []
    size = 0
    for item in items:
        if groups and size + len(item) <= max_chars:
            groups[-1].append(item)
            size += len(item)
        else:
            groups.append([item])
            size = len(item)
    return ["\n\n".join(g) for g in groups]


def _label(section: SourceSection) -> str:
    return f"{section.form} filed {section.filed_at.isoformat()} (accession {section.accession})"


def _compare(ctx: ResearchContext, old: SourceSection, new: SourceSection) -> TaskResult:
    diff = diff_paragraphs(paragraphs(old.text), paragraphs(new.text))
    base: dict[str, Any] = {
        "mode": "comparison",
        "newer": new.accession,
        "older": old.accession,
        "paragraphs_added": len(diff.added),
        "paragraphs_removed": len(diff.removed),
        "paragraphs_reworded": len(diff.reworded),
    }
    if diff.empty:
        return TaskResult({**base, "changes": [], **Tally().summary()}, 1.0)
    groups = pack_items(render_diff_items(diff, old, new))
    task = KIND if len(groups) == 1 else f"{KIND}.part"

    def maker(group: str) -> RequestMaker:
        return lambda notes: build_request(
            ctx,
            KIND,
            task,
            "risks",
            CHANGES_TOOL,
            paragraphs=group,
            new_label=_label(new),
            old_label=_label(old),
            retry_notes=retry_block(notes),
        )

    texts = {(old.accession, old.key): old.text, (new.accession, new.key): new.text}
    tally = Tally()
    changes: list[dict[str, Any]] = []
    for kept, result in checked_calls(ctx, [maker(g) for g in groups], "changes", texts):
        tally.add(result)
        changes.extend(kept)
    return TaskResult({**base, "changes": changes, **tally.summary()}, tally.rate)


def _first(ctx: ResearchContext, section: SourceSection) -> TaskResult:
    risks, tally = map_combine(
        ctx,
        kind=KIND,
        sections=[section],
        map_prompt="risks_first",
        combine_prompt="risks_first_combine",
        tool=FIRST_TOOL,
        list_field="risks",
    )
    output = {
        "mode": "first_disclosure",
        "note": FIRST_DISCLOSURE_NOTE,
        "source": section.accession,
        "risks": risks,
        **tally.summary(),
    }
    return TaskResult(output, tally.rate)


def risk_sections(ctx: ResearchContext) -> list[SourceSection]:
    """The last two 10-Ks' Item 1A, newest first; else the latest prospectus's."""
    annual = load_sections(
        ctx.session, ctx.storage, ctx.company.id, forms=["10-K"], keys=["item_1a"]
    )
    if annual:
        return annual[:2]
    prospectus = load_sections(
        ctx.session, ctx.storage, ctx.company.id, forms=PROSPECTUS_FORMS, keys=["risk_factors"]
    )
    prospectus.sort(key=lambda s: PROSPECTUS_FORMS.index(s.form))
    return prospectus[:1]


def plan(ctx: ResearchContext) -> TaskPlan | None:
    sections = risk_sections(ctx)
    if not sections:
        return None
    if len(sections) == 2:
        new, old = sections

        def execute() -> TaskResult:
            return _compare(ctx, old, new)

        prompts = versions("risks")
    else:

        def execute() -> TaskResult:
            return _first(ctx, sections[0])

        prompts = versions("risks_first", "risks_first_combine")
    return TaskPlan(KIND, fingerprint(sections), prompts, ctx.settings.llm_model_for(KIND), execute)
