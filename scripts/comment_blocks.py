#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Reject overlong added comment blocks in upstream-bound FFmpeg patches.

    comment_blocks.py patches --base REF
        Compare merge-base(REF, HEAD) with the working tree on patches/*.patch.
    comment_blocks.py range --tree DIR --base REV [--head REV]
        Scan git diff REV..HEAD (or --head) inside DIR without grandfathering.

A block is a maximal run of consecutive added comment-only lines starting with
`//` or `/*`, or continuing while a `/*` opened earlier in the same run remains
open until `*/`; a line counts only when it holds nothing but comments and
whitespace. Plain blocks fail above 3 lines and doxygen blocks (`/**`) fail
above 6 lines; licence headers are exempt. Exit status: 0 when clean, 1 for
findings, 2 for usage, Git, or file errors.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tomllib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

# Ensure repository root is on sys.path for test/tool imports
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.docstring_diff import git  # noqa: E402

PLAIN_CAP = 3
DOXYGEN_CAP = 6
COMMENT_SUFFIXES = (".c", ".h", ".comp", ".glsl", ".cl", ".cpp", ".m", ".cu")
UPSTREAM_BOUND_STATUSES = ("unsubmitted", "submitted")
SKIPPED_STATUSES = ("merged", "rejected")
EXEMPT_MARKERS = ("This file is part of FFmpeg", "SPDX-License-Identifier")
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_OCTAL_DIGITS = "01234567"
_C_ESCAPES: dict[str, int] = {
    "a": 0x07,
    "b": 0x08,
    "f": 0x0C,
    "n": 0x0A,
    "r": 0x0D,
    "t": 0x09,
    "v": 0x0B,
    "\\": 0x5C,
    '"': 0x22,
}


@dataclass(frozen=True)
class CommentBlock:
    """Record one maximal added comment-only block in a diff hunk."""

    path: str
    line: int
    count: int
    doxygen: bool
    text: str


@dataclass
class _RunState:
    """Track an in-progress run of consecutive added comment-only lines."""

    start_line: int = 0
    doxygen: bool = False
    open_block: bool = False
    lines: list[str] | None = None

    def append(self, line_no: int, stripped: str, is_doxygen: bool, opens: bool) -> None:
        """Append one comment-only line to the active run."""
        if self.lines is None:
            self.lines = []
            self.start_line = line_no
        self.lines.append(stripped)
        self.doxygen = self.doxygen or is_doxygen
        self.open_block = opens

    def flush(self, path: str | None, out: list[CommentBlock]) -> None:
        """Emit the completed block when a run is active and reset state."""
        if self.lines and path is not None:
            out.append(
                CommentBlock(
                    path=path,
                    line=self.start_line,
                    count=len(self.lines),
                    doxygen=self.doxygen,
                    text="\n".join(self.lines),
                )
            )
        self.start_line = 0
        self.doxygen = False
        self.open_block = False
        self.lines = None


@dataclass
class _DiffState:
    """Track the current file and hunk line counters across a unified diff."""

    in_diff: bool = False
    path: str | None = None
    old_rem: int = 0
    new_rem: int = 0
    new_line: int = 0

    def in_hunk(self) -> bool:
        """Report whether hunk body lines remain to be consumed."""
        return self.old_rem > 0 or self.new_rem > 0


def _validate_rev(rev: str, flag: str) -> None:
    """Reject empty or option-like revision names before calling Git."""
    if not rev or rev.startswith("-"):
        raise ValueError(f"{flag} requires a revision name, got {rev!r}")


def _comment_tail(text: str, open_at_start: bool) -> tuple[bool, bool]:
    """Scan stripped line text and return (comment_only, open_at_end)."""
    in_block = open_at_start
    index = 0
    while index < len(text):
        if in_block:
            close = text.find("*/", index)
            if close < 0:
                return True, True
            in_block = False
            index = close + 2
        elif text[index].isspace():
            index += 1
        elif text.startswith("//", index):
            return True, False
        elif text.startswith("/*", index):
            in_block = True
            index += 2
        else:
            return False, False
    return True, in_block


def _consume_added_line(
    run: _RunState, path: str | None, line_no: int, content: str, out: list[CommentBlock]
) -> None:
    """Update the active comment run for one added hunk line."""
    if path is None:
        return
    stripped = content.strip()
    if run.open_block:
        comment_only, opens = _comment_tail(stripped, True)
        if comment_only:
            run.append(line_no, stripped, False, opens)
            return
    elif stripped.startswith(("//", "/*")):
        comment_only, opens = _comment_tail(stripped, False)
        if comment_only:
            run.append(line_no, stripped, stripped.startswith("/**"), opens)
            return
    run.flush(path, out)


def _step_hunk(state: _DiffState, run: _RunState, line: str, out: list[CommentBlock]) -> None:
    """Consume one line inside an active unified-diff hunk."""
    if line.startswith("+") and state.new_rem > 0:
        state.new_rem -= 1
        _consume_added_line(run, state.path, state.new_line, line[1:], out)
        state.new_line += 1
    elif line.startswith("-") and state.old_rem > 0:
        state.old_rem -= 1
        run.flush(state.path, out)
    elif (line.startswith(" ") or line == "") and state.old_rem > 0 and state.new_rem > 0:
        state.old_rem -= 1
        state.new_rem -= 1
        state.new_line += 1
        run.flush(state.path, out)
    elif line.startswith("\\"):
        run.flush(state.path, out)
    else:
        raise ValueError(f"malformed diff hunk line: {line!r}")
    if not state.in_hunk():
        run.flush(state.path, out)


def _decode_escape(quoted: str, index: int) -> tuple[int, int]:
    """Decode one backslash escape at index in quoted; return (byte, width)."""
    if index + 1 >= len(quoted):
        raise ValueError(f"unterminated escape in diff path: {quoted!r}")
    esc = quoted[index + 1]
    if esc in _C_ESCAPES:
        return _C_ESCAPES[esc], 2
    octal = quoted[index + 1 : index + 4]
    if esc in "0123" and len(octal) == 3 and all(ch in _OCTAL_DIGITS for ch in octal):
        return int(octal, 8), 4
    raise ValueError(f"invalid escape in diff path: {quoted!r}")


def _unquote_c_path(quoted: str) -> str:
    """Decode a C-quoted Git header token into a filesystem path string."""
    out = bytearray()
    index = 1
    while index < len(quoted):
        ch = quoted[index]
        if ch == '"':
            if index != len(quoted) - 1:
                raise ValueError(f"trailing characters after quoted diff path: {quoted!r}")
            return os.fsdecode(bytes(out))
        if ch == "\\":
            byte, width = _decode_escape(quoted, index)
            out.append(byte)
            index += width
        else:
            out.extend(ch.encode("utf-8"))
            index += 1
    raise ValueError(f"unterminated quoted diff path: {quoted!r}")


def _destination_path(line: str) -> str | None:
    """Extract and filter the destination path from a +++ diff header line."""
    raw = line[4:]
    if raw == "/dev/null":
        return None
    if raw.endswith("\t"):
        raw = raw[:-1]
    decoded = _unquote_c_path(raw) if raw.startswith('"') else raw
    if not decoded.startswith("b/"):
        return None
    candidate = decoded[2:]
    return candidate if candidate.endswith(COMMENT_SUFFIXES) else None


def _step_header(state: _DiffState, run: _RunState, line: str, out: list[CommentBlock]) -> None:
    """Update file or hunk state for one line outside a hunk body."""
    if line.startswith("diff --git "):
        run.flush(state.path, out)
        state.in_diff = True
        state.path = None
        return
    if not state.in_diff:
        return
    if line.startswith("+++ "):
        state.path = _destination_path(line)
        return
    match = HUNK_RE.match(line)
    if match:
        run.flush(state.path, out)
        state.old_rem = int(match.group(2) if match.group(2) is not None else "1")
        state.new_line = int(match.group(3))
        state.new_rem = int(match.group(4) if match.group(4) is not None else "1")


def find_blocks(diff_text: str) -> list[CommentBlock]:
    """Collect maximal added comment-only blocks across unified-diff text."""
    state = _DiffState()
    run = _RunState()
    blocks: list[CommentBlock] = []
    for line in diff_text.splitlines():
        if state.in_hunk():
            _step_hunk(state, run, line, blocks)
        else:
            _step_header(state, run, line, blocks)
    run.flush(state.path, blocks)
    return blocks


def is_exempt(block: CommentBlock) -> bool:
    """Return True when a block is an exempt licence header."""
    return block.line == 1 or any(marker in block.text for marker in EXEMPT_MARKERS)


def block_cap(block: CommentBlock) -> int:
    """Return the maximum permitted line count for block."""
    return DOXYGEN_CAP if block.doxygen else PLAIN_CAP


def find_violations(diff_text: str) -> list[CommentBlock]:
    """Return non-exempt comment blocks in diff_text that exceed their cap."""
    return [
        block
        for block in find_blocks(diff_text)
        if not is_exempt(block) and block.count > block_cap(block)
    ]


def format_finding(block: CommentBlock, patch_path: str | None = None) -> str:
    """Format one over-cap block finding with an optional patch prefix."""
    kind = "doxygen" if block.doxygen else "plain"
    cap = block_cap(block)
    detail = f"{block.path}:{block.line}: {kind} comment block of {block.count} lines exceeds {cap}"
    return f"{patch_path}: {detail}" if patch_path is not None else detail


def summary_line(checked: int, skipped: int, findings: int) -> str:
    """Format the summary line shared by patches and range subcommands."""
    return f"checked {checked}, skipped {skipped}, findings {findings}"


def _parse_name_status(raw: bytes) -> list[tuple[str | None, str]]:
    """Parse NUL-delimited git diff --name-status entries into (old, new) pairs."""
    parts = [os.fsdecode(item) for item in raw.split(b"\0") if item]
    entries: list[tuple[str | None, str]] = []
    mode = "status"
    status = ""
    old_path = ""
    for part in parts:
        if mode == "status":
            status = part[0]
            mode = "old" if status == "R" else "single"
        elif mode == "single":
            entries.append((None if status == "A" else part, part))
            mode = "status"
        elif mode == "old":
            old_path = part
            mode = "new"
        else:
            entries.append((old_path, part))
            mode = "status"
    if mode != "status":
        raise RuntimeError("truncated git diff --name-status output")
    return sorted(entries, key=lambda pair: pair[1])


def changed_patches(base_ref: str) -> tuple[str, list[tuple[str | None, str]]]:
    """Resolve merge-base(base_ref, HEAD) and list changed patches/*.patch paths."""
    _validate_rev(base_ref, "--base")
    base = git("merge-base", base_ref, "HEAD").decode("ascii").strip()
    if not base:
        raise RuntimeError(f"git merge-base {base_ref} HEAD returned no revision")
    raw = git(
        "diff",
        "--no-ext-diff",
        "--no-color",
        "--find-renames",
        "--diff-filter=AMR",
        "--name-status",
        "-z",
        base,
        "--",
        ":(glob)patches/*.patch",
    )
    return base, _parse_name_status(raw)


def sidecar_status(patch_path: str) -> str | None:
    """Read the sidecar status for patch_path, or None when unreadable."""
    sidecar = Path(patch_path).with_suffix(".toml")
    try:
        data = tomllib.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    status = data.get("status")
    return status if isinstance(status, str) else None


def _patch_findings(base: str, old_path: str | None, new_path: str) -> list[str]:
    """Return findings in new_path; one old block exempts one identical new block."""
    new_text = Path(new_path).read_text(encoding="utf-8")
    old_text = (
        ""
        if old_path is None
        else git("show", f"{base}:{old_path}").decode("utf-8", errors="replace")
    )
    remaining = Counter((block.path, block.text) for block in find_violations(old_text))
    findings: list[str] = []
    for block in find_violations(new_text):
        key = (block.path, block.text)
        if remaining[key] > 0:
            remaining[key] -= 1
        else:
            findings.append(format_finding(block, new_path))
    return findings


def run_patches(base_ref: str) -> int:
    """Check changed upstream-bound patches between merge-base and worktree."""
    base, entries = changed_patches(base_ref)
    checked = 0
    skipped = 0
    reports: list[str] = []
    for old_path, new_path in entries:
        status = sidecar_status(new_path)
        if (
            status is not None
            and status not in UPSTREAM_BOUND_STATUSES
            and status in SKIPPED_STATUSES
        ):
            print(f"skip {new_path}: status {status}")
            skipped += 1
            continue
        checked += 1
        reports.extend(_patch_findings(base, old_path, new_path))
    for report in reports:
        print(report)
    print(summary_line(checked, skipped, len(reports)))
    return 1 if reports else 0


def run_range(tree: str, base_rev: str, head_rev: str) -> int:
    """Check git diff base_rev..head_rev inside tree with no grandfathering."""
    _validate_rev(base_rev, "--base")
    _validate_rev(head_rev, "--head")
    diff_text = git(
        "-C",
        tree,
        "diff",
        "--no-ext-diff",
        "--no-color",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        base_rev,
        head_rev,
        "--",
    ).decode("utf-8", errors="replace")
    reports = [format_finding(block) for block in find_violations(diff_text)]
    for report in reports:
        print(report)
    print(summary_line(1, 0, len(reports)))
    return 1 if reports else 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser for patches and range subcommands."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    subparsers = parser.add_subparsers(dest="command", required=True)
    patches_parser = subparsers.add_parser("patches", help="check changed upstream-bound patches")
    patches_parser.add_argument(
        "--base", required=True, metavar="REF", help="compare merge-base(REF, HEAD) with worktree"
    )
    range_parser = subparsers.add_parser("range", help="check a revision range in an FFmpeg tree")
    range_parser.add_argument("--tree", required=True, metavar="DIR", help="repository directory")
    range_parser.add_argument("--base", required=True, metavar="REV", help="base revision")
    range_parser.add_argument(
        "--head", default="HEAD", metavar="REV", help="head revision (default: HEAD)"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Dispatch the selected subcommand and translate operational errors to exit 2."""
    args = build_parser().parse_args(argv)
    try:
        if args.command == "patches":
            return run_patches(args.base)
        return run_range(args.tree, args.base, args.head)
    except (RuntimeError, OSError, UnicodeError, ValueError) as error:
        print(f"comment_blocks: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
