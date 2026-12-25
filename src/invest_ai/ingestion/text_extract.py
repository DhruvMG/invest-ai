"""Filing HTML to plain text, split into sections with character offsets.

Text: inline XBRL tags are unwrapped (their text kept), the hidden XBRL header,
scripts and styles are dropped, and tables that are mostly numbers are removed.

Sections, by form:
- 10-K: Item 1 (Business), 1A (Risk Factors), 7 (MD&A), 7A (Market Risk).
- 10-Q: Part I Item 2 (MD&A), Part I Item 3 (Market Risk), Part II Item 1A.
- S-1 / 424B4: the "Business", "Risk Factors" and MD&A headings.
- Anything else (8-K Exhibit 99.1): no sections.

The table of contents repeats every heading, so for each section the heading
that starts the longest stretch of text before the next heading is used.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass

from bs4 import BeautifulSoup, Tag, XMLParsedAsHTMLWarning

DASHES = "\u2013\u2014"  # en and em dash
NUMERIC_CELL = re.compile(rf"^[\s$€£%().,\-{DASHES}]*\d[\d\s$€£%().,\-{DASHES}]*$")
NUMERIC_TABLE_SHARE = 0.4


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    start: int
    end: int

    def as_json(self) -> dict[str, int | str]:
        return {"title": self.title, "start": self.start, "end": self.end}


# --- HTML to text -----------------------------------------------------------------


def _is_numeric_table(table: Tag) -> bool:
    cells = [c.get_text(" ", strip=True) for c in table.find_all(["td", "th"])]
    cells = [c for c in cells if c]
    if not cells:
        return True
    numeric = sum(1 for c in cells if NUMERIC_CELL.match(c))
    return numeric / len(cells) >= NUMERIC_TABLE_SHARE


def html_to_text(html: str | bytes) -> str:
    # Inline XBRL filings are XHTML with an XML prologue; parsing them as HTML is
    # what we want (tags are unwrapped, not interpreted), so the warning is noise.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(["script", "style", "ix:header"]):
        tag.decompose()
    for tag in soup.find_all(style=re.compile(r"display:\s*none", re.IGNORECASE)):
        tag.decompose()
    for table in soup.find_all("table"):
        if _is_numeric_table(table):
            table.decompose()
    for tag in soup.find_all(re.compile(r"^ix:")):
        tag.unwrap()
    text = soup.get_text("\n")
    lines = (re.sub(r"[ \t\xa0\u200b]+", " ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


# --- section headings ---------------------------------------------------------------

ITEM_HEADING = re.compile(rf"^item\s*(\d{{1,2}}[a-c]?)\s*[.:\-{DASHES}]?\s*(.*)$", re.IGNORECASE)
PART_HEADING = re.compile(r"^part\s+(iv|iii|ii|i)\b", re.IGNORECASE)

TEN_K_SECTIONS = {
    "1": ("item_1", "Business"),
    "1a": ("item_1a", "Risk Factors"),
    "7": ("item_7", "Management's Discussion and Analysis"),
    "7a": ("item_7a", "Quantitative and Qualitative Disclosures About Market Risk"),
}
TEN_Q_SECTIONS = {
    ("i", "2"): ("part1_item_2", "Management's Discussion and Analysis"),
    ("i", "3"): ("part1_item_3", "Quantitative and Qualitative Disclosures About Market Risk"),
    ("ii", "1a"): ("part2_item_1a", "Risk Factors"),
}
PROSPECTUS_SECTIONS = {
    "business": ("business", "Business"),
    "risk factors": ("risk_factors", "Risk Factors"),
    "management's discussion and analysis of financial condition and results of operations": (
        "mdna",
        "Management's Discussion and Analysis",
    ),
}
# Major prospectus headings that end the sections above.
PROSPECTUS_BOUNDARIES = frozenset(
    {
        *PROSPECTUS_SECTIONS,
        "prospectus summary",
        "special note regarding forward-looking statements",
        "use of proceeds",
        "dividend policy",
        "capitalization",
        "dilution",
        "management",
        "executive compensation",
        "certain relationships and related party transactions",
        "principal stockholders",
        "description of capital stock",
        "shares eligible for future sale",
        "underwriting",
        "legal matters",
        "experts",
        "where you can find more information",
        "index to consolidated financial statements",
        "index to financial statements",
    }
)


@dataclass(frozen=True)
class _Heading:
    offset: int
    key: str | None  # the section this heading starts, if it is one we keep
    title: str


def _line_offsets(text: str) -> list[tuple[int, str]]:
    offsets: list[tuple[int, str]] = []
    pos = 0
    for line in text.split("\n"):
        offsets.append((pos, line))
        pos += len(line) + 1
    return offsets


def _normalise_heading(line: str) -> str:
    return re.sub(r"\s+", " ", line.replace("\u2019", "'")).strip().rstrip(".").lower()


def _ten_k_headings(text: str) -> list[_Heading]:
    headings = []
    for offset, line in _line_offsets(text):
        m = ITEM_HEADING.match(line)
        if m and len(line) < 200:
            number = m.group(1).lower()
            key, title = TEN_K_SECTIONS.get(number, (None, line))
            headings.append(_Heading(offset, key, title))
    return headings


def _ten_q_headings(text: str) -> list[_Heading]:
    headings = []
    part = "i"
    for offset, line in _line_offsets(text):
        p = PART_HEADING.match(line)
        if p and len(line) < 200:
            part = p.group(1).lower()
            headings.append(_Heading(offset, None, line))
            continue
        m = ITEM_HEADING.match(line)
        if m and len(line) < 200:
            key, title = TEN_Q_SECTIONS.get((part, m.group(1).lower()), (None, line))
            headings.append(_Heading(offset, key, title))
    return headings


def _prospectus_headings(text: str) -> list[_Heading]:
    headings = []
    for offset, line in _line_offsets(text):
        norm = _normalise_heading(line)
        if norm in PROSPECTUS_BOUNDARIES:
            key, title = PROSPECTUS_SECTIONS.get(norm, (None, line))
            headings.append(_Heading(offset, key, title))
    return headings


def _pick_sections(headings: list[_Heading], text_length: int) -> list[Section]:
    """For each wanted key, the occurrence with the most text before the next heading."""
    best: dict[str, Section] = {}
    for i, heading in enumerate(headings):
        if heading.key is None:
            continue
        end = headings[i + 1].offset if i + 1 < len(headings) else text_length
        current = best.get(heading.key)
        if current is None or end - heading.offset > current.end - current.start:
            best[heading.key] = Section(heading.key, heading.title, heading.offset, end)
    return sorted(best.values(), key=lambda s: s.start)


def split_sections(text: str, form: str) -> list[Section]:
    base = form.upper().removesuffix("/A")
    if base == "10-K":
        headings = _ten_k_headings(text)
    elif base == "10-Q":
        headings = _ten_q_headings(text)
    elif base in {"S-1", "424B4"}:
        headings = _prospectus_headings(text)
    else:
        return []
    return _pick_sections(headings, len(text))
