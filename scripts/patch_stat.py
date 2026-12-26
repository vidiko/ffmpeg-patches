# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Compare the file summary of a patch with the changes in its hunks.

``git format-patch`` writes the summary (diffstat) between ``---`` and the
first ``diff --git`` line. A hand-edited patch keeps the old one, and the
deterministic export in CI then differs. This check needs no FFmpeg tree.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# format-patch wraps at 72 columns (MAIL_DEFAULT_WRAP in Git's builtin/log.c).
WIDTH = 72
HUNK_RE = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
DIFF_RE = re.compile(r"^diff --git a/(.+) b/\1$")
MODE_RE = re.compile(r"^(new|deleted) file mode (\d+)$")
MODE_CHANGE_RE = re.compile(r"^(old|new) mode (\d+)$")
PLAIN_RE = re.compile(
    r"^(?:index [0-9a-f]+\.\.|--- (?:a/|/dev/null)|\+\+\+ (?:b/|/dev/null)|\\ |$)"
)
SUMMARY_RE = re.compile(r"\n---\n(.*?)\n\ndiff --git ", re.DOTALL)


@dataclass
class FileChange:
    """One file of a patch: added and deleted lines, and a mode line if any."""

    name: str
    added: int = 0
    deleted: int = 0
    mode: str = ""


def hunk_size(match: re.Match[str]) -> tuple[int, int]:
    """Return the old and new line counts of a hunk header; an absent count is 1."""
    return int(match.group(1) or 1), int(match.group(2) or 1)


def read_header(line: str, changes: list[FileChange]) -> None:
    """Take the file name and mode line; refuse a line of any other form.

    That covers renames, binary files and quoted names; no patch here has one. A file that
    becomes a link has two sections, a deletion and a creation, but one summary.
    """
    if match := DIFF_RE.match(line):
        if not changes or changes[-1].name != match.group(1):
            changes.append(FileChange(match.group(1)))
    elif changes and (match := MODE_RE.match(line)):
        if changes[-1].mode:
            before = changes[-1].mode.split()[2]
            changes[-1].mode = f" mode change {before} => {match.group(2)} {changes[-1].name}"
        else:
            word = "create" if match.group(1) == "new" else "delete"
            changes[-1].mode = f" {word} mode {match.group(2)} {changes[-1].name}"
    elif changes and (match := MODE_CHANGE_RE.match(line)):
        if match.group(1) == "old":
            changes[-1].mode = f" mode change {match.group(2)} =>"
        else:
            changes[-1].mode += f" {match.group(2)} {changes[-1].name}"
    elif line.startswith("diff --git ") or (changes and not PLAIN_RE.match(line)):
        raise ValueError(f"no summary check for this form: {line}")


def count_line(line: str, change: FileChange) -> tuple[int, int]:
    """Count one hunk line; return how many old and new lines it stands for."""
    mark = line[:1]
    if mark not in ("+", "-", " ", "\\", ""):
        raise ValueError(f"line without a hunk mark: {line}")
    change.added += mark == "+"
    change.deleted += mark == "-"
    return mark not in ("+", "\\"), mark not in ("-", "\\")


def read_changes(text: str) -> list[FileChange]:
    """Count the changed lines per file; refuse lines that the hunk headers do not cover."""
    changes: list[FileChange] = []
    old = new = 0
    in_hunks = False
    for line in text.split("\n"):
        if old > 0 or new > 0:
            old_lines, new_lines = count_line(line, changes[-1])
            old -= old_lines
            new -= new_lines
            if old < 0 or new < 0:
                raise ValueError(f"line above the counts of its hunk header: {line}")
        elif changes and (match := HUNK_RE.match(line)):
            old, new = hunk_size(match)
            in_hunks = True
        elif in_hunks and line and not line.startswith(("\\", "diff --git ")):
            raise ValueError(f"line after the counted end of a hunk: {line}")
        else:
            in_hunks = in_hunks and not line.startswith("diff --git ")
            read_header(line, changes)
    if old > 0 or new > 0:
        raise ValueError("the patch ends inside a hunk")
    return changes


def column_widths(changes: list[FileChange]) -> tuple[int, int, int]:
    """Return the name, number and graph widths as Git's show_stats() picks them."""
    most = max(change.added + change.deleted for change in changes)
    number = len(str(most))
    name = max(len(change.name) for change in changes)
    graph = most
    if name + number + 6 + graph > WIDTH:
        graph = min(graph, max(WIDTH * 3 // 8 - number - 6, 6))
        if name > WIDTH - number - 6 - graph:
            name = WIDTH - number - 6 - graph
        else:
            graph = WIDTH - number - 6 - name
    return name, number, graph


def scaled(count: int, graph: int, most: int) -> int:
    """Scale a line count to the graph width; a change never scales to zero."""
    return 1 + count * (graph - 1) // most if count else 0


def graph_text(change: FileChange, graph: int, most: int) -> str:
    """Draw the plus and minus signs of one file."""
    added, deleted = change.added, change.deleted
    if graph <= most:
        total = scaled(added + deleted, graph, most)
        if total < 2 and added and deleted:
            total = 2
        if added < deleted:
            added = scaled(added, graph, most)
            deleted = total - added
        else:
            deleted = scaled(deleted, graph, most)
            added = total - deleted
    return "+" * added + "-" * deleted


def short_name(name: str, width: int) -> str:
    """Shorten a long path from the left, at a slash when one is left."""
    if len(name) <= width:
        return name
    tail = name[len(name) - (width - 3) :]
    slash = tail.find("/")
    return "..." + (tail[slash:] if slash >= 0 else tail)


def total_line(changes: list[FileChange]) -> str:
    """Return the last line of the summary."""
    added = sum(change.added for change in changes)
    deleted = sum(change.deleted for change in changes)
    text = f" {len(changes)} file{'s' * (len(changes) != 1)} changed"
    if added or not deleted:
        text += f", {added} insertion{'s' * (added != 1)}(+)"
    if deleted or not added:
        text += f", {deleted} deletion{'s' * (deleted != 1)}(-)"
    return text


def expected_summary(changes: list[FileChange]) -> list[str]:
    """Return the summary lines ``git format-patch`` writes for these changes."""
    name, number, graph = column_widths(changes)
    most = max(change.added + change.deleted for change in changes)
    lines = [
        f" {short_name(change.name, name):<{name}} | "
        f"{change.added + change.deleted:>{number}} {graph_text(change, graph, most)}".rstrip()
        for change in changes
    ]
    return [*lines, total_line(changes), *(change.mode for change in changes if change.mode)]


def summary_error(text: str) -> str | None:
    """Return what is wrong with the summary of one patch, or None."""
    try:
        changes = read_changes(text)
    except ValueError as error:
        return str(error)
    found = SUMMARY_RE.search(text)
    if not changes or found is None:
        return "no file summary between '---' and the first 'diff --git' line"
    lines = found.group(1).split("\n")
    expected = expected_summary(changes)
    for have, want in zip(lines, expected, strict=False):
        if have != want:
            return f"file summary says {have.strip()!r}, the hunks give {want.strip()!r}"
    if len(lines) != len(expected):
        return f"file summary has {len(lines)} lines, the hunks give {len(expected)}"
    return None
