#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""List unchanged copies of a changed C hunk's pre-image elsewhere in the same head file.

A hunk's window is its removed lines plus CONTEXT non-blank lines on each side, compared with
whitespace collapsed. A copy of the window left in the head file outside the changed site may
need the same change (review class sibling-site-miss).
"""

from __future__ import annotations

import bisect
import json
import re
import sys
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.variant_sweep import (  # noqa: E402
    MAX_REPORT_BYTES,
    REPORT_TABLES,
    check_deadline,
    check_limit,
    git,
    read_sources,
)

TABLE = REPORT_TABLES["sibling-site"]
CONTEXT = 2
MIN_WINDOW_CHARS = 40
MAX_HUNKS = 4096
MAX_SHOWN = 80
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class Hunk(NamedTuple):
    """Hold one zero-context hunk; a zero count starts after its line, as Git prints it."""

    path: str
    old_start: int
    old_count: int
    new_start: int
    new_count: int


class Window(NamedTuple):
    """Hold normalized window lines and the index of the first changed line within them."""

    lines: list[str]
    anchor: int


def diff_path(name: str) -> str | None:
    """Return a diff header path without its a/ or b/ prefix, or None for /dev/null."""
    name = json.loads(name) if name.startswith('"') else name
    return None if name == "/dev/null" else name[2:]


def hunks(diff: str) -> list[Hunk]:
    """Read the hunks of files present on both sides of a zero-context, rename-free diff."""
    found: list[Hunk] = []
    old = new = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            old = diff_path(line[4:])
        elif line.startswith("+++ "):
            new = diff_path(line[4:])
        elif line.startswith("@@ ") and old is not None and new == old:
            match = HUNK.match(line)
            if match:
                counts = (int(match[2] or "1"), int(match[4] or "1"))
                found.append(Hunk(old, int(match[1]), counts[0], int(match[3]), counts[1]))
                check_limit("hunk count", len(found), MAX_HUNKS)
    return found


def normalized(source: str) -> list[tuple[int, str]]:
    """Return (line number, text with whitespace collapsed) for every non-blank line."""
    lines = []
    for number, text in enumerate(source.splitlines(), start=1):
        collapsed = " ".join(text.split())
        if collapsed:
            lines.append((number, collapsed))
    return lines


def window(base: list[tuple[int, str]], hunk: Hunk) -> Window:
    """Return the removed lines of a hunk with CONTEXT non-blank base lines on each side."""
    numbers = [number for number, _ in base]
    first = hunk.old_start + (hunk.old_count == 0)
    low = bisect.bisect_left(numbers, first)
    high = bisect.bisect_left(numbers, first + hunk.old_count)
    start = max(0, low - CONTEXT)
    return Window([text for _, text in base[start : high + CONTEXT]], low - start)


def starts(head: list[tuple[int, str]]) -> dict[str, list[int]]:
    """Index every normalized head line by its text."""
    index: dict[str, list[int]] = {}
    for position, (_, text) in enumerate(head):
        index.setdefault(text, []).append(position)
    return index


def sibling_rows(
    hunk: Hunk, base: str, head: str, index: dict[str, list[int]] | None = None
) -> list[tuple[int, str]]:
    """Return (aligned head line, shown text) for window copies outside the hunk's own site."""
    wanted = window(normalized(base), hunk)
    lines = wanted.lines
    if len(lines) <= CONTEXT or len(" ".join(lines)) < MIN_WINDOW_CHARS:
        return []
    after = normalized(head)
    index = starts(after) if index is None else index
    anchor = wanted.anchor
    shown = lines[anchor][:MAX_SHOWN].replace("|", "&#124;")
    site = (hunk.new_start - 1, hunk.new_start + hunk.new_count)
    rows = []
    for start in index.get(lines[0], []):
        if [text for _, text in after[start : start + len(lines)]] != lines:
            continue
        first, last = after[start][0], after[start + len(lines) - 1][0]
        if last < site[0] or first > site[1]:
            rows.append((after[start + anchor][0], shown))
    return rows


def render(head: str, rows: list[str]) -> str:
    """Render the sibling-site section with TODO dispositions or the no-hits marker."""
    separator = "| " + " | ".join(["---"] * (TABLE.count("|") - 1)) + " |"
    lines = ["class: sibling-site", f"head: {head}", "", TABLE, separator]
    lines.extend(rows or ["no hits"])
    report = "\n".join(lines) + "\n"
    check_limit("report size", len(report.encode("utf-8")), MAX_REPORT_BYTES)
    return report


def sweep(directory: str, base: str, head: str, deadline: float) -> str:
    """List sibling sites of every changed C or header hunk between two commits."""
    diff = git(
        directory,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--no-renames",
        "-U0",
        base,
        head,
        "--",
        "*.c",
        "*.h",
        deadline=deadline,
    )
    found = hunks(diff)
    paths = {hunk.path for hunk in found}
    before: dict[str, str] = {}
    after: dict[str, str] = {}
    read_sources(directory, base, paths, before, deadline)
    read_sources(directory, head, paths, after, deadline)
    indexes = {path: starts(normalized(after[path])) for path in sorted(paths)}
    rows: dict[tuple[str, int], str] = {}
    for hunk in found:
        check_deadline(deadline)
        site = f"{hunk.path}:{hunk.new_start}"
        for line, shown in sibling_rows(
            hunk, before[hunk.path], after[hunk.path], indexes[hunk.path]
        ):
            rows.setdefault((hunk.path, line), f"| {hunk.path}:{line} | {site} | {shown} | TODO |")
    return render(head, [rows[key] for key in sorted(rows)])
