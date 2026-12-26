# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Compare the file summary of a patch with the changes in its hunks.

``git format-patch`` writes the summary (diffstat) between ``---`` and the
first ``diff --git`` line. A hand-edited patch keeps the old one, and the
deterministic export in CI then differs. This check needs no FFmpeg tree:
``git apply`` reads the hunks without applying them.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404 - fixed git argv, no shell, explicit timeout.
import tempfile
from dataclasses import dataclass

# format-patch wraps at 72 columns (MAIL_DEFAULT_WRAP in Git's builtin/log.c).
WIDTH = 72
GIT_TIMEOUT = 60
COUNT_RE = re.compile(r"^(\d+)\t(\d+)\t([^\"].*)$")
MODE_RE = re.compile(r"^ (?:create mode \d+|delete mode \d+|mode change \d+ => \d+) [^\"]")
TYPE_CHANGE_RE = re.compile(r"^ delete mode (\d+) (.+)\n create mode (\d+) \2$", re.MULTILINE)
SUMMARY_RE = re.compile(r"\n---\n(.*?)\n\ndiff --git ", re.DOTALL)


@dataclass
class FileChange:
    """The added and deleted lines of one file."""

    name: str
    added: int = 0
    deleted: int = 0


def git_listing(text: str) -> str:
    """Return the line counts and mode lines Git reads from a patch; refuse a corrupt one."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C"}
    listing = ""
    # Below a repository Git would skip the files outside the current directory.
    with tempfile.TemporaryDirectory() as empty:
        env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(os.path.realpath(empty))
        # Only --check finds sections without a change. Its status is 1 for the missing files.
        for options, passing in ((["--check"], (0, 1)), (["--numstat", "--summary"], (0,))):
            result = subprocess.run(  # nosec B603 B607 - fixed git argv; the patch goes to stdin.
                ["git", "apply", *options, "--whitespace=nowarn", "-"],
                cwd=os.path.realpath(empty),
                env=env,
                input=text.encode("utf-8", "replace"),
                capture_output=True,
                check=False,
                timeout=GIT_TIMEOUT,
            )
            if result.returncode not in passing:
                reason = result.stderr.decode("utf-8", "replace").strip()
                raise ValueError(f"git apply cannot read the patch: {reason}")
            listing = result.stdout.decode("utf-8", "replace").removesuffix("\n")
    return listing


def require_all_counted(text: str, sections: list[FileChange]) -> None:
    """Refuse section headers and changed lines that Git skips without an error."""
    lines = text[text.index("\ndiff --git ") :].split("\n")
    # Git 2.47 skips a header that another header follows; Git 2.98 refuses it.
    starts = sum(line.startswith("diff --git ") for line in lines)
    if starts != len(sections):
        raise ValueError(f"{starts} 'diff --git' lines, but Git reads {len(sections)} sections")
    # A section with a hunk also has one '---' and one '+++' line.
    headers = sum(1 for change in sections if change.added or change.deleted)
    for mark, counted in (
        ("+", sum(change.added for change in sections)),
        ("-", sum(change.deleted for change in sections)),
    ):
        found = sum(line.startswith(mark) for line in lines) - headers
        if found != counted:
            raise ValueError(f"{found} '{mark}' lines, but the hunk headers cover {counted}")


def read_changes(text: str) -> tuple[list[FileChange], list[str]]:
    """Return the changes per file and the mode lines of a patch.

    Refuses renames, binary files and names Git puts in quotes: their summary
    has another form, and no patch here has one. When a file becomes a link and
    its old text has the link target as a line, Git counts that line in neither
    column; the counts here then differ and the patch is refused as well.
    """
    listing = git_listing(text)
    sections: list[FileChange] = []
    modes: list[str] = []
    # A file that becomes a link has two sections, but one line in the summary.
    for line in TYPE_CHANGE_RE.sub(r" mode change \1 => \3 \2", listing).split("\n"):
        if match := COUNT_RE.match(line):
            sections.append(FileChange(match.group(3), int(match.group(1)), int(match.group(2))))
        elif MODE_RE.match(line):
            modes.append(line)
        else:
            raise ValueError(f"no summary check for this form: {line.strip()}")
    require_all_counted(text, sections)
    changes: dict[str, FileChange] = {}
    for section in sections:
        change = changes.setdefault(section.name, FileChange(section.name))
        change.added += section.added
        change.deleted += section.deleted
    return list(changes.values()), modes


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


def expected_summary(changes: list[FileChange], modes: list[str]) -> list[str]:
    """Return the summary lines ``git format-patch`` writes for these changes."""
    name, number, graph = column_widths(changes)
    most = max(change.added + change.deleted for change in changes)
    lines = [
        f" {short_name(change.name, name):<{name}} | "
        f"{change.added + change.deleted:>{number}} {graph_text(change, graph, most)}".rstrip()
        for change in changes
    ]
    return [*lines, total_line(changes), *modes]


def summary_error(text: str) -> str | None:
    """Return what is wrong with the summary of one patch, or None."""
    found = SUMMARY_RE.search(text)
    if found is None:
        return "no file summary between '---' and the first 'diff --git' line"
    try:
        expected = expected_summary(*read_changes(text))
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return str(error)
    lines = found.group(1).split("\n")
    for have, want in zip(lines, expected, strict=False):
        if have != want:
            return f"file summary says {have.strip()!r}, the hunks give {want.strip()!r}"
    if len(lines) != len(expected):
        return f"file summary has {len(lines)} lines, the hunks give {len(expected)}"
    return None
