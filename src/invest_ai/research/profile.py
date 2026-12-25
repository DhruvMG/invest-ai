"""Business profile from the latest 10-K Item 1 (or the prospectus Business
section for a company with no 10-K yet)."""

from __future__ import annotations

from invest_ai.research.prompt_files import versions
from invest_ai.research.sections import SourceSection, fingerprint, load_sections
from invest_ai.research.tasks import (
    ResearchContext,
    TaskPlan,
    TaskResult,
    item_schema,
    list_tool,
    map_combine,
)

KIND = "profile"
TOPICS = ["business_model", "segments", "customers", "geography", "other"]
TOOL = list_tool(
    "record_profile",
    "Record the business profile as short claims, each with citations.",
    "claims",
    item_schema(topic={"type": "string", "enum": TOPICS}),
)
PROSPECTUS_FORMS = ("424B4", "S-1")  # the final prospectus first


def business_sections(ctx: ResearchContext) -> list[SourceSection]:
    """The latest 10-K's Item 1, else the latest prospectus Business section."""
    annual = load_sections(
        ctx.session, ctx.storage, ctx.company.id, forms=["10-K"], keys=["item_1"]
    )
    if annual:
        return annual[:1]
    prospectus = load_sections(
        ctx.session, ctx.storage, ctx.company.id, forms=PROSPECTUS_FORMS, keys=["business"]
    )
    prospectus.sort(key=lambda s: PROSPECTUS_FORMS.index(s.form))
    return prospectus[:1]


def plan(ctx: ResearchContext) -> TaskPlan | None:
    sections = business_sections(ctx)
    if not sections:
        return None

    def execute() -> TaskResult:
        claims, tally = map_combine(
            ctx,
            kind=KIND,
            sections=sections,
            map_prompt="profile",
            combine_prompt="profile_combine",
            tool=TOOL,
            list_field="claims",
        )
        return TaskResult({"claims": claims, **tally.summary()}, tally.rate)

    return TaskPlan(
        KIND,
        fingerprint(sections),
        versions("profile", "profile_combine"),
        ctx.settings.llm_model_for(KIND),
        execute,
    )
