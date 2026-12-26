# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""MkDocs hook: fill documentation pages from the series' own records.

A page holds a marker such as `<!-- series:patches -->` on its own line. The
build replaces it with text made from base.env, series.txt, the metadata files
and upstream-contributions.json, so the site never repeats them by hand. An
unknown marker or an unreadable record stops the build.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import series  # noqa: E402

REPOSITORY = "https://github.com/vidiko/ffmpeg-patches"
# Any one-line comment of the shape word:word, so a misspelt marker is refused.
MARKER = re.compile(r"^[ \t]*<!--[ \t]*([A-Za-z]+:[^\s>]+?)[ \t]*-->[ \t]*$", re.MULTILINE)
STATUS_TEXT = {
    "unsubmitted": "not sent to FFmpeg yet",
    "submitted": "open as an FFmpeg pull request",
    "merged": "merged into FFmpeg, not yet in the pinned release",
    "rejected": "declined, withdrawn or replaced; kept while the pinned release needs it",
}


def cell(text: str) -> str:
    """TEXT with the characters escaped that Markdown would read in a table cell."""
    return re.sub(r"([\\|*_<>\[\]`])", r"\\\1", text)


def read_names(root: Path) -> list[str]:
    """The listed patch names in series order."""
    findings = series.Findings()
    names = series.read_series(root, findings)
    if findings.errors:
        raise series.SeriesError("\n".join(findings.errors))
    return names


def base_text(root: Path) -> str:
    """One sentence that names the pinned FFmpeg release and its commit."""
    findings = series.Findings()
    base = series.read_base(root, findings)
    if findings.errors:
        raise series.SeriesError("\n".join(findings.errors))
    return (
        f"The series is pinned to FFmpeg `{base['FFMPEG_TAG']}`, commit `{base['FFMPEG_COMMIT']}`."
    )


def counts_text(root: Path) -> str:
    """A table with the number of patches per status."""
    names = read_names(root)
    counts = Counter(series.note_metadata(root / "patches" / name)["status"] for name in names)
    unknown = sorted(set(counts) - set(STATUS_TEXT))
    if unknown:
        raise series.SeriesError(f"no site text for patch status {', '.join(unknown)}")
    rows = [f"| `{key}` | {counts[key]} | {text} |" for key, text in STATUS_TEXT.items()]
    return "\n".join(
        [
            "| Status | Patches | Meaning |",
            "| :--- | ---: | :--- |",
            *rows,
            f"| **Total** | **{len(names)}** | |",
        ]
    )


def patch_row(root: Path, number: int, name: str) -> str:
    """The table row of the patch NAME at position NUMBER."""
    path = root / "patches" / name
    meta = series.note_metadata(path)
    upstream = meta.get("upstream", "")
    state = f"[{meta['status']}]({upstream})" if upstream else meta["status"]
    consumers = ", ".join(meta.get("consumers", []))
    link = f"[{number:04d}]({REPOSITORY}/blob/main/patches/{name})"
    return f"| {link} | {cell(series.patch_subject(path))} | {state} | {consumers} |"


def patches_text(root: Path) -> str:
    """The table of every patch in series order."""
    rows = [patch_row(root, number, name) for number, name in enumerate(read_names(root), 1)]
    return "\n".join(
        ["| # | Change | Status | Needed by |", "| :--- | :--- | :--- | :--- |", *rows]
    )


def contributions_text(root: Path) -> str:
    """The contribution table that README.md also carries."""
    findings = series.Findings()
    data = series.read_contributions(root, findings)
    if findings.errors or data is None:
        raise series.SeriesError("\n".join(findings.errors))
    return series.contributions_table(data)


TEXTS: dict[str, Callable[[Path], str]] = {
    "series:base": base_text,
    "series:counts": counts_text,
    "series:patches": patches_text,
    "series:contributions": contributions_text,
}


def fill(markdown: str, root: Path) -> str:
    """MARKDOWN with every marker replaced by its text from the records under ROOT."""

    def text(match: re.Match[str]) -> str:
        """The text of one marker."""
        name = match.group(1)
        if name not in TEXTS:
            raise series.SeriesError(f"unknown marker {name}")
        return TEXTS[name](root)

    return MARKER.sub(text, markdown)


def on_page_markdown(markdown: str, **_: Any) -> str:
    """MkDocs event: fill the markers of one page before it is rendered."""
    return fill(markdown, ROOT)
