"""Shared machinery for research tasks.

- JSON schemas for claims with citations (strict tool use).
- `checked_calls`: run requests, check every quote, and re-run once (with the
  failures listed) any request whose share of kept claims is below 80%.
- `map_combine`: one request per 60,000-character group of section text; when
  there is more than one group, a combine request merges their checked items.
- `TaskPlan`: what the service needs to look up the cache before running.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from invest_ai.config import Settings
from invest_ai.db.models import Company
from invest_ai.research.citations import CheckResult, SectionTexts, check_items, failure_notes
from invest_ai.research.llm import LlmRequest, Tool
from invest_ai.research.prompt_files import load_prompt
from invest_ai.research.runner import CallRunner
from invest_ai.research.sections import (
    SourceSection,
    TextStore,
    chunk_sections,
    pack_chunks,
    render_chunks,
    section_texts,
)

RERUN_BELOW = 0.8
PARTIALLY_VERIFIED = "partially verified"

CITATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "accession": {"type": "string"},
        "section": {"type": "string"},
        "quote": {"type": "string"},
    },
    "required": ["accession", "section", "quote"],
    "additionalProperties": False,
}

RETRY_NOTES = """
A previous answer to this request had claims rejected because their quotes were
not found word for word in the named section. Copy quotes exactly, or leave the
claim out:
{notes}
"""


def item_schema(claim_field: str = "claim", **extra: Mapping[str, Any]) -> dict[str, Any]:
    properties: dict[str, Any] = {
        **extra,
        claim_field: {"type": "string"},
        "citations": {"type": "array", "items": CITATION_SCHEMA},
    }
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def list_tool(name: str, description: str, list_field: str, item: Mapping[str, Any]) -> Tool:
    return Tool(
        name=name,
        description=description,
        schema={
            "type": "object",
            "properties": {list_field: {"type": "array", "items": item}},
            "required": [list_field],
            "additionalProperties": False,
        },
    )


@dataclass
class ResearchContext:
    session: Session
    storage: TextStore
    runner: CallRunner
    settings: Settings
    company: Company
    today: date


@dataclass(frozen=True)
class TaskResult:
    output: dict[str, Any]
    citations_valid: float | None


@dataclass(frozen=True)
class TaskPlan:
    kind: str
    input_hash: str
    prompt_version: str
    model: str
    execute: Callable[[], TaskResult]


@dataclass
class Tally:
    """Claims produced and kept across every request of a task."""

    total: int = 0
    kept: int = 0
    removed_reasons: list[str] = field(default_factory=list)

    def add(self, result: CheckResult) -> None:
        self.total += result.total
        self.kept += len(result.kept)
        self.removed_reasons.extend(f"{r.claim.claim[:80]}: {r.reason}" for r in result.removed)

    @property
    def rate(self) -> float:
        return 1.0 if self.total == 0 else self.kept / self.total

    def summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "claims_total": self.total,
            "claims_kept": self.kept,
            "citations_valid": round(self.rate, 4),
        }
        if self.rate < RERUN_BELOW:
            out["badge"] = PARTIALLY_VERIFIED
        return out


def build_request(
    ctx: ResearchContext, kind: str, task: str, prompt_name: str, tool: Tool, **values: str
) -> LlmRequest:
    return LlmRequest(
        task=task,
        model=ctx.settings.llm_model_for(kind),
        system=load_prompt("system").text,
        prompt=load_prompt(prompt_name).render(**values),
        tool=tool,
        max_tokens=ctx.settings.llm_max_tokens,
    )


def retry_block(notes: str) -> str:
    return RETRY_NOTES.format(notes=notes) if notes else ""


RequestMaker = Callable[[str], LlmRequest]  # retry notes -> request


def checked_calls(
    ctx: ResearchContext,
    makers: Sequence[RequestMaker],
    list_field: str,
    sections: SectionTexts,
    claim_field: str = "claim",
) -> list[tuple[list[dict[str, Any]], CheckResult]]:
    first = ctx.runner.run_many([make("") for make in makers])
    results = [check_items(d.get(list_field) or [], sections, claim_field) for d in first]
    retry = [i for i, (_, r) in enumerate(results) if r.removed and r.citations_valid < RERUN_BELOW]
    if retry:
        second = ctx.runner.run_many(
            [makers[i](failure_notes(results[i][1].removed)) for i in retry]
        )
        for i, data in zip(retry, second, strict=True):
            again = check_items(data.get(list_field) or [], sections, claim_field)
            if again[1].citations_valid >= results[i][1].citations_valid:
                results[i] = again
    return results


def map_combine(
    ctx: ResearchContext,
    *,
    kind: str,
    sections: Sequence[SourceSection],
    map_prompt: str,
    combine_prompt: str,
    tool: Tool,
    list_field: str,
    claim_field: str = "claim",
    values: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]], Tally]:
    texts = section_texts(sections)
    groups = pack_chunks(chunk_sections(sections))
    extra = dict(values or {})
    task = kind if len(groups) == 1 else f"{kind}.part"

    def maker(group_text: str) -> RequestMaker:
        return lambda notes: build_request(
            ctx,
            kind,
            task,
            map_prompt,
            tool,
            sections=group_text,
            retry_notes=retry_block(notes),
            **extra,
        )

    makers = [maker(render_chunks(g)) for g in groups]
    tally = Tally()
    items: list[dict[str, Any]] = []
    for kept, result in checked_calls(ctx, makers, list_field, texts, claim_field):
        tally.add(result)
        items.extend(kept)
    if len(groups) <= 1:
        return items, tally

    notes_json = json.dumps(items, ensure_ascii=False, indent=1)

    def combine(notes: str) -> LlmRequest:
        return build_request(
            ctx,
            kind,
            kind,
            combine_prompt,
            tool,
            notes=notes_json,
            retry_notes=retry_block(notes),
            **extra,
        )

    ((combined, result),) = checked_calls(ctx, [combine], list_field, texts, claim_field)
    removed_at_combine = result.total - len(result.kept)
    tally.total += removed_at_combine  # claims the combine step invented and lost
    tally.removed_reasons.extend(r.reason for r in result.removed)
    return combined, tally
