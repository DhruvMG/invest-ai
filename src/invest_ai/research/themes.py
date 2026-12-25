"""Management themes, guidance changes and tone shifts from MD&A and earnings
releases: the latest 10-K's Item 7, 10-Q MD&As and 8-K Exhibit 99.1 releases
from the last 12 months (or the prospectus MD&A for a newly listed company).
Sections too short to be real MD&A (a cross-reference to an exhibit) are skipped.
"""

from __future__ import annotations

from datetime import timedelta

from invest_ai.research.prompt_files import versions
from invest_ai.research.sections import EX99_SECTION, SourceSection, fingerprint, load_sections
from invest_ai.research.tasks import (
    ResearchContext,
    TaskPlan,
    TaskResult,
    item_schema,
    list_tool,
    map_combine,
)

KIND = "themes"
LOOKBACK = timedelta(days=365)
KINDS = ["theme", "guidance_change", "tone_shift"]
TOOL = list_tool(
    "record_themes",
    "Record management's themes, guidance changes and tone shifts, each with citations.",
    "findings",
    item_schema(kind={"type": "string", "enum": KINDS}, title={"type": "string"}),
)


def theme_sections(ctx: ResearchContext) -> list[SourceSection]:
    def load(forms: list[str], keys: list[str]) -> list[SourceSection]:
        return load_sections(ctx.session, ctx.storage, ctx.company.id, forms=forms, keys=keys)

    since = ctx.today - LOOKBACK
    annual = load(["10-K"], ["item_7"])[:1] or load(["424B4", "S-1"], ["mdna"])[:1]
    quarterly = [s for s in load(["10-Q"], ["part1_item_2"]) if s.filed_at >= since]
    releases = [s for s in load(["8-K"], [EX99_SECTION]) if s.filed_at >= since]
    chosen = annual + quarterly + releases
    return sorted(chosen, key=lambda s: (s.filed_at, s.accession))  # oldest first: time order


def plan(ctx: ResearchContext) -> TaskPlan | None:
    sections = theme_sections(ctx)
    if not sections:
        return None

    def execute() -> TaskResult:
        findings, tally = map_combine(
            ctx,
            kind=KIND,
            sections=sections,
            map_prompt="themes",
            combine_prompt="themes_combine",
            tool=TOOL,
            list_field="findings",
        )
        sources = [
            {
                "accession": s.accession,
                "form": s.form,
                "filed": s.filed_at.isoformat(),
                "section": s.key,
            }
            for s in sections
        ]
        return TaskResult({"findings": findings, "sources": sources, **tally.summary()}, tally.rate)

    return TaskPlan(
        KIND,
        fingerprint(sections),
        versions("themes", "themes_combine"),
        ctx.settings.llm_model_for(KIND),
        execute,
    )
