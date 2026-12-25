"""The research cache: `research_outputs`, keyed by kind + input hash + prompt
version + model. A cache hit makes no LLM calls."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from invest_ai.db.models import ResearchOutput
from invest_ai.research.tasks import TaskPlan, TaskResult


def cached_output(session: Session, company_id: int, plan: TaskPlan) -> ResearchOutput | None:
    return session.scalar(
        select(ResearchOutput).where(
            ResearchOutput.company_id == company_id,
            ResearchOutput.kind == plan.kind,
            ResearchOutput.input_hash == plan.input_hash,
            ResearchOutput.prompt_version == plan.prompt_version,
            ResearchOutput.model == plan.model,
        )
    )


def save_output(session: Session, company_id: int, plan: TaskPlan, result: TaskResult) -> None:
    values = {
        "company_id": company_id,
        "kind": plan.kind,
        "input_hash": plan.input_hash,
        "prompt_version": plan.prompt_version,
        "model": plan.model,
        "output": result.output,
        "citations_valid": result.citations_valid,
    }
    statement = insert(ResearchOutput).values(**values)
    session.execute(
        statement.on_conflict_do_update(
            constraint="uq_research_outputs_key",
            set_={
                "output": statement.excluded.output,
                "citations_valid": statement.excluded.citations_valid,
                "created_at": func.now(),
            },
        )
    )
    session.commit()


def latest_outputs(session: Session, company_id: int) -> dict[str, ResearchOutput]:
    """The newest output of each kind, for reports and the app."""
    rows = session.scalars(
        select(ResearchOutput)
        .where(ResearchOutput.company_id == company_id)
        .order_by(ResearchOutput.created_at, ResearchOutput.id)
    )
    return {row.kind: row for row in rows}
