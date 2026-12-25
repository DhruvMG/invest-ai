"""Filing sections for the LLM: load from storage, chunk, render, fingerprint.

Only the sections a task needs are sent. A section longer than 60,000
characters is split at line breaks into parts; small parts from different
sections are packed together into one request up to the same size.
An 8-K's Exhibit 99.1 has no sections: its whole text is section `ex99_1`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from invest_ai.db.models import Document

CHUNK_CHARS = 60_000
EX99_SECTION = "ex99_1"
EX99_TITLE = "Exhibit 99.1 (earnings release)"
MIN_SECTION_CHARS = 2_000  # shorter sections are cross-references ("see Exhibit 13")


class TextStore(Protocol):
    def get(self, uri: str) -> bytes: ...


@dataclass(frozen=True)
class SourceSection:
    accession: str
    form: str
    filed_at: date
    period: date | None
    key: str
    title: str
    text: str
    url: str


@dataclass(frozen=True)
class Chunk:
    section: SourceSection
    part: int
    parts: int
    text: str


def load_sections(
    session: Session,
    storage: TextStore,
    company_id: int,
    *,
    forms: Collection[str],
    keys: Collection[str],
    min_chars: int = MIN_SECTION_CHARS,
) -> list[SourceSection]:
    """Sections of the company's stored filings, newest filing first."""
    documents = session.scalars(
        select(Document)
        .where(Document.company_id == company_id, Document.form.in_(list(forms)))
        .order_by(Document.filed_at.desc(), Document.id.desc())
    ).all()
    found = []
    for doc in documents:
        if doc.text_uri is None:
            continue
        wanted = (
            {EX99_SECTION: None}
            if doc.form == "8-K"
            else {k: v for k, v in doc.sections.items() if k in keys}
        )
        if not wanted or (doc.form == "8-K" and EX99_SECTION not in keys):
            continue
        text = storage.get(doc.text_uri).decode("utf-8")
        for key, bounds in wanted.items():
            body = text if bounds is None else text[int(bounds["start"]) : int(bounds["end"])]
            if len(body) < min_chars:
                continue
            title = EX99_TITLE if bounds is None else str(bounds.get("title", key))
            found.append(
                SourceSection(
                    doc.accession,
                    doc.form,
                    doc.filed_at,
                    doc.period_of_report,
                    key,
                    title,
                    body,
                    doc.source_url,
                )
            )
    return found


def split_text(text: str, max_chars: int = CHUNK_CHARS) -> list[str]:
    """Split at line breaks into pieces of at most max_chars (a longer line is cut)."""
    pieces: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.split("\n"):
        while len(line) > max_chars:
            pieces.extend(["\n".join(current)] if current else [])
            current, size = [], 0
            pieces.append(line[:max_chars])
            line = line[max_chars:]
        if size + len(line) + 1 > max_chars and current:
            pieces.append("\n".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        pieces.append("\n".join(current))
    return [p for p in pieces if p.strip()]


def chunk_sections(sections: Iterable[SourceSection], max_chars: int = CHUNK_CHARS) -> list[Chunk]:
    chunks: list[Chunk] = []
    for section in sections:
        parts = split_text(section.text, max_chars)
        chunks.extend(Chunk(section, i + 1, len(parts), p) for i, p in enumerate(parts))
    return chunks


def pack_chunks(chunks: Sequence[Chunk], max_chars: int = CHUNK_CHARS) -> list[list[Chunk]]:
    """Group chunks into requests of at most max_chars of filing text, in order."""
    groups: list[list[Chunk]] = []
    size = 0
    for chunk in chunks:
        if groups and size + len(chunk.text) <= max_chars:
            groups[-1].append(chunk)
            size += len(chunk.text)
        else:
            groups.append([chunk])
            size = len(chunk.text)
    return groups


def render_chunks(chunks: Iterable[Chunk]) -> str:
    blocks = []
    for c in chunks:
        s = c.section
        period = f' period="{s.period.isoformat()}"' if s.period else ""
        part = f' part="{c.part} of {c.parts}"' if c.parts > 1 else ""
        blocks.append(
            f'<section accession="{s.accession}" section="{s.key}" form="{s.form}" '
            f'filed="{s.filed_at.isoformat()}"{period} title="{s.title}"{part}>\n'
            f"{c.text}\n</section>"
        )
    return "\n\n".join(blocks)


def section_texts(sections: Iterable[SourceSection]) -> dict[tuple[str, str], str]:
    return {(s.accession, s.key): s.text for s in sections}


def fingerprint(sections: Iterable[SourceSection], *extra: str) -> str:
    """Hash of the inputs: which sections, and their exact text."""
    digest = hashlib.sha256()
    for s in sections:
        text_hash = hashlib.sha256(s.text.encode()).hexdigest()
        digest.update(f"{s.accession}|{s.key}|{text_hash}\n".encode())
    for item in extra:
        digest.update(item.encode())
    return digest.hexdigest()
