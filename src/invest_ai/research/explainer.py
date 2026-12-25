"""Valuation explainer: the LLM explains `valuation_runs.results`, and code checks
every number it writes against that JSON.

A number in the text matches when some value in the results (including numbers
inside strings such as dates and skip reasons) rounds to it at the precision it
was written, read as-is, as a percentage (x 100) or scaled by billion/million.
A sentence with any unmatched number is removed.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from invest_ai.research.llm import Tool
from invest_ai.research.prompt_files import versions
from invest_ai.research.tasks import ResearchContext, TaskPlan, TaskResult, build_request

_NUMBER = re.compile(
    r"(?<![\w.])(?P<sign>-)?\$?(?P<int>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<dec>\d+))?"
    r"(?:\s*(?P<unit>%|x\b|\u00d7|bn\b|billion\b|million\b|m\b))?",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=\S)")
_SCALE = {"bn": 1e9, "billion": 1e9, "million": 1e6, "m": 1e6}


@dataclass(frozen=True)
class WrittenNumber:
    value: float
    decimals: int
    unit: str  # "", "%", "x", "billion", "million"


@dataclass(frozen=True)
class ExplainerCheck:
    paragraphs: tuple[str, ...]
    removed: tuple[str, ...]


def numbers_in(text: str) -> list[WrittenNumber]:
    found = []
    for m in _NUMBER.finditer(text):
        dec = m.group("dec") or ""
        value = float(m.group("int").replace(",", "") + ("." + dec if dec else ""))
        if m.group("sign"):
            value = -value
        unit = (m.group("unit") or "").lower()
        unit = {"\u00d7": "x", "bn": "billion", "m": "million"}.get(unit, unit)
        found.append(WrittenNumber(value, len(dec), unit))
    return found


def result_values(results: Any) -> list[float]:
    """Every number in the results JSON, including numbers inside strings."""
    values: list[float] = []

    def walk(node: Any) -> None:
        if isinstance(node, bool) or node is None:
            return
        if isinstance(node, int | float):
            values.append(float(node))
        elif isinstance(node, str):
            values.extend(n.value for n in numbers_in(node.replace("-", " ")))
        elif isinstance(node, Mapping):
            for item in node.values():
                walk(item)
        elif isinstance(node, Sequence):
            for item in node:
                walk(item)

    walk(results)
    return values


def _candidates(value: float, unit: str) -> Iterable[float]:
    if unit == "%":
        return (value * 100, value)
    if unit in ("billion", "million"):
        return (value / _SCALE[unit],)
    return (value, abs(value))


def number_allowed(written: WrittenNumber, values: Iterable[float]) -> bool:
    tolerance = 0.5 * 10**-written.decimals + 1e-9
    return any(
        abs(abs(candidate) - abs(written.value)) <= tolerance
        for value in values
        for candidate in _candidates(value, written.unit)
    )


def split_sentences(paragraph: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(paragraph.strip()) if s.strip()]


def check_explanation(paragraphs: Iterable[str], results: Any) -> ExplainerCheck:
    values = result_values(results)
    kept_paragraphs: list[str] = []
    removed: list[str] = []
    for paragraph in paragraphs:
        kept = []
        for sentence in split_sentences(paragraph):
            if all(number_allowed(n, values) for n in numbers_in(sentence)):
                kept.append(sentence)
            else:
                removed.append(sentence)
        if kept:
            kept_paragraphs.append(" ".join(kept))
    return ExplainerCheck(tuple(kept_paragraphs), tuple(removed))


# --- the task ----------------------------------------------------------------------

KIND = "explainer"
EXPLAINER_TOOL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"paragraphs": {"type": "array", "items": {"type": "string"}}},
    "required": ["paragraphs"],
    "additionalProperties": False,
}


TOOL = Tool(
    "record_explanation",
    "Record the explanation as short paragraphs of plain text.",
    EXPLAINER_TOOL_SCHEMA,
)


def plan(ctx: ResearchContext, results: Mapping[str, Any]) -> TaskPlan:
    """The explainer for one valuation run's results (JSON only, no filings)."""
    results_json = json.dumps(results, sort_keys=True, ensure_ascii=False, indent=1)

    def execute() -> TaskResult:
        request = build_request(
            ctx,
            KIND,
            KIND,
            "explainer",
            TOOL,
            company=ctx.company.name,
            ticker=ctx.company.ticker,
            results=results_json,
        )
        data = ctx.runner.run(request)
        checked = check_explanation(data.get("paragraphs") or [], results)
        written = len(checked.removed) + sum(len(split_sentences(p)) for p in checked.paragraphs)
        output = {
            "paragraphs": list(checked.paragraphs),
            "sentences_removed": list(checked.removed),
            "numbers_valid": 1.0 if written == 0 else 1 - len(checked.removed) / written,
        }
        return TaskResult(output, None)

    return TaskPlan(
        KIND,
        hashlib.sha256(results_json.encode()).hexdigest(),
        versions("explainer"),
        ctx.settings.llm_model_for(KIND),
        execute,
    )
