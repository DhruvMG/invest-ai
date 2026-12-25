"""Versioned prompt files in `research/prompts/` (e.g. `profile_v1.md`).

Changing a prompt means adding a new version file; the highest version is used.
Placeholders use `$name` (string.Template); values are inserted as-is.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from string import Template

PROMPT_DIR = Path(__file__).parent / "prompts"
_VERSIONED = re.compile(r"^(?P<name>[a-z_]+)_v(?P<version>\d+)\.md$")


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str  # e.g. "profile_v1"
    text: str

    def render(self, **values: str) -> str:
        return Template(self.text).substitute(values)


@cache
def load_prompt(name: str) -> Prompt:
    versions = []
    for path in PROMPT_DIR.glob(f"{name}_v*.md"):
        match = _VERSIONED.match(path.name)
        if match and match["name"] == name:
            versions.append((int(match["version"]), path))
    if not versions:
        raise FileNotFoundError(f"no prompt file {name}_v*.md in {PROMPT_DIR}")
    number, path = max(versions)
    return Prompt(name, f"{name}_v{number}", path.read_text(encoding="utf-8").strip())


def versions(*names: str) -> str:
    """The prompt version key for a task: every prompt file it uses."""
    return "+".join(load_prompt(n).version for n in ("system", *names))
