"""Section-aware diffing of two wikitext revisions of the same page.

A plain diff of a large page is far too big for an LLM to read in one go, so
the page is split by heading first.  That gives a compact list of changed
sections, whose diffs can then be requested individually.

The diff works on wikitext rather than on converted Markdown because templates
are always expanded in their *current* form: rendering an old revision can show
values (e.g. auto-generated packet IDs) that were never part of it.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from difflib import unified_diff

LEAD = "(lead)"
_SEPARATOR = " > "

_HEADING_RE = re.compile(
    r"^(={1,6})[ \t]*(.+?)[ \t]*\1[ \t]*(?:<!--.*?-->[ \t]*)*$", re.MULTILINE
)
# "== x ==" inside these is literal text, not a heading.
_LITERAL_RE = re.compile(
    r"<!--.*?-->|<(nowiki|pre|syntaxhighlight|source)\b[^>/]*>.*?</\1\s*>",
    re.DOTALL | re.IGNORECASE,
)


@dataclass
class SectionDiff:
    """Changes to one section between two revisions."""

    section: str
    status: str  # "added", "removed" or "changed"
    added_lines: int
    removed_lines: int
    diff: str


def split_sections(wikitext: str) -> dict[str, str]:
    """Split wikitext into ``{heading path: own text}``, in page order.

    Paths look like ``"Play > Clientbound > Spawn Entity"``.  A section's text
    excludes its subsections, so a change is only reported where it happened.
    Repeated paths get a ``" (2)"`` suffix.
    """
    literal_spans = [m.span() for m in _LITERAL_RE.finditer(wikitext)]
    headings = [
        m
        for m in _HEADING_RE.finditer(wikitext)
        if not any(start <= m.start() < end for start, end in literal_spans)
    ]

    sections = {LEAD: wikitext[: headings[0].start()] if headings else wikitext}
    seen: Counter[str] = Counter()
    stack: list[tuple[int, str]] = []
    for i, heading in enumerate(headings):
        level = len(heading.group(1))
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, heading.group(2)))
        path = _SEPARATOR.join(title for _, title in stack)
        seen[path] += 1
        if seen[path] > 1:
            path = f"{path} ({seen[path]})"
        end = headings[i + 1].start() if i + 1 < len(headings) else len(wikitext)
        sections[path] = wikitext[heading.end() : end]
    return sections


def diff_sections(old: str, new: str) -> list[SectionDiff]:
    """Return the sections that differ, in page order (removed ones last)."""
    old_sections = split_sections(old)
    new_sections = split_sections(new)

    result = []
    for path in [*new_sections, *(p for p in old_sections if p not in new_sections)]:
        old_lines = _lines(old_sections.get(path, ""))
        new_lines = _lines(new_sections.get(path, ""))
        if path not in old_sections:
            status = "added"
        elif path not in new_sections:
            status = "removed"
        elif old_lines != new_lines:
            status = "changed"
        else:
            continue
        # [2:] drops the "---"/"+++" file header; the section name replaces it.
        lines = list(unified_diff(old_lines, new_lines, lineterm=""))[2:]
        result.append(
            SectionDiff(
                section=path,
                status=status,
                added_lines=sum(line.startswith("+") for line in lines),
                removed_lines=sum(line.startswith("-") for line in lines),
                diff="\n".join(lines),
            )
        )
    return result


def matches_section(path: str, wanted: str) -> bool:
    """Whether ``wanted`` names this section or one of its parents.

    ``wanted`` may be a full path or any trailing part of one, so both
    ``"Spawn Entity"`` and ``"Play > Clientbound"`` work.
    """
    parts = [p.strip() for p in path.casefold().split(_SEPARATOR)]
    want = [p.strip() for p in wanted.casefold().split(_SEPARATOR.strip())]
    return any(
        parts[i : i + len(want)] == want for i in range(len(parts) - len(want) + 1)
    )


def _lines(text: str) -> list[str]:
    return [line.rstrip() for line in text.strip().splitlines()]
