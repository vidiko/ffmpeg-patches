# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Unit tests for base-commit claim parsing and live merge-base checks."""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from scripts import base_claims

MERGE_BASE = "c" * 40

DEPENDENCY_ALLOWLIST_CASES: tuple[tuple[str, list[tuple[int, str]] | None, str], ...] = (
    ("r1-or", None, "Depends on #12 ~ head aaaaaaa or #13 (head bbbbbbb)."),
    ("r1-comma-or", None, "Depends on #12 ~ head aaaaaaa, or #13 (head bbbbbbb)."),
    ("r1-plus", None, "Depends on #12 ~ head aaaaaaa plus #13 (head bbbbbbb)."),
    ("r1-as-well-as", None, "Depends on #12 ~ head aaaaaaa as well as #13 (head bbbbbbb)."),
    ("r1-along-with", None, "Depends on #12 ~ head aaaaaaa along with #13 (head bbbbbbb)."),
    ("r1-slash", None, "Depends on #12 ~ head aaaaaaa / #13 (head bbbbbbb)."),
    ("r1-and-or", None, "Depends on #12 ~ head aaaaaaa and/or #13 (head bbbbbbb)."),
    ("r1-plus-sign", None, "Depends on #12 ~ head aaaaaaa + #13 (head bbbbbbb)."),
    ("r1-then", None, "Depends on #12 ~ head aaaaaaa then #13 (head bbbbbbb)."),
    ("r1-full-or", None, "Depends on #12 (head aaaaaaa) or #13 (head bbbbbbb)."),
    ("r1-prose-or", None, "Depends on #12 (head aaaaaaa), or #13 (head bbbbbbb)."),
    ("r1-prose-plus", None, "Depends on #12 (head aaaaaaa), plus #13 (head bbbbbbb)."),
    ("r1-prose-bracket", None, "Depends on #12 (head aaaaaaa), (and #13, head bbbbbbb)."),
    ("r1-prose-words", None, "Depends on #12 (head aaaaaaa), for details see #14."),
    ("r1-keep-see", [(12, "aaaaaaa")], "Depends on #12 (head aaaaaaa), see #14 for benchmarks."),
    (
        "r1-keep-and-see",
        [(12, "aaaaaaa")],
        "Depends on #12 (head aaaaaaa) and see #14 for benchmarks.",
    ),
    (
        "r1-keep-see-chain",
        [(12, "aaaaaaa")],
        "Depends on #12 (head aaaaaaa), see #14 and #15 for benchmarks.",
    ),
    (
        "r1-keep-unrelated",
        [(12, "aaaaaaa"), (13, "bbbbbbb")],
        "Depends on #12 (head aaaaaaa), #13 (head bbbbbbb), unrelated #14 head ccccccc.",
    ),
    ("r1-keep-historical", [], "Previously stacked on #12 ~ head aaaaaaa, #13 (head bbbbbbb)."),
    (
        "r2-and-previously",
        None,
        "Depends on #12 (head aaaaaaa) and previously stacked on #13 (head bbbbbbb).",
    ),
    (
        "r2-previously-comma",
        None,
        "Depends on #12 (head aaaaaaa), previously, stacked on #13 (head bbbbbbb).",
    ),
    ("r2-formerly", None, "Depends on #12 (head aaaaaaa), formerly stacked on #13 (head bbbbbbb)."),
    (
        "r2-originally",
        None,
        "Depends on #12 (head aaaaaaa), originally stacked on #13 (head bbbbbbb).",
    ),
    (
        "r2-no-longer",
        None,
        "Depends on #12 (head aaaaaaa) and no longer depends on #13 (head bbbbbbb).",
    ),
    ("r2-dash", None, "Depends on #12 (head aaaaaaa) - previously stacked on #13 (head bbbbbbb)."),
    ("r2-which", None, "Depends on #12 (head aaaaaaa) which builds on #13 (head bbbbbbb)."),
    ("r2-empty-gap", None, "Depends on #12 (head aaaaaaa), based on #13 (head bbbbbbb)."),
    ("r2-truncated", None, "Depends on #12 ~ head aaaaaaa then depends on #13 (head bbbbbbb)."),
    (
        "r2-keep-and-now",
        [(12, "aaaaaaa"), (13, "bbbbbbb")],
        "Depends on #12 (head aaaaaaa), and now depends on #13 (head bbbbbbb).",
    ),
    (
        "r2-keep-previously",
        [(12, "aaaaaaa")],
        "Depends on #12 (head aaaaaaa), previously stacked on #13 (head bbbbbbb).",
    ),
    (
        "r2-keep-historical-first",
        [(13, "bbbbbbb")],
        "Previously stacked on #12 and now depends on #13 (head bbbbbbb).",
    ),
    (
        "r2-keep-used-to",
        [(12, "aaaaaaa")],
        "Depends on #12 (head aaaaaaa); it used to depend on #13 (head bbbbbbb).",
    ),
    (
        "r3-in-brackets",
        None,
        "Depends on #12 (head aaaaaaa; previously stacked on #13, head bbbbbbb).",
    ),
    ("r3-semicolon", None, "Depends on #12 (previous head aaaaaaa; now head bbbbbbb)."),
    ("r3-period", None, "Depends on #12 (old head aaaaaaa. New head bbbbbbb)."),
    ("r3-bang", None, "Depends on #12 (old head aaaaaaa! new head bbbbbbb)."),
    ("r3-question", None, "Depends on #12 (old head aaaaaaa? new head bbbbbbb)."),
    ("r3-see", None, "Depends on #12 (head aaaaaaa; see #13)."),
    ("r3-abbreviation", None, "Depends on #12 (head aaaaaaa, e.g. rebased)."),
    (
        "r3-keep-depth-zero",
        [(13, "bbbbbbb")],
        "Depends on #13 - head bbbbbbb! Then unrelated head ccccccc.",
    ),
    ("control-plain", [(12, "aaaaaaa")], "Depends on #12 (head aaaaaaa)."),
    (
        "control-two",
        [(12, "aaaaaaa"), (13, "bbbbbbb")],
        "Depends on #12 (head aaaaaaa) and #13 (head bbbbbbb).",
    ),
    ("r1-sibling-with", None, "Depends on #12 ~ head aaaaaaa with #13 (head bbbbbbb)."),
    ("r1-sibling-via", None, "Depends on #12 (head aaaaaaa) via #13 (head bbbbbbb)."),
    ("r1-sibling-see-or", None, "Depends on #12 (head aaaaaaa), see #14 or #15 for benchmarks."),
    (
        "r2-sibling-historically",
        None,
        "Depends on #12 (head aaaaaaa), historically stacked on #13 (head bbbbbbb).",
    ),
    (
        "r2-sibling-currently",
        None,
        "Depends on #12 (head aaaaaaa), currently depends on #13 (head bbbbbbb).",
    ),
    ("r2-sibling-nospace-gap", None, "Depends on #12 (head aaaaaaa),based on #13 (head bbbbbbb)."),
    (
        "r3-sibling-square-semicolon",
        None,
        "Depends on #12 [previous head aaaaaaa; now head bbbbbbb].",
    ),
    ("r3-sibling-square-period", None, "Depends on #12 [old head aaaaaaa. New head bbbbbbb]."),
    ("r3-sibling-nested-brackets", None, "Depends on #12 (head aaaaaaa [e.g. rebased])."),
    ("r4-word-ends-in-pr", [(12, "aaaaaaa")], "Depends on #12 (head aaaaaaa, Apr 13 build)."),
    ("r4-word-pr", None, "Depends on #12 (head aaaaaaa, PR 13 build)."),
    ("r4-word-pull-request", None, "Depends on #12 (head aaaaaaa, pull request 13 build)."),
    (
        "r4-see-with-bracketed-break",
        [(12, "aaaaaaa")],
        "Depends on #12 (head aaaaaaa), see #14 (e.g. benchmarks).",
    ),
    (
        "r4-prose-with-bracketed-break",
        [(12, "aaaaaaa")],
        "Depends on #12 (head aaaaaaa), tested on two cards (Arc; Radeon).",
    ),
    (
        "r4-later-bracket-with-head",
        None,
        "Depends on #12, rebased (old head aaaaaaa; now bbbbbbb).",
    ),
    ("r4-break-before-later-head", None, "Depends on #12, rebased (old; new) head bbbbbbb."),
    ("r4-break-before-lead", None, "Rebased (old base; new one) depends on #12 (head aaaaaaa)."),
    ("r4-break-in-second-list", None, "Based on #11, now depends on #12 (head aaaaaaa; rebased)."),
    ("r4-unclosed-annotation", None, "Depends on #12 (head aaaaaaa, e.g. rebased."),
)

DEPENDENCY_ATTRIBUTION_CASES: tuple[tuple[str, list[tuple[int, str]] | None, str], ...] = (
    (
        "s-keep-345",
        [],
        "It builds on #344, so until #344 lands this pull request also shows that commit.",
    ),
    (
        "s-keep-345-line",
        [],
        (
            "Part of #340 (second of two stacked pull requests). It builds on #344, "
            "so until #344 lands this pull request also shows that commit; after #344 "
            "lands, main is merged in and only the commit below remains."
        ),
    ),
    (
        "s-keep-head",
        [(344, "aaaaaaa")],
        "Depends on #344 (head aaaaaaa), so until #344 lands this shows that commit.",
    ),
    (
        "s-keep-second",
        [(12, "aaaaaaa"), (13, "bbbbbbb")],
        "Depends on #12 (head aaaaaaa) and #13 (head bbbbbbb), so once #13 lands this rebases.",
    ),
    (
        "s-keep-first",
        [(12, "aaaaaaa"), (13, "bbbbbbb")],
        "Depends on #12 (head aaaaaaa) and #13 (head bbbbbbb), so until #12 lands this shows both.",
    ),
    (
        "s-keep-which",
        [(12, "aaaaaaa")],
        "Depends on #12 (head aaaaaaa), which means #12 must land first.",
    ),
    (
        "s-keep-bracket-note",
        [(12, "aaaaaaa")],
        "Depends on #12 (head aaaaaaa), so until #12 (the parser change) lands this waits.",
    ),
    (
        "s-keep-historical",
        [],
        "Previously stacked on #12 (head aaaaaaa), so until #12 lands this showed that commit.",
    ),
    (
        "s-control-see-same",
        [(12, "aaaaaaa")],
        "Depends on #12 (head aaaaaaa), see #12 for the plan.",
    ),
    (
        "s-refuse-new-head",
        None,
        "Depends on #12 (head aaaaaaa), so until #12 (head bbbbbbb) lands this waits.",
    ),
    (
        "s-refuse-same-head",
        None,
        "Depends on #12 (head aaaaaaa), so until #12 at head aaaaaaa lands this waits.",
    ),
    (
        "s-refuse-chain-and",
        None,
        "Depends on #12 (head aaaaaaa), so until #12 and #13 land this waits.",
    ),
    (
        "s-refuse-chain-comma",
        None,
        "Depends on #12 (head aaaaaaa), so until #12, #13 land this waits.",
    ),
    (
        "s-refuse-other",
        None,
        "Depends on #12 (head aaaaaaa), so until #13 lands this shows that commit.",
    ),
    ("s-refuse-depth", None, "Depends on #12 (head aaaaaaa), so until it (#12) lands this waits."),
    ("s-refuse-dedupe", None, "Depends on #12 (head aaaaaaa) or #13, see #13."),
    ("c-refuse-semicolon", None, "Depends on #12 {head aaaaaaa; now head bbbbbbb}."),
    ("c-refuse-period", None, "Depends on #12 {old head aaaaaaa. New head bbbbbbb}."),
    ("c-refuse-member", None, "Depends on #12 (head aaaaaaa) {and #13 head bbbbbbb}."),
    ("c-keep-plain", [(12, "aaaaaaa")], "Depends on #12 {head aaaaaaa}."),
    ("c-keep-nested", [(12, "aaaaaaa")], "Depends on #12 (head aaaaaaa {rebased})."),
    (
        "c-keep-next-sentence",
        [(12, "aaaaaaa")],
        "Depends on #12 (head aaaaaaa). {Draft} notes follow.",
    ),
    ("h-refuse-pull", None, "Depends on #12 (head aaaaaaa) and pull 13 (head bbbbbbb)."),
    ("h-refuse-pr-nospace", None, "Depends on #12 (head aaaaaaa) and PR13 (head bbbbbbb)."),
    ("h-refuse-then", None, "Depends on #12 (head aaaaaaa), then head bbbbbbb after the rebase."),
    ("h-refuse-lone-pull", None, "Depends on #12 and pull 13 (head bbbbbbb)."),
    ("h-refuse-gh", None, "Depends on #12 and GH-13 at head bbbbbbb."),
    ("h-refuse-date", None, "Depends on #12, rebased on 2026-11-20, now at head 5d6e7f8."),
    (
        "h-keep-ending",
        [(25664, "c35b0e1fce")],
        (
            "Depends on #25664: the first three commits are that PR's series, "
            "currently ending at c35b0e1fce."
        ),
    ),
    (
        "h-keep-hist-now",
        [(12, "bbbbbbb")],
        "Depends on #12, previously at head aaaaaaa, now head bbbbbbb",
    ),
    (
        "h-keep-hist-hex",
        [(12, "5d6e7f8")],
        "Depends on #12, previously at head 1a2b3c4, now head 5d6e7f8",
    ),
    ("h-keep-tilde", [(12, "aaaaaaa")], "Depends on #12 ~ head aaaaaaa."),
    ("h-keep-at", [(12, "aaaaaaa")], "Depends on #12 at head aaaaaaa."),
    (
        "h-keep-annotation-hist",
        [(12, "aaaaaaa")],
        "Depends on #12 (head aaaaaaa, previously head bbbbbbb).",
    ),
    ("h-keep-version", [(12, "aaaaaaa")], "Depends on #12 (v2, head aaaaaaa)."),
    (
        "s-sibling-word-repeat",
        [(12, "aaaaaaa")],
        "Stacked on PR 12 (head aaaaaaa), so once pull request #12 merges this rebases.",
    ),
    (
        "s-sibling-chain-ampersand",
        None,
        "Depends on #12 (head aaaaaaa), so until #12 & PR 13 land this waits.",
    ),
    (
        "s-sibling-see-chain-break",
        None,
        "Depends on #12 (head aaaaaaa), see #14 and #12 and #15 for context.",
    ),
    ("c-sibling-bang", None, "Depends on #12 {old head aaaaaaa! new head bbbbbbb}."),
    ("c-sibling-question", None, "Depends on #12 {old head aaaaaaa? new head bbbbbbb}."),
    (
        "c-sibling-old-brace-scope",
        [(12, "bbbbbbb")],
        "Depends on #12 {old head aaaaaaa} at head bbbbbbb.",
    ),
    ("h-sibling-two-tips", None, "Builds on PR 12 (tip aaaaaaa, now tip bbbbbbb)."),
    ("h-sibling-pulls-slash", None, "Stacked on PR 12 and pulls/13 (ending at bbbbbbb)."),
    ("h-sibling-issue-ref", None, "Based on pull request 12 and issue 13, ends at 5d6e7f8."),
)

DEPENDENCY_SCOPE_CASES: tuple[
    tuple[str, str, list[tuple[int, str]] | None, list[int] | None, str], ...
] = (
    ("b-refuse-cr", "refuse", None, None, "Depends on #12 [note). head bbbbbbb]"),
    ("b-refuse-paren", "refuse", None, None, "Depends on #12 (note]. head bbbbbbb)"),
    ("b-refuse-brace", "refuse", None, None, "Depends on #12 {note). head bbbbbbb}"),
    ("b-refuse-semicolon", "refuse", None, None, "Depends on #12 [note); head bbbbbbb]"),
    (
        "b-refuse-list",
        "refuse",
        None,
        None,
        "Depends on #12 [note). head aaaaaaa], #13 (head bbbbbbb)",
    ),
    ("b-refuse-hidden", "refuse", None, None, "Depends on #12 (note], #13 head bbbbbbb)"),
    ("b-keep-outside", "ok", [], [], "Depends on #12 [note]. Head bbbbbbb"),
    ("b-keep-stray-closer", "ok", [(12, "bbbbbbb")], [12], "Depends on #12 [head bbbbbbb)]"),
    ("b-keep-matched", "ok", [(12, "bbbbbbb")], [12], "Depends on #12 [head bbbbbbb]"),
    ("b-keep-nested", "ok", [(12, "bbbbbbb")], [12], "Depends on #12 [head bbbbbbb (rebased)]"),
    ("l-two", "ok", [], [1, 2], "Depends on #1 (old head aaaaaaa), #2"),
    (
        "l-mixed",
        "ok",
        [(2, "bbbbbbb")],
        [1, 2],
        "Depends on #1 (old head aaaaaaa), #2 (head bbbbbbb)",
    ),
    (
        "l-over",
        "ok",
        [],
        [1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
        "Depends on #1 (old head aaaaaaa), #2, #3, #4, #5, #6, #7, #8, #9, #10",
    ),
    (
        "l-over-head",
        "ok",
        [(2, "bbbbbbb")],
        [1, 2, 3, 4, 5, 6, 7, 8, 9],
        "Depends on #1 (old head aaaaaaa), #2 (head bbbbbbb), #3, #4, #5, #6, #7, #8, #9",
    ),
    (
        "l-eight",
        "ok",
        [],
        [1, 2, 3, 4, 5, 6, 7, 8],
        "Depends on #1 (old head aaaaaaa), #2, #3, #4, #5, #6, #7, #8",
    ),
    ("l-and", "ok", [], [12, 13], "Depends on #12 (old head aaaaaaa) and #13"),
    (
        "l-square",
        "ok",
        [(13, "bbbbbbb")],
        [12, 13],
        "Depends on #12 [old head aaaaaaa], #13 [head bbbbbbb]",
    ),
    (
        "l-member-words",
        "ok",
        [(12, "aaaaaaa")],
        [12, 13],
        "Depends on #12 (head aaaaaaa), #13 from an earlier series (head bbbbbbb)",
    ),
    ("l-trailing-hist", "ok", [], [12, 13], "Depends on #12 and #13 (previous head bbbbbbb)"),
    (
        "l-trailing-mixed",
        "refuse",
        None,
        None,
        "Depends on #12 and #13 (previous head aaaaaaa, now head bbbbbbb)",
    ),
    ("l-keep-lead-hist", "ok", [], [], "Previously depends on #12 and #13 (head bbbbbbb)"),
    (
        "l-keep-lead-hist-over",
        "ok",
        [],
        [],
        "Previously depends on #1, #2, #3, #4, #5, #6, #7, #8, #9, #10",
    ),
    ("l-keep-single-hist", "ok", [], [], "Depends on #12 (old head aaaaaaa)"),
    (
        "l-keep-control-over",
        "limit",
        None,
        None,
        "Depends on " + ", ".join(f"#{number} (head aaaaaaa)" for number in range(2, 11)),
    ),
    (
        "l-keep-two-current",
        "ok",
        [(12, "aaaaaaa"), (13, "bbbbbbb")],
        [12, 13],
        "Depends on #12 (head aaaaaaa), #13 (head bbbbbbb)",
    ),
    (
        "o-colon",
        "ok",
        [(12, "bbbbbbb")],
        [12],
        "Depends on #12: previous head aaaaaaa, now head bbbbbbb",
    ),
    (
        "o-dash",
        "ok",
        [(12, "bbbbbbb")],
        [12],
        "Depends on #12 - previous head aaaaaaa, now head bbbbbbb",
    ),
    (
        "o-stacked",
        "ok",
        [(12, "bbbbbbb")],
        [12],
        "Stacked on #12: old head aaaaaaa, now head bbbbbbb",
    ),
    (
        "o-list",
        "ok",
        [(13, "bbbbbbb")],
        [12, 13],
        "Depends on #12: old head aaaaaaa, #13 (head bbbbbbb)",
    ),
    ("o-keep-lead-hist-colon", "ok", [], [], "Previously stacked on #12: head bbbbbbb"),
    ("o-keep-lead-hist", "ok", [], [], "Previously stacked on #12 (head bbbbbbb)"),
    (
        "o-keep-words-unbracketed",
        "ok",
        [],
        [],
        "Depends on #12 from an earlier series head aaaaaaa",
    ),
    (
        "o-words-bracketed",
        "ok",
        [(13, "bbbbbbb")],
        [12, 13],
        "Depends on #12 from an earlier series (head aaaaaaa), #13 (head bbbbbbb)",
    ),
    (
        "o-words-unbracketed",
        "ok",
        [(13, "bbbbbbb")],
        [12, 13],
        "Depends on #12 from an earlier series head aaaaaaa, #13 (head bbbbbbb)",
    ),
    (
        "o-keep-comma",
        "ok",
        [(12, "bbbbbbb")],
        [12],
        "Depends on #12, previously at head aaaaaaa, now head bbbbbbb",
    ),
    ("o-keep-old-only", "ok", [], [], "Depends on #12: old head aaaaaaa"),
    ("o-keep-colon-current", "ok", [(12, "bbbbbbb")], [12], "Depends on #12: head bbbbbbb"),
    (
        "o-keep-bracketed",
        "ok",
        [(12, "bbbbbbb")],
        [12],
        "Depends on #12 (previous head aaaaaaa, now head bbbbbbb)",
    ),
    (
        "o-sibling-brackets",
        "ok",
        [(12, "bbbbbbb")],
        [12],
        "Depends on #12 (previous head aaaaaaa) (head bbbbbbb)",
    ),
    (
        "o-sibling-square",
        "ok",
        [(12, "bbbbbbb")],
        [12],
        "Depends on #12 [previous head aaaaaaa] (head bbbbbbb)",
    ),
    (
        "o-sibling-without-head",
        "ok",
        [(12, "bbbbbbb")],
        [12],
        "Depends on #12 (replaces the old series) (head bbbbbbb)",
    ),
    (
        "o-unbracketed-then-bracket",
        "ok",
        [(12, "bbbbbbb")],
        [12],
        "Depends on #12 previous head aaaaaaa (head bbbbbbb)",
    ),
    (
        "o-keep-sibling-old-last",
        "ok",
        [(12, "aaaaaaa")],
        [12],
        "Depends on #12 (head aaaaaaa) (previous head bbbbbbb)",
    ),
    ("a-refuse-cr", "refuse", None, None, "Depends on #12 head (aaaaaaa and #13 head bbbbbbb)"),
    ("a-refuse-comma", "refuse", None, None, "Depends on #12 head (aaaaaaa, #13 head bbbbbbb)"),
    ("a-refuse-square", "refuse", None, None, "Depends on #12 head [aaaaaaa and #13 head bbbbbbb]"),
    (
        "a-keep",
        "ok",
        [(12, "aaaaaaa"), (13, "bbbbbbb")],
        [12, 13],
        "Depends on #12 head (aaaaaaa) and #13 head bbbbbbb",
    ),
    ("a-keep-plain", "ok", [], [12, 13], "Depends on #12 and #13"),
    (
        "b-sibling-nested-extent",
        "ok",
        [(12, "bbbbbbb")],
        [12],
        "Depends on #12 [(note]) old] at head bbbbbbb",
    ),
    ("b-sibling-brace-bang", "refuse", None, None, "Stacked on PR 12 {note]! tip bbbbbbb}"),
    (
        "l-sibling-both-hist",
        "ok",
        [],
        [12, 13],
        "Stacked on PR 12 (prior head aaaaaaa) & PR 13 (former tip bbbbbbb)",
    ),
    (
        "l-sibling-trailing-three",
        "ok",
        [],
        [12, 13, 14],
        "Builds on PR 12, PR 13, and PR 14 [earlier tip bbbbbbb]",
    ),
    (
        "o-sibling-builds-prior-tip",
        "ok",
        [(12, "bbbbbbb")],
        [12],
        "Builds on PR 12: prior tip aaaaaaa, now tip bbbbbbb",
    ),
    (
        "o-sibling-and-former-list",
        "ok",
        [(13, "bbbbbbb")],
        [12, 13],
        "Based on PR 12 - former head aaaaaaa and PR 13 [tip bbbbbbb]",
    ),
    (
        "a-sibling-ampersand",
        "refuse",
        None,
        None,
        "Stacked on PR 12 tip (aaaaaaa & PR 13 tip bbbbbbb)",
    ),
    (
        "a-sibling-oxford-comma",
        "refuse",
        None,
        None,
        "On top of pull request 12 ending at (aaaaaaa, and PR #13 ending at bbbbbbb)",
    ),
)


class BaseClaimsTest(unittest.TestCase):
    """Verify base-claim extraction, filtering, staleness checks and CLI exit codes."""

    def setUp(self) -> None:
        """Create a temporary fixture directory registered for cleanup."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

    def write_fixture(self, name: str, content: str) -> Path:
        """Write UTF-8 fixture text inside the temporary directory."""
        path = self.tmp / name
        path.write_text(content, encoding="utf-8")
        return path

    def run_cli(self, *argv: str) -> tuple[int, str]:
        """Execute base_claims.main with captured stderr."""
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = base_claims.main(list(argv))
        return rc, stderr.getvalue()

    def test_find_base_claims_matches_supported_forms(self) -> None:
        """Supported base-claim phrasings return lowercased hex hashes in order."""
        forty_a = "a" * 40
        self.assertEqual(
            base_claims.find_base_claims("Base: FFmpeg master 46f23be8b197."),
            ["46f23be8b197"],
        )
        self.assertEqual(base_claims.find_base_claims(f"base: {forty_a}"), [forty_a])
        self.assertEqual(
            base_claims.find_base_claims("proposed base master abc1234"),
            ["abc1234"],
        )
        self.assertEqual(
            base_claims.find_base_claims("Base: FFmpeg commit 46F23BE8B197"),
            ["46f23be8b197"],
        )

    def test_find_base_claims_ignores_non_claims_and_boundaries(self) -> None:
        """Unrelated words, quotes, fences, history markers and 6-hex values are ignored."""
        fenced = "```text\nBase: master 46f23be8b197\n```\n"
        for sample in (
            "database 1234567",
            "base64 abcdef1",
            "parent a88838af4821",
            "> Base: master 46f23be8b197",
            fenced,
            "Previous base: 46f23be8b197",
            "base abc123",
        ):
            with self.subTest(sample=sample):
                self.assertEqual(base_claims.find_base_claims(sample), [])

    def test_stale_claims_checks_merge_base_prefixes(self) -> None:
        """Prefixes of merge_base pass while non-matching hashes are returned."""
        self.assertEqual(
            base_claims.stale_claims(f"Base: FFmpeg master {MERGE_BASE[:12]}.", MERGE_BASE),
            [],
        )
        self.assertEqual(
            base_claims.stale_claims("Base: FFmpeg master 46f23be8b197.", MERGE_BASE),
            ["46f23be8b197"],
        )
        self.assertEqual(
            base_claims.stale_claims(f"base: {MERGE_BASE[:7]}", MERGE_BASE.upper()),
            [],
        )

    def test_main_with_merge_base_and_body_file(self) -> None:
        """CLI --merge-base rejects stale claims and accepts current or absent claims."""
        stale_file = self.write_fixture("stale.md", "Base: FFmpeg master 46f23be8b197.\n")
        rc, err = self.run_cli("--merge-base", MERGE_BASE, str(stale_file))
        self.assertEqual(rc, 1)
        self.assertIn(
            f"{stale_file}: names base 46f23be8b197, the live merge base is {MERGE_BASE}",
            err,
        )

        current_file = self.write_fixture("current.md", f"Base: {MERGE_BASE[:12]}\n")
        rc, err = self.run_cli("--merge-base", MERGE_BASE, str(current_file))
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")

        plain_file = self.write_fixture("plain.md", "No base commit mentioned here.\n")
        rc, err = self.run_cli("--merge-base", MERGE_BASE, str(plain_file))
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")

    def test_main_with_pull_json_and_live_body(self) -> None:
        """CLI --pull-json validates merge_base presence and optional live PR body claims."""
        missing_base = self.write_fixture("missing.json", json.dumps({"body": ""}))
        claim_file = self.write_fixture("claim.md", "Base: FFmpeg master 46f23be8b197.\n")
        plain_file = self.write_fixture("plain.md", "Unrelated text.\n")

        rc, err = self.run_cli("--pull-json", str(missing_base), str(claim_file))
        self.assertEqual(rc, 2)
        self.assertNotEqual(err, "")

        rc, err = self.run_cli("--pull-json", str(missing_base), str(plain_file))
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")

        stale_pull = self.write_fixture(
            "stale.json",
            json.dumps({"merge_base": MERGE_BASE, "body": "Base: FFmpeg master 46f23be8b197.\n"}),
        )
        rc, err = self.run_cli("--pull-json", str(stale_pull), "--live-body")
        self.assertEqual(rc, 1)
        self.assertIn("live PR body", err)

        rc, err = self.run_cli("--pull-json", str(stale_pull))
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")

    def test_main_stdin_and_input_errors(self) -> None:
        """CLI stdin reading works and unreadable inputs or bad merge bases return 2."""
        payload = json.dumps(
            {"merge_base": MERGE_BASE, "body": "Base: FFmpeg master 46f23be8b197.\n"}
        )
        with unittest.mock.patch("sys.stdin", io.StringIO(payload)):
            rc, err = self.run_cli("--pull-json", "-", "--live-body")
        self.assertEqual(rc, 1)
        self.assertIn("live PR body: names base 46f23be8b197", err)

        rc, err = self.run_cli("--merge-base", MERGE_BASE, str(self.tmp / "nonexistent.md"))
        self.assertEqual(rc, 2)
        self.assertNotEqual(err, "")

        claim_file = self.write_fixture("claim.md", "Base: FFmpeg master 46f23be8b197.\n")
        rc, err = self.run_cli("--merge-base", "short", str(claim_file))
        self.assertEqual(rc, 2)
        self.assertNotEqual(err, "")

    def test_find_base_claims_commonmark_fences(self) -> None:
        """CommonMark backtick and tilde fences track marker, length, indent and info strings."""
        cases = (
            ("````text\n```\n````\nBase: aaaaaaa.\n", ["aaaaaaa"]),
            ("~~~\nBase: aaaaaaa.\n~~~\n", []),
            ("```\nBase: aaaaaaa.\n````  \nBase: bbbbbbb.\n", ["bbbbbbb"]),
            ("```\n``` text\nBase: aaaaaaa.\n```\n", []),
            ("~~~\n```\nBase: aaaaaaa.\n~~~\nBase: bbbbbbb.\n", ["bbbbbbb"]),
            ("    ```\nBase: aaaaaaa.\n", ["aaaaaaa"]),
            ("``` a`b\nBase: aaaaaaa.\n", ["aaaaaaa"]),
        )
        for sample, expected in cases:
            with self.subTest(sample=sample):
                self.assertEqual(base_claims.find_base_claims(sample), expected)

    def test_find_base_claims_clause_scoped_history_words(self) -> None:
        """History markers drop only claims in their own clause and keep later current claims."""
        compound = "Previous base: ccccccc; current base: aaaaaaa."
        self.assertEqual(base_claims.find_base_claims(compound), ["aaaaaaa"])
        self.assertEqual(base_claims.stale_claims(compound, "c" * 40), ["aaaaaaa"])
        self.assertEqual(
            base_claims.find_base_claims("Previous base: ccccccc, now base aaaaaaa"),
            ["aaaaaaa"],
        )
        self.assertEqual(
            base_claims.find_base_claims("rebased from the previous base abc1234"),
            [],
        )

    def test_main_head_option(self) -> None:
        """CLI --head checks exact 40-hex pull head.sha and rejects short or invalid heads."""
        pull_file = self.write_fixture(
            "pull.json",
            json.dumps({"head": {"sha": "a" * 40}, "merge_base": "c" * 40}),
        )
        rc, err = self.run_cli("--pull-json", str(pull_file), "--head", "a" * 40)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")

        rc, err = self.run_cli("--pull-json", str(pull_file), "--head", "A" * 40)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")

        rc, err = self.run_cli("--pull-json", str(pull_file), "--head", "b" * 40)
        self.assertEqual(rc, 3)
        self.assertIn("pull head", err)

        no_head = self.write_fixture("no_head.json", json.dumps({"merge_base": "c" * 40}))
        rc, err = self.run_cli("--pull-json", str(no_head), "--head", "a" * 40)
        self.assertEqual(rc, 2)
        self.assertNotEqual(err, "")

        rc, err = self.run_cli("--merge-base", "c" * 40, "--head", "a" * 40)
        self.assertEqual(rc, 2)
        self.assertNotEqual(err, "")

        rc, err = self.run_cli("--pull-json", str(pull_file), "--head", "xyz")
        self.assertEqual(rc, 2)
        self.assertIn("full 40-hex", err)

        rc, err = self.run_cli("--pull-json", str(pull_file), "--head", "aaaaaaa")
        self.assertEqual(rc, 2)
        self.assertIn("full 40-hex", err)

    def test_main_label_option(self) -> None:
        """CLI --label replaces the file path in stale-claim diagnostic messages."""
        stale_file = self.write_fixture("stale.md", "Base: FFmpeg master 46f23be8b197.\n")
        rc, err = self.run_cli("--merge-base", MERGE_BASE, "--label", "shown-name", str(stale_file))
        self.assertEqual(rc, 1)
        self.assertTrue(err.startswith("shown-name:"), err)

    def test_dependency_examples(self) -> None:
        """Review examples and uppercase heads yield normalized dependency claims."""
        cases = (
            (
                (
                    "Depends on #25664: the first three commits are that PR's series, "
                    "currently ending at c35b0e1fce."
                ),
                [(25664, "c35b0e1fce")],
            ),
            (
                (
                    "This branch is stacked on pull request 25726 (head edd7328845e3); "
                    "only the last three commits are new here."
                ),
                [(25726, "edd7328845e3")],
            ),
            ("on top of PR #12 (head: ABCDEF1)", [(12, "abcdef1")]),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(base_claims.find_dependency_claims(text), expected)

    def test_dependency_list_pairs_each_members_own_head(self) -> None:
        """Each list reference owns only the head inside its member span."""
        for verb in ("depends on", "stacked on", "on top of", "builds on", "based on"):
            for reference in ("#13", "PR #13", "PR 13", "pull request #13", "pull request 13"):
                text = f"{verb.upper()} #12 (head AAAAAAA) and {reference.upper()} (tip bbbbbbb)"
                with self.subTest(text=text):
                    self.assertEqual(
                        base_claims.find_dependency_claims(text), [(12, "aaaaaaa"), (13, "bbbbbbb")]
                    )

    def test_dependency_comma_list_pairs_each_members_own_head(self) -> None:
        """Comma and Oxford-comma lists pair each member with its own head."""
        for separator in (", ", ", and "):
            with self.subTest(separator=separator):
                self.assertEqual(
                    base_claims.find_dependency_claims(
                        f"Depends on #12 (head aaaaaaa){separator}PR #13 (head bbbbbbb)"
                    ),
                    [(12, "aaaaaaa"), (13, "bbbbbbb")],
                )

    def test_dependency_ampersand_list_pairs_each_members_own_head(self) -> None:
        """Ampersand lists pair each member with its own head."""
        self.assertEqual(
            base_claims.find_dependency_claims(
                "Depends on #12 (head aaaaaaa) & #13 (head bbbbbbb)"
            ),
            [(12, "aaaaaaa"), (13, "bbbbbbb")],
        )

    def test_dependency_list_headless_member_needs_no_lookup(self) -> None:
        """A headless final member borrows no head, so only the claimed member is listed."""
        text = "Depends on #12 (head aaaaaaa) and #13"
        self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")])
        body = self.write_fixture("body.md", text)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc, err = self.run_cli("--merge-base", MERGE_BASE, "--list-dependencies", str(body))
        self.assertEqual((rc, err, stdout.getvalue()), (0, "", "12\n"))

    def test_dependency_list_trailing_head_is_ambiguous(self) -> None:
        """A lone trailing list head fails closed with numbers and repair instructions."""
        message = (
            r"ambiguous.*#12.*#13.*bbbbbbb.*head right after each reference"
            r".*one dependency per sentence"
        )
        for separator in (" and ", ", ", ", and ", " & "):
            with self.subTest(separator=separator), self.assertRaisesRegex(ValueError, message):
                base_claims.find_dependency_claims(f"Depends on #12{separator}#13 (head bbbbbbb)")

    def test_dependency_cli_ambiguous_list_refuses_check_and_listing(self) -> None:
        """Both CLI modes return two and explain an ambiguous trailing list head."""
        body = self.write_fixture("body.md", "Depends on #12 and #13 (head bbbbbbb)")
        dependency = self.dependency_json({"head": {"sha": "b" * 40}})
        for flags in ((), ("--list-dependencies",)):
            with self.subTest(flags=flags):
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    rc, err = self.run_cli(
                        "--merge-base",
                        MERGE_BASE,
                        "--dependency-json",
                        f"12={dependency}",
                        *flags,
                        str(body),
                    )
                self.assertEqual(rc, 2)
                for detail in (
                    "ambiguous",
                    "#12",
                    "#13",
                    "bbbbbbb",
                    "head right after each reference",
                    "one dependency per sentence",
                ):
                    self.assertIn(detail, err)
                self.assertEqual(stdout.getvalue(), "")

    def test_dependency_list_limit_counts_only_members_with_heads(self) -> None:
        """Members without a head cost no fetch; one more head than the limit is refused."""
        limit = base_claims.MAX_DEPENDENCIES
        headless = ", ".join(f"#{number}" for number in range(100, 101 + limit))
        heads = [f"#{number} (head aaaaaaa)" for number in range(1, limit + 2)]
        message = f"more than {limit} dependency PRs with a named head"
        for text, listed in (
            (f"Depends on {headless}", []),
            (f"Depends on {', '.join(heads[:-1])}, {headless}", list(range(1, limit + 1))),
            (f"Depends on {', '.join(heads)}", None),
        ):
            body = self.write_fixture("body.md", text)
            with self.subTest(text=text):
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    rc, err = self.run_cli(
                        "--merge-base", MERGE_BASE, "--list-dependencies", str(body)
                    )
                if listed is None:
                    self.assertEqual((rc, stdout.getvalue()), (2, ""))
                    self.assertIn(message, err)
                else:
                    self.assertEqual((rc, err), (0, ""))
                    self.assertEqual(stdout.getvalue(), "".join(f"{n}\n" for n in listed))

    def test_dependency_limit_spans_texts(self) -> None:
        """Heads named in several texts share one limit."""
        limit = base_claims.MAX_DEPENDENCIES
        texts = [("body", f"Depends on #{number} (head aaaaaaa)") for number in range(1, limit + 2)]
        self.assertEqual(len(base_claims._claimed_numbers(texts[:-1])), limit)
        with self.assertRaisesRegex(ValueError, f"more than {limit} dependency PRs"):
            base_claims._claimed_numbers(texts)

    def test_dependency_list_lead_history_applies_to_every_member(self) -> None:
        """Lead-clause history suppresses every member's head across list commas."""
        for history in ("Previous", "prior", "earlier", "former", "old", "previously"):
            text = f"{history} dependency: depends on #12 (head aaaaaaa), #13 (head bbbbbbb)"
            with self.subTest(history=history):
                self.assertEqual(base_claims.find_dependency_claims(text), [])
                self.assertEqual(base_claims._dependency_numbers([("body", text)]), [])

    def test_dependency_list_first_member_after_history_stays_local(self) -> None:
        """History after the first member reference drops only its head and lists both members."""
        for history in ("Previous", "prior", "earlier", "former", "old", "previously"):
            text = f"Depends on #12 {history} (head aaaaaaa), #13 (head bbbbbbb)"
            with self.subTest(history=history):
                try:
                    claims = base_claims.find_dependency_claims(text)
                    numbers = base_claims._dependency_numbers([("body", text)])
                except ValueError as error:
                    self.fail(f"unexpected ValueError: {error}")
                else:
                    self.assertEqual(claims, [(13, "bbbbbbb")])
                    self.assertEqual(numbers, [12, 13])

    def test_dependency_list_history_is_local_to_each_members_clauses(self) -> None:
        """Member history stays local and ordinary clause breaks retain their meaning."""
        cases = (
            ("Depends on #12 (old head aaaaaaa), #13 (head bbbbbbb)", [(13, "bbbbbbb")]),
            (
                "Depends on #12 (head aaaaaaa), #13 from an earlier series (head bbbbbbb)",
                [(12, "aaaaaaa")],
            ),
            (
                "Depends on #12 (head aaaaaaa), #13 (previous head bbbbbbb, now head ccccccc)",
                [(12, "aaaaaaa"), (13, "ccccccc")],
            ),
            (
                "Previous dependency, depends on #12 (head aaaaaaa), #13 (head bbbbbbb)",
                [(12, "aaaaaaa"), (13, "bbbbbbb")],
            ),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(base_claims.find_dependency_claims(text), expected)

    def test_dependency_cli_second_list_members_stale_head_names_its_number(self) -> None:
        """A matching first head cannot hide a stale head belonging to the second member."""
        body = self.write_fixture("body.md", "Depends on #12 (head bbbbbbb) and #13 (head aaaaaaa)")
        dependency = self.dependency_json({"head": {"sha": "b" * 40}})
        rc, err = self.run_cli(
            "--merge-base",
            MERGE_BASE,
            "--dependency-json",
            f"12={dependency}",
            "--dependency-json",
            f"13={dependency}",
            str(body),
        )
        self.assertEqual(rc, 1)
        self.assertEqual(
            err, f"{body}: names head aaaaaaa of #13, the live head of #13 is {'b' * 40}\n"
        )

    def test_dependency_list_stops_before_unrelated_text(self) -> None:
        """Unrelated prose terminates list membership and its members' own head spans."""
        text = "Depends on #12 (head aaaaaaa) and #13 (head bbbbbbb), unrelated #14 head ccccccc"
        self.assertEqual(
            base_claims.find_dependency_claims(text), [(12, "aaaaaaa"), (13, "bbbbbbb")]
        )

    def test_dependency_list_nonmember_owns_unsupported_head(self) -> None:
        """A nearest nonmember reference owns its head even with an unsupported opener."""
        for reference in ("#14", "PR 14", "pull request 14"):
            for annotation in ("head ccccccc", "~ head ccccccc", "{head ccccccc}"):
                text = (
                    "Depends on #12 (head aaaaaaa) and #13 (head bbbbbbb), "
                    f"see {reference} {annotation}"
                )
                with self.subTest(text=text):
                    self.assertEqual(
                        base_claims.find_dependency_claims(text), [(12, "aaaaaaa"), (13, "bbbbbbb")]
                    )

    def test_dependency_list_unpaired_head_names_nearest_member_and_hex(self) -> None:
        """Unsupported member annotations fail closed and identify their reference and head."""
        for reference in ("#13", "PR 13", "pull request 13"):
            for annotation in ("~ head bbbbbbb", "{head bbbbbbb}"):
                text = f"Depends on #12 (head aaaaaaa) and {reference} {annotation}"
                with self.subTest(text=text), self.assertRaisesRegex(ValueError, r"#13.*bbbbbbb"):
                    base_claims.find_dependency_claims(text)

    def test_dependency_cli_unpaired_head_names_nearest_member_and_hex(self) -> None:
        """Both CLI modes identify unpaired member heads even when both live heads match."""
        first = self.dependency_json()
        second = self.write_fixture("second.json", json.dumps({"head": {"sha": "b" * 40}}))
        for annotation in ("~ head bbbbbbb", "{head bbbbbbb}"):
            body = self.write_fixture(
                "body.md", f"Depends on #12 (head aaaaaaa) and #13 {annotation}"
            )
            for flags in ((), ("--list-dependencies",)):
                with self.subTest(annotation=annotation, flags=flags):
                    rc, err = self.run_cli(
                        "--merge-base",
                        MERGE_BASE,
                        "--dependency-json",
                        f"12={first}",
                        "--dependency-json",
                        f"13={second}",
                        *flags,
                        str(body),
                    )
                    self.assertEqual(rc, 2)
                    self.assertRegex(err, r"#13.*bbbbbbb")

    def test_dependency_list_colon_heads_belong_to_their_own_members(self) -> None:
        """A colon on either list member preserves both reference and head pairs."""
        for text in (
            "Depends on #12: head aaaaaaa and #13 (head bbbbbbb)",
            "Depends on #12 (head aaaaaaa) and #13: head bbbbbbb",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    base_claims.find_dependency_claims(text), [(12, "aaaaaaa"), (13, "bbbbbbb")]
                )

    def test_dependency_cli_colon_heads_list_both_members(self) -> None:
        """Listing prints both dependency numbers with a colon on either member."""
        for text in (
            "Depends on #12: head aaaaaaa and #13 (head bbbbbbb)",
            "Depends on #12 (head aaaaaaa) and #13: head bbbbbbb",
        ):
            with self.subTest(text=text):
                body = self.write_fixture("body.md", text)
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    rc, err = self.run_cli(
                        "--merge-base", MERGE_BASE, "--list-dependencies", str(body)
                    )
                self.assertEqual((rc, err, stdout.getvalue()), (0, "", "12\n13\n"))

    def test_dependency_cli_colon_heads_reject_stale_second_member(self) -> None:
        """A matching first head cannot hide stale member thirteen across a colon."""
        dependency = self.dependency_json()
        for text in (
            "Depends on #12: head aaaaaaa and #13 (head bbbbbbb)",
            "Depends on #12 (head aaaaaaa) and #13: head bbbbbbb",
        ):
            with self.subTest(text=text):
                body = self.write_fixture("body.md", text)
                rc, err = self.run_cli(
                    "--merge-base",
                    MERGE_BASE,
                    "--dependency-json",
                    f"12={dependency}",
                    "--dependency-json",
                    f"13={dependency}",
                    str(body),
                )
                self.assertEqual(rc, 1)
                self.assertEqual(
                    err, f"{body}: names head bbbbbbb of #13, the live head of #13 is {'a' * 40}\n"
                )

    def test_dependency_single_colon_head_is_preserved(self) -> None:
        """A single colon-separated dependency head retains its original pairing."""
        self.assertEqual(
            base_claims.find_dependency_claims("Depends on #12: head aaaaaaa"), [(12, "aaaaaaa")]
        )

    def test_dependency_single_dash_and_bracket_heads_are_preserved(self) -> None:
        """Single dash and bracket heads retain their existing reference pairing."""
        for annotation in ("- head bbbbbbb", "[head bbbbbbb]"):
            with self.subTest(annotation=annotation):
                self.assertEqual(
                    base_claims.find_dependency_claims(f"Depends on #13 {annotation}"),
                    [(13, "bbbbbbb")],
                )

    def test_dependency_list_member_openers_pair_both_positions(self) -> None:
        """Every supported opener attributes heads to its own member in either position."""
        for annotation in (
            ": head {}",
            "- head {}",
            "\u2013 head {}",
            "\u2014 head {}",
            "[head {}]",
        ):
            for text in (
                "Depends on #12 (head aaaaaaa) and #13 " + annotation.format("bbbbbbb"),
                "Depends on #12 " + annotation.format("aaaaaaa") + " and #13 (head bbbbbbb)",
            ):
                with self.subTest(text=text):
                    self.assertEqual(
                        base_claims._dependency_records(text),
                        [(12, None), (12, "aaaaaaa"), (13, None), (13, "bbbbbbb")],
                    )

    def test_dependency_list_dash_first_does_not_borrow_second_head(self) -> None:
        """A first-member dash cannot consume the following member's distinct head."""
        text = "Depends on #12 - head aaaaaaa and #13 (head ccccccc)"
        self.assertEqual(
            base_claims.find_dependency_claims(text), [(12, "aaaaaaa"), (13, "ccccccc")]
        )
        self.assertEqual(base_claims._dependency_numbers([("body", text)]), [12, 13])

    def test_dependency_cli_member_openers_list_both_members(self) -> None:
        """Listing preserves both members with dash or bracket annotations."""
        for annotation in ("- head {}", "\u2013 head {}", "\u2014 head {}", "[head {}]"):
            for text in (
                "Depends on #12 (head aaaaaaa) and #13 " + annotation.format("bbbbbbb"),
                "Depends on #12 " + annotation.format("aaaaaaa") + " and #13 (head ccccccc)",
            ):
                with self.subTest(text=text):
                    body = self.write_fixture("body.md", text)
                    stdout = io.StringIO()
                    with contextlib.redirect_stdout(stdout):
                        rc, err = self.run_cli(
                            "--merge-base", MERGE_BASE, "--list-dependencies", str(body)
                        )
                    self.assertEqual((rc, err, stdout.getvalue()), (0, "", "12\n13\n"))

    def test_dependency_cli_member_openers_reject_stale_second_head(self) -> None:
        """A current first member cannot hide a stale dash or bracket second member."""
        dependency = self.dependency_json()
        for annotation in ("- head bbbbbbb", "\u2013 head bbbbbbb", "[head bbbbbbb]"):
            with self.subTest(annotation=annotation):
                body = self.write_fixture(
                    "body.md", f"Depends on #12 (head aaaaaaa) and #13 {annotation}"
                )
                rc, err = self.run_cli(
                    "--merge-base",
                    MERGE_BASE,
                    "--dependency-json",
                    f"12={dependency}",
                    "--dependency-json",
                    f"13={dependency}",
                    str(body),
                )
                self.assertEqual(rc, 1)
                self.assertIn("names head bbbbbbb of #13", err)

    def test_dependency_list_dash_member_counts_toward_limit(self) -> None:
        """A dash before the first head cannot hide that member from the bound."""
        members = "Depends on #1 - head aaaaaaa, " + ", ".join(
            f"#{n} (head bbbbbbb)" for n in range(2, 9)
        )
        self.assertEqual(base_claims._claimed_numbers([("body", members)]), list(range(1, 9)))
        text = members + ", #9 (head bbbbbbb)"
        message = "more than 8 dependency PRs with a named head"
        with self.assertRaisesRegex(ValueError, message):
            base_claims.find_dependency_claims(text)
        body = self.write_fixture("body.md", text)
        for flags in ((), ("--list-dependencies",)):
            with self.subTest(flags=flags):
                rc, err = self.run_cli("--merge-base", MERGE_BASE, *flags, str(body))
                self.assertEqual(rc, 2)
                self.assertIn(message, err)

    def test_dependency_list_unpaired_current_heads_fail_closed(self) -> None:
        """Unknown tilde and brace openers cannot silently discard current list heads."""
        for annotation in ("~ head bbbbbbb", "{head bbbbbbb}"):
            text = f"Depends on #12 (head aaaaaaa) and #13 {annotation}"
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, r"#12.*#13"):
                base_claims.find_dependency_claims(text)

    def test_dependency_cli_unpaired_current_heads_fail_closed(self) -> None:
        """Both CLI modes refuse unpaired current heads even with matching live heads."""
        dependency = self.dependency_json()
        for annotation in ("~ head aaaaaaa", "{head aaaaaaa}"):
            body = self.write_fixture(
                "body.md", f"Depends on #12 (head aaaaaaa) and #13 {annotation}"
            )
            for flags in ((), ("--list-dependencies",)):
                with self.subTest(annotation=annotation, flags=flags):
                    stdout = io.StringIO()
                    with contextlib.redirect_stdout(stdout):
                        rc, err = self.run_cli(
                            "--merge-base",
                            MERGE_BASE,
                            "--dependency-json",
                            f"12={dependency}",
                            "--dependency-json",
                            f"13={dependency}",
                            *flags,
                            str(body),
                        )
                    self.assertEqual(rc, 2)
                    self.assertIn("#12", err)
                    self.assertIn("#13", err)
                    self.assertEqual(stdout.getvalue(), "")

    def test_dependency_list_hidden_members_fail_closed(self) -> None:
        """A single-member fallback rejects separator-led references hidden by an opener."""
        text = "Depends on #12 ~ head aaaaaaa, #13"
        with self.assertRaisesRegex(ValueError, r"#12.*#13"):
            base_claims.find_dependency_claims(text)

    def test_dependency_cli_hidden_members_fail_closed(self) -> None:
        """Hidden fallback members return two in both CLI modes with matching live heads."""
        body = self.write_fixture("body.md", "Depends on #12 ~ head aaaaaaa, #13")
        dependency = self.dependency_json()
        for flags in ((), ("--list-dependencies",)):
            with self.subTest(flags=flags):
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    rc, err = self.run_cli(
                        "--merge-base",
                        MERGE_BASE,
                        "--dependency-json",
                        f"12={dependency}",
                        *flags,
                        str(body),
                    )
                self.assertEqual(rc, 2)
                self.assertIn("#12", err)
                self.assertIn("#13", err)
                self.assertEqual(stdout.getvalue(), "")

    def test_dependency_list_first_annotation_rejects_hidden_word_members(self) -> None:
        """Word-form members inside the first annotation cannot be silently discarded."""
        for annotation in (
            "(head aaaaaaa, and PR 13 head bbbbbbb)",
            "(head aaaaaaa, PR 13 head bbbbbbb)",
            "[head aaaaaaa, and pull request 13 head bbbbbbb]",
            "(head aaaaaaa, and PR 13)",
        ):
            with (
                self.subTest(annotation=annotation),
                self.assertRaisesRegex(ValueError, r"#12.*#13"),
            ):
                base_claims.find_dependency_claims(f"Depends on #12 {annotation}.")

    def test_dependency_cli_first_annotation_rejects_hidden_word_members(self) -> None:
        """Both modes reject hidden first-annotation members with empty stdout."""
        dependency = self.dependency_json()
        options = [
            arg for number in (12, 13) for arg in ("--dependency-json", f"{number}={dependency}")
        ]
        for annotation in (
            "(head aaaaaaa, and PR 13 head bbbbbbb)",
            "(head aaaaaaa, PR 13 head bbbbbbb)",
            "[head aaaaaaa, and pull request 13 head bbbbbbb]",
            "(head aaaaaaa, and PR 13)",
        ):
            body = self.write_fixture("body.md", f"Depends on #12 {annotation}.")
            for flags in ((), ("--list-dependencies",)):
                with self.subTest(annotation=annotation, flags=flags):
                    stdout = io.StringIO()
                    with contextlib.redirect_stdout(stdout):
                        rc, err = self.run_cli(
                            "--merge-base", MERGE_BASE, *options, *flags, str(body)
                        )
                    self.assertEqual(rc, 2)
                    self.assertRegex(err, r"#12.*#13")
                    self.assertEqual(stdout.getvalue(), "")

    def test_dependency_list_later_annotation_rejects_hidden_word_member(self) -> None:
        """A word-form member hidden in a later annotation names all window references."""
        text = "Depends on #12 (head aaaaaaa), #13 (head bbbbbbb, and PR 14 head ccccccc)."
        with self.assertRaisesRegex(ValueError, r"#12.*#13.*#14"):
            base_claims.find_dependency_claims(text)

    def test_dependency_cli_later_annotation_rejects_hidden_word_member(self) -> None:
        """Both modes reject hidden later-annotation members with empty stdout."""
        body = self.write_fixture(
            "body.md",
            "Depends on #12 (head aaaaaaa), #13 (head bbbbbbb, and PR 14 head ccccccc).",
        )
        dependency = self.dependency_json()
        options = [
            arg
            for number in (12, 13, 14)
            for arg in ("--dependency-json", f"{number}={dependency}")
        ]
        for flags in ((), ("--list-dependencies",)):
            with self.subTest(flags=flags):
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    rc, err = self.run_cli("--merge-base", MERGE_BASE, *options, *flags, str(body))
                self.assertEqual(rc, 2)
                self.assertRegex(err, r"#12.*#13.*#14")
                self.assertEqual(stdout.getvalue(), "")

    def test_dependency_list_truncated_middle_member_rejects_hidden_tail(self) -> None:
        """A truncated multi-member list rejects later members with their full attribution."""
        for annotation in (": aaaaaaa", " ~ previous head aaaaaaa"):
            text = f"Depends on #12 (head aaaaaaa), #13{annotation}, #14 (head bbbbbbb)"
            with (
                self.subTest(annotation=annotation),
                self.assertRaisesRegex(ValueError, r"#12.*#13.*#14"),
            ):
                base_claims.find_dependency_claims(text)

    def test_dependency_cli_truncated_middle_member_rejects_hidden_tail(self) -> None:
        """Both modes reject hidden tails even when all supplied live heads match."""
        dependency = self.dependency_json()
        options = [
            arg
            for number in (12, 13, 14)
            for arg in ("--dependency-json", f"{number}={dependency}")
        ]
        for annotation in (": aaaaaaa", " ~ previous head aaaaaaa"):
            for head in ("aaaaaaa", "bbbbbbb"):
                body = self.write_fixture(
                    "body.md", f"Depends on #12 (head aaaaaaa), #13{annotation}, #14 (head {head})"
                )
                for flags in ((), ("--list-dependencies",)):
                    with self.subTest(annotation=annotation, head=head, flags=flags):
                        stdout = io.StringIO()
                        with contextlib.redirect_stdout(stdout):
                            rc, err = self.run_cli(
                                "--merge-base", MERGE_BASE, *options, *flags, str(body)
                            )
                        self.assertEqual(rc, 2)
                        self.assertRegex(err, r"#12.*#13.*#14")
                        self.assertEqual(stdout.getvalue(), "")

    def test_dependency_list_truncated_nine_members_fail_closed(self) -> None:
        """A truncated second member cannot hide a list beyond the eight-member bound."""
        text = "Depends on #1 (head aaaaaaa), #2: aaaaaaa, " + ", ".join(
            f"#{number} (head bbbbbbb)" for number in range(3, 10)
        )
        with self.assertRaisesRegex(ValueError, r"#1.*#2.*#9"):
            base_claims.find_dependency_claims(text)

    def test_dependency_cli_truncated_nine_members_fail_closed(self) -> None:
        """Both modes reject hidden excess members instead of listing only the first two."""
        text = "Depends on #1 (head aaaaaaa), #2: aaaaaaa, " + ", ".join(
            f"#{number} (head bbbbbbb)" for number in range(3, 10)
        )
        body = self.write_fixture("body.md", text)
        dependency = self.dependency_json()
        options = [
            arg for number in (1, 2) for arg in ("--dependency-json", f"{number}={dependency}")
        ]
        for flags in ((), ("--list-dependencies",)):
            with self.subTest(flags=flags):
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    rc, err = self.run_cli("--merge-base", MERGE_BASE, *options, *flags, str(body))
                self.assertEqual(rc, 2)
                self.assertRegex(err, r"#1.*#2.*#9")
                self.assertEqual(stdout.getvalue(), "")

    def test_dependency_list_marked_middle_member_preserves_third_claim(self) -> None:
        """A supported middle annotation keeps all three members paired with their heads."""
        text = "Depends on #12 (head aaaaaaa), #13: head aaaaaaa, #14 (head bbbbbbb)"
        self.assertEqual(
            base_claims.find_dependency_claims(text),
            [(12, "aaaaaaa"), (13, "aaaaaaa"), (14, "bbbbbbb")],
        )

    def test_dependency_cli_marked_middle_member_checks_stale_third(self) -> None:
        """Check mode still names the stale third member after a supported middle annotation."""
        body = self.write_fixture(
            "body.md", "Depends on #12 (head aaaaaaa), #13: head aaaaaaa, #14 (head bbbbbbb)"
        )
        dependency = self.dependency_json()
        options = [
            arg
            for number in (12, 13, 14)
            for arg in ("--dependency-json", f"{number}={dependency}")
        ]
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc, err = self.run_cli("--merge-base", MERGE_BASE, *options, str(body))
        self.assertEqual(rc, 1)
        self.assertIn("head bbbbbbb of #14", err)
        self.assertEqual(stdout.getvalue(), "")

    def test_dependency_list_nonmember_prose_keeps_two_claims(self) -> None:
        """Separator-led prose without a leading member remains a nonmember boundary."""
        for tail in ("unrelated #14 head ccccccc", "see #14 ~ head ccccccc", "unrelated text"):
            text = f"Depends on #12 (head aaaaaaa) and #13 (head bbbbbbb), {tail}"
            with self.subTest(tail=tail):
                self.assertEqual(
                    base_claims.find_dependency_claims(text), [(12, "aaaaaaa"), (13, "bbbbbbb")]
                )

    def test_dependency_list_history_precedes_trailing_head_ambiguity(self) -> None:
        """Historical reference and head clauses are ignored before ambiguity checks."""
        for text in (
            "Previously depends on #12 and #13 (head bbbbbbb)",
            "Depends on #12 and #13 (previous head bbbbbbb)",
        ):
            with self.subTest(text=text):
                self.assertEqual(base_claims.find_dependency_claims(text), [])

    def test_dependency_list_see_prose_does_not_hide_later_and_members(self) -> None:
        """Unrelated prose after parsed members ends the hidden-member scan at , see."""
        text = (
            "Depends on #12 (head aaaaaaa) and #13 (head bbbbbbb), see #14 and #15 for benchmarks."
        )
        self.assertEqual(
            base_claims.find_dependency_claims(text), [(12, "aaaaaaa"), (13, "bbbbbbb")]
        )

    def test_dependency_list_hidden_member_before_see_prose_still_raises(self) -> None:
        """A hidden truncated member before see prose still fails closed."""
        text = (
            "Depends on #12 (head aaaaaaa), #13: aaaaaaa, #14 (head bbbbbbb), see #15 for context."
        )
        with self.assertRaisesRegex(ValueError, r"#12.*#13.*#14"):
            base_claims.find_dependency_claims(text)

    def test_dependency_list_historical_lead_skips_hidden_truncated_members(self) -> None:
        """A Previously lead is historical first; truncated list yields no claims or numbers."""
        text = "Previously stacked on #12 ~ head aaaaaaa, #13 (head bbbbbbb)."
        self.assertEqual(base_claims.find_dependency_claims(text), [])
        self.assertEqual(base_claims._dependency_numbers([("body", text)]), [])

    def test_dependency_list_historical_lead_without_heads_yields_no_member_numbers(self) -> None:
        """Headless historical lists emit no claims and no numbers to fetch."""
        text = "Previously stacked on #12 and #13."
        self.assertEqual(base_claims.find_dependency_claims(text), [])
        self.assertEqual(base_claims._dependency_numbers([("body", text)]), [])

    def test_dependency_list_truncated_without_historical_lead_still_raises(self) -> None:
        """The truncated middle form without Previously still fails closed."""
        text = "Depends on #12 ~ head aaaaaaa, #13 (head bbbbbbb)."
        with self.assertRaisesRegex(ValueError, r"#12.*#13"):
            base_claims.find_dependency_claims(text)

    def test_dependency_list_bracketed_old_is_local_to_one_member(self) -> None:
        """Bracketed old on one member drops only that head and keeps later members."""
        text = "Depends on #12 [old head aaaaaaa], #13 [head bbbbbbb]"
        self.assertEqual(base_claims.find_dependency_claims(text), [(13, "bbbbbbb")])
        self.assertEqual(base_claims._dependency_numbers([("body", text)]), [12, 13])

    def test_dependency_bracket_history_drops_previous_keeps_now_head(self) -> None:
        """Bracket history stops at an inner comma and the later head stays current."""
        text = "Depends on #12 [previous head aaaaaaa, now head bbbbbbb]."
        self.assertEqual(base_claims.find_dependency_claims(text), [(12, "bbbbbbb")])

    def test_dependency_history_uses_the_depth_of_the_head_marker(self) -> None:
        """A bracketed hex stays in the clause of its marker."""
        for text, expected in (
            ("Depends on #12 (previous head aaaaaaa, now head (bbbbbbb))", [(12, "bbbbbbb")]),
            ("Depends on #12 (previous head (aaaaaaa), now head (bbbbbbb))", [(12, "bbbbbbb")]),
            ("Depends on #12 (previous head (aaaaaaa), now head bbbbbbb)", [(12, "bbbbbbb")]),
            ("Depends on #12 (previous head (aaaaaaa))", []),
        ):
            with self.subTest(text=text):
                self.assertEqual(base_claims.find_dependency_claims(text), expected)

    def test_dependency_bracketed_historical_lead_yields_no_claims(self) -> None:
        """A bracketed historical lead still yields no dependency claims."""
        text = "Previously stacked on #12 [head aaaaaaa]."
        self.assertEqual(base_claims.find_dependency_claims(text), [])

    def test_dependency_split_lead_claims_only_the_current_depends_on(self) -> None:
        """A later depends-on lead keeps its head without inheriting Earlier lead history."""
        text = "Previously stacked on #12 and now depends on #13 (head bbbbbbb)."
        self.assertEqual(base_claims.find_dependency_claims(text), [(13, "bbbbbbb")])

    def test_dependency_split_historical_and_without_heads_is_quiet(self) -> None:
        """Previously stacked on two members without heads still emits nothing."""
        text = "Previously stacked on #12 and #13."
        self.assertEqual(base_claims.find_dependency_claims(text), [])

    def test_dependency_and_lists_both_numbers_without_heads(self) -> None:
        """Depends on #12 and #13 still records both members with no head claims."""
        text = "Depends on #12 and #13."
        self.assertEqual(base_claims.find_dependency_claims(text), [])
        self.assertEqual(base_claims._dependency_numbers([("body", text)]), [12, 13])

    def test_dependency_hidden_member_inside_annotation_raises(self) -> None:
        """A member number inside another member's annotation fails closed."""
        text = "Depends on #12 (head aaaaaaa, rebased, and #13 head bbbbbbb)."
        with self.assertRaisesRegex(ValueError, r"#13"):
            base_claims.find_dependency_claims(text)

    def test_dependency_see_prose_outside_annotation_lists_both_heads(self) -> None:
        """Closed annotations and see-prose tails keep two explicit member heads."""
        text = (
            "Depends on #12 (head aaaaaaa) and #13 (head bbbbbbb), see #14 and #15 for benchmarks."
        )
        self.assertEqual(
            base_claims.find_dependency_claims(text), [(12, "aaaaaaa"), (13, "bbbbbbb")]
        )

    def test_dependency_bracket_depths_nested_brackets(self) -> None:
        """Bracket depth increases inside nested openers and returns after closes."""
        depths = base_claims._dependency_bracket_depths("a[(b)c]")
        self.assertEqual(depths[3], 2)
        self.assertEqual(depths[len("a[(b)c]")], 0)

    def test_dependency_bracket_depths_unclosed_bracket(self) -> None:
        """An unclosed opener keeps depth past an inner comma through sentence end."""
        text = "open (still, more"
        depths = base_claims._dependency_bracket_depths(text)
        comma = text.index(",")
        self.assertEqual(depths[comma + 1], 1)
        self.assertGreater(depths[len(text)], 0)

    def test_dependency_bracket_depths_stray_close(self) -> None:
        """A stray closer does not drive depth below zero."""
        depths = base_claims._dependency_bracket_depths("x)y")
        self.assertEqual(depths[2], 0)

    def test_dependency_nested_bracket_annotation_rejects_hidden_member(self) -> None:
        """An inner bracket inside an annotation does not shorten hidden-member rejection."""
        text = "Depends on #12 ([notes], and #13 head bbbbbbb)."
        with self.assertRaisesRegex(ValueError, r"#12.*#13"):
            base_claims.find_dependency_claims(text)
        with self.assertRaisesRegex(ValueError, r"#12.*#13"):
            base_claims._dependency_numbers([("body", text)])

    def test_dependency_closed_nested_annotation_stops_at_see_prose(self) -> None:
        """A closed nested annotation keeps its claim while flat hidden prose still fails."""
        boundary = "Depends on #12 (head aaaaaaa [rebased]), see #14 for benchmarks."
        self.assertEqual(base_claims.find_dependency_claims(boundary), [(12, "aaaaaaa")])
        self.assertEqual(base_claims._dependency_numbers([("body", boundary)]), [12])
        with self.assertRaisesRegex(ValueError, r"#12.*#13"):
            base_claims.find_dependency_claims("Depends on #12 (notes, and #13 head bbbbbbb).")

    def test_dependency_truncated_list_joined_by_and_raises(self) -> None:
        """A truncated list joined by and rejects the hidden following member."""
        text = "Depends on #12 ~ head aaaaaaa and #13 (head bbbbbbb)."
        with self.assertRaisesRegex(ValueError, r"#12.*#13"):
            base_claims.find_dependency_claims(text)
        with self.assertRaisesRegex(ValueError, r"#12.*#13"):
            base_claims._dependency_numbers([("body", text)])

    def test_dependency_truncated_list_joined_by_ampersand_raises(self) -> None:
        """A truncated list joined by ampersand rejects the hidden following member."""
        text = "Depends on #12 ~ head aaaaaaa & #13 (head bbbbbbb)."
        with self.assertRaisesRegex(ValueError, r"#12.*#13"):
            base_claims.find_dependency_claims(text)
        with self.assertRaisesRegex(ValueError, r"#12.*#13"):
            base_claims._dependency_numbers([("body", text)])

    def test_dependency_truncated_list_continuation_without_brackets_raises(self) -> None:
        """Truncated continuations across and or ampersand fail without outer brackets."""
        cases = (
            ("Depends on #12 ~ head aaaaaaa and #13.", r"#12.*#13"),
            ("Depends on #12 ~ head aaaaaaa & #13.", r"#12.*#13"),
            ("Depends on #12 (head aaaaaaa), #13: aaaaaaa and #14 (head bbbbbbb).", r"#12.*#14"),
            ("Depends on #12 ~ [notes, see more] and #13 (head bbbbbbb).", r"#12.*#13"),
        )
        for text, pattern in cases:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, pattern):
                base_claims.find_dependency_claims(text)

    def test_dependency_separator_prose_stops_and_valid_and_member(self) -> None:
        """Prose after comma or and stops the list while valid and members claim both."""
        for text in (
            "Depends on #12 (head aaaaaaa), see #14 for benchmarks.",
            "Depends on #12 (head aaaaaaa) and see #14 for benchmarks.",
        ):
            with self.subTest(text=text):
                self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")])
                self.assertEqual(base_claims._dependency_numbers([("body", text)]), [12])
        both = "Depends on #12 (head aaaaaaa) and #13 (head bbbbbbb)."
        self.assertEqual(
            base_claims.find_dependency_claims(both), [(12, "aaaaaaa"), (13, "bbbbbbb")]
        )
        self.assertEqual(base_claims._dependency_numbers([("body", both)]), [12, 13])

    def test_dependency_separated_member_helper(self) -> None:
        """The shared separator helper distinguishes members, prose, brackets and empty tails."""
        for separator in (", ", " and ", " & ", ", and "):
            sample = f"Depends on #12{separator}#13"
            depths = base_claims._dependency_bracket_depths(sample)
            match = base_claims._dependency_separated_member(sample, depths, 14, len(sample))
            self.assertEqual(None if match is None else match.group(1), "13")
        for prose in ("Depends on #12, see #14 and #15", "Depends on #12 and see #14"):
            depths = base_claims._dependency_bracket_depths(prose)
            self.assertIsNone(
                base_claims._dependency_separated_member(prose, depths, 14, len(prose))
            )
        bracketed = "Depends on #12 (notes, and #13"
        depths = base_claims._dependency_bracket_depths(bracketed)
        self.assertIsNone(
            base_claims._dependency_separated_member(bracketed, depths, 14, len(bracketed))
        )
        empty = "Depends on #12"
        depths = base_claims._dependency_bracket_depths(empty)
        self.assertIsNone(
            base_claims._dependency_separated_member(empty, depths, len(empty), len(empty))
        )

    def test_dependency_comma_previously_before_later_lead_is_historical(self) -> None:
        """A comma-separated previously marker before a later lead suppresses its head."""
        text = "Depends on #12 (head aaaaaaa), previously stacked on #13 (head bbbbbbb)."
        self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")])
        self.assertEqual(base_claims._dependency_numbers([("body", text)]), [12])

    def test_dependency_semicolon_previously_before_later_lead_is_historical(self) -> None:
        """A semicolon-separated previously marker before a later lead suppresses its head."""
        text = "Depends on #12 (head aaaaaaa); previously stacked on #13 (head bbbbbbb)."
        self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")])
        self.assertEqual(base_claims._dependency_numbers([("body", text)]), [12])
        self.assertEqual(base_claims._sentence_dependencies(text), [(12, "aaaaaaa")])

    def test_dependency_later_current_lead_keeps_claim_after_first_lead(self) -> None:
        """Later coordinated current leads keep their claims without inheriting first history."""
        both = "Depends on #12 (head aaaaaaa), and now depends on #13 (head bbbbbbb)."
        self.assertEqual(
            base_claims.find_dependency_claims(both), [(12, "aaaaaaa"), (13, "bbbbbbb")]
        )
        self.assertEqual(base_claims._dependency_numbers([("body", both)]), [12, 13])
        split = "Previously stacked on #12 and now depends on #13 (head bbbbbbb)."
        self.assertEqual(base_claims.find_dependency_claims(split), [(13, "bbbbbbb")])
        self.assertEqual(base_claims._dependency_numbers([("body", split)]), [13])

    def test_dependency_list_current_depends_on_two_members_unchanged(self) -> None:
        """Depends on #12 and #13 still lists both numbers without a historical lead."""
        text = "Depends on #12 and #13."
        self.assertEqual(base_claims._dependency_numbers([("body", text)]), [12, 13])

    def test_dependency_cli_historical_lists_need_no_dependency_json(self) -> None:
        """Historical lists pass check mode without any live dependency JSON mappings."""
        for text in ("Previously depends on #12 and #13 (head bbbbbbb)",):
            with self.subTest(text=text):
                body = self.write_fixture("body.md", text)
                rc, err = self.run_cli("--merge-base", MERGE_BASE, str(body))
                self.assertEqual((rc, err), (0, ""))

    def test_dependency_cli_trailing_historical_head_lists_nothing(self) -> None:
        """A trailing historical head leaves no claim, so no dependency JSON is needed."""
        body = self.write_fixture("body.md", "Depends on #12 and #13 (previous head bbbbbbb)")
        self.assertEqual(
            self.run_cli("--merge-base", MERGE_BASE, str(body)),
            (0, ""),
        )
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc, err = self.run_cli("--merge-base", MERGE_BASE, "--list-dependencies", str(body))
        self.assertEqual((rc, err, stdout.getvalue()), (0, "", ""))

    def test_dependency_list_limit_boundary_and_duplicate_members(self) -> None:
        """Exactly the distinct limit and repeated list members remain accepted."""
        limit = base_claims.MAX_DEPENDENCIES
        references = [f"#{number} head aaaaaaa" for number in range(1, limit + 1)]
        text = "Depends on " + ", ".join([*references, "#1"])
        body = self.write_fixture("body.md", text)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc, err = self.run_cli("--merge-base", MERGE_BASE, "--list-dependencies", str(body))
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(stdout.getvalue(), "".join(f"{n}\n" for n in range(1, 9)))

    def test_dependency_list_head_markers_and_parenthesized_hashes(self) -> None:
        """List annotations accept every head marker and parenthesized uppercase hashes."""
        for marker in ("head", "ending at", "ends at", "tip"):
            for span in (f"{marker}: (AAAAAAA)", f"({marker}: (AAAAAAA))"):
                with self.subTest(span=span):
                    self.assertEqual(
                        base_claims.find_dependency_claims(
                            f"Depends on #12 {span}, #13 (head bbbbbbb)"
                        ),
                        [(12, "aaaaaaa"), (13, "bbbbbbb")],
                    )

    def test_dependency_exclamation_sentence_break(self) -> None:
        """An exclamation sentence break prevents associating a later unrelated head."""
        self.assertEqual(
            base_claims.find_dependency_claims("Depends on #12! This PR has head bbbbbbb."), []
        )

    def test_dependency_question_sentence_break(self) -> None:
        """A question sentence break prevents associating a later unrelated head."""
        self.assertEqual(
            base_claims.find_dependency_claims("Depends on #12? This PR has head bbbbbbb."), []
        )

    def test_dependency_head_before_exclamation_break(self) -> None:
        """A head inside the dependency sentence survives a later exclamation break."""
        self.assertEqual(
            base_claims.find_dependency_claims("Depends on #12 (head abcdef1)! Next sentence."),
            [(12, "abcdef1")],
        )

    def test_dependency_current_head_after_previous_clause(self) -> None:
        """A previous head clause does not suppress a current head after a comma."""
        self.assertEqual(
            base_claims.find_dependency_claims(
                "Depends on #12 (previous head aaaaaaa, now head bbbbbbb)"
            ),
            [(12, "bbbbbbb")],
        )

    def test_dependency_current_head_after_old_parenthesis(self) -> None:
        """An old parenthesized head does not suppress a later current head."""
        self.assertEqual(
            base_claims.find_dependency_claims("Depends on #12 (old head aaaaaaa) at head bbbbbbb"),
            [(12, "bbbbbbb")],
        )

    def test_dependency_historical_reference(self) -> None:
        """A historical reference suppresses a head in the same clause."""
        self.assertEqual(
            base_claims.find_dependency_claims("previously stacked on #12 at head abcdef1"), []
        )

    def test_dependency_history_after_reference_before_parenthesis(self) -> None:
        """History after the reference suppresses a head in a later parenthesized clause."""
        self.assertEqual(
            base_claims.find_dependency_claims(
                "Depends on #12 from an earlier series (head abcdef1)"
            ),
            [],
        )

    def test_dependency_current_head_after_previously_clause(self) -> None:
        """Previously in an intermediate head clause does not suppress the current head."""
        self.assertEqual(
            base_claims.find_dependency_claims(
                "Depends on #12, previously at head aaaaaaa, now head bbbbbbb"
            ),
            [(12, "bbbbbbb")],
        )

    def test_dependency_cli_current_head_after_history(self) -> None:
        """The CLI checks the current head after history against the live dependency head."""
        body = self.write_fixture(
            "body.md", "Depends on #12 (previous head aaaaaaa, now head bbbbbbb)."
        )
        for live_head, expected_rc in (("a" * 40, 1), ("b" * 40, 0)):
            with self.subTest(live_head=live_head):
                dependency = self.dependency_json({"head": {"sha": live_head}})
                rc, err = self.run_cli(
                    "--merge-base", MERGE_BASE, "--dependency-json", f"12={dependency}", str(body)
                )
                self.assertEqual(rc, expected_rc)
                if expected_rc:
                    self.assertIn("names head bbbbbbb of #12", err)
                else:
                    self.assertEqual(err, "")

    def test_dependency_reference_and_head_forms(self) -> None:
        """All dependency verbs, reference forms and head markers are recognized."""
        for verb in ("depends on", "stacked on", "on top of", "builds on", "based on"):
            for reference in ("#12", "PR 12", "PR #12", "pull request 12", "pull request #12"):
                for marker in ("head", "ending at", "ends at", "tip"):
                    text = f"{verb.upper()} {reference} {marker}: (ABCDEF1)"
                    with self.subTest(text=text):
                        self.assertEqual(
                            base_claims.find_dependency_claims(text), [(12, "abcdef1")]
                        )

    def test_base_in_code_marks_stays_unread(self) -> None:
        """Keep base reading unchanged: a base in code marks often describes another pull."""
        self.assertEqual(base_claims.find_base_claims("master_form with base `aaaaaaa`"), [])

    def test_dependency_head_inside_markdown_marks(self) -> None:
        """Read a head and a reference through code, bold and link marks."""
        for text in (
            "Depends on #12 (head `aaaaaaa`)",
            "Depends on #12 (head **aaaaaaa**)",
            "Depends on #12 (**head** `aaaaaaa`)",
            "Depends on #12: the dependency series ends at `aaaaaaa`.",
            "Depends on `#12` (head aaaaaaa)",
            "**Depends on** #12 (head aaaaaaa)",
            "**Depends on:** #12 (head aaaaaaa)",
            "Depends on [#12](https://example.org/pulls/12) (head aaaaaaa)",
            "Depends on [pull request #12](https://example.org/pulls/12) (head aaaaaaa)",
            'Depends on [#12](https://example.org/pulls/12 "title") (head aaaaaaa)',
            "Depends on [#12][dep] (head aaaaaaa)",
            "__Depends on__ #12 (head aaaaaaa)",
            "Depends on __#12__ (head __aaaaaaa__)",
            "Depends on #12 (__head__ aaaaaaa)",
        ):
            with self.subTest(text=text):
                self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")])

    def test_dependency_list_pairs_marked_heads(self) -> None:
        """Give each list member its own head when the heads stand in code marks."""
        text = "Depends on #11 (head `aaaaaaa`) and #12 (head **bbbbbbb**)."
        self.assertEqual(
            base_claims.find_dependency_claims(text), [(11, "aaaaaaa"), (12, "bbbbbbb")]
        )

    def test_dependency_head_words_and_lead_words(self) -> None:
        """Read the common words between a marker and its head, and before a reference."""
        for text in (
            "Depends on #12 (head commit aaaaaaa)",
            "Depends on #12 (head sha aaaaaaa)",
            "Depends on #12 (head is aaaaaaa)",
            "Depends on #12 (head is now aaaaaaa)",
            "Depends on #12 (head = aaaaaaa)",
            "Depends on #12 (at aaaaaaa)",
            "Depends on #12 [at aaaaaaa]",
            "Depends on #12 {at aaaaaaa}",
            "Stacked on #12 (heads aaaaaaa)",
            "Depends on #12, currently at aaaaaaa",
            "Depends on: #12 (head aaaaaaa)",
            "Depends on the #12 series (head aaaaaaa)",
            "Depends on upstream #12 (head aaaaaaa)",
        ):
            with self.subTest(text=text):
                self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")])
        plural = "Stacked on PRs #11 (head aaaaaaa) and #12 (head bbbbbbb)"
        self.assertEqual(
            base_claims.find_dependency_claims(plural), [(11, "aaaaaaa"), (12, "bbbbbbb")]
        )

    def test_dependency_forms_that_are_not_read(self) -> None:
        """Leave another repository, a plain `at` and a head on the next line unread."""
        for text in (
            "Depends on FFmpeg/FFmpeg#12 (head aaaaaaa)",
            "Depends on #12, tested at aaaaaaa",
            "Depends on #12\n(head aaaaaaa)",
            "Depends on #12 (ahead aaaaaaa)",
        ):
            with self.subTest(text=text):
                self.assertEqual(base_claims.find_dependency_claims(text), [])

    def test_history_word_about_something_else_keeps_the_head(self) -> None:
        """A history word counts only when it belongs to the dependency or to the head."""
        for text in (
            "This replaces the old approach and depends on #12 (head aaaaaaa).",
            "It is no longer based on the previous design but depends on #12 (head aaaaaaa).",
            "Depends on #12 which replaces the old filter (head aaaaaaa).",
            "Depends on #12 [note](head aaaaaaa).",
        ):
            with self.subTest(text=text):
                self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")])
        text = "The old one landed and this depends on #11 (head aaaaaaa) and #12 (head bbbbbbb)."
        self.assertEqual(
            base_claims.find_dependency_claims(text), [(11, "aaaaaaa"), (12, "bbbbbbb")]
        )

    def test_shared_heads_of_a_list_are_refused(self) -> None:
        """Heads that follow a whole list cannot be paired with its members."""
        with self.assertRaisesRegex(ValueError, "ambiguous dependency heads for #11, #12"):
            base_claims.find_dependency_claims(
                "Depends on #11 and #12 (heads aaaaaaa and bbbbbbb)."
            )

    def test_dependency_history_word_inside_marks(self) -> None:
        """Skip a head whose history word stands in bold marks."""
        text = "Depends on #12 (**previous** head `aaaaaaa`, now head `bbbbbbb`)"
        self.assertEqual(base_claims.find_dependency_claims(text), [(12, "bbbbbbb")])

    def test_dependency_cli_stale_head_in_code_marks(self) -> None:
        """Exit 1 for a stale dependency head written in code marks."""
        body = self.write_fixture("body.md", "Depends on #12 (head `bbbbbbb`)")
        dependency = self.dependency_json()
        rc, err = self.run_cli(
            "--merge-base", MERGE_BASE, "--dependency-json", f"12={dependency}", str(body)
        )
        self.assertEqual(rc, 1)
        self.assertIn("names head bbbbbbb of #12", err)

    def test_dependency_exclusions(self) -> None:
        """Sentence boundaries, missing markers, fences, quotes and history exclude claims."""
        cases = (
            "Depends on #12. Head abcdef1",
            "Depends on #12; head abcdef1",
            "Depends on #12\nhead abcdef1",
            "Depends on #12 at abcdef1",
            "```text\nDepends on #12 head abcdef1\n```",
            "~~~\nDepends on #12 head abcdef1\n~~~",
            "> Depends on #12 head abcdef1",
            "previously stacked on #12 at head abcdef1",
            "Previous dependency: stacked on #12 (head abcdef1)",
            "depends on #12 at old head abcdef1",
            "depends on #12345678 head abcdef1",
            "depends on #0 head abcdef1",
            "depends on #12 head abcdef",
            "depends on #12 head " + "a" * 41,
        )
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(base_claims.find_dependency_claims(text), [])

    def test_dependency_and_base_extraction_share_filtering(self) -> None:
        """Both claim kinds share fence tracking without changing base extraction."""
        text = (
            "````text\n```\nDepends on #1 head aaaaaaa; base aaaaaaa\n````\n"
            "> Depends on #2 head bbbbbbb; base bbbbbbb\n"
            "Depends on #12 head abcdef1; base ccccccc\n"
            "Previous base aaaaaaa, now base ddddddd\n"
        )
        self.assertEqual(base_claims.find_dependency_claims(text), [(12, "abcdef1")])
        self.assertEqual(base_claims.find_base_claims(text), ["ccccccc", "ddddddd"])

    def dependency_json(self, payload: object | None = None) -> Path:
        """Write a dependency pull fixture with a full head unless overridden."""
        return self.write_fixture(
            "dependency.json",
            json.dumps({"head": {"sha": "a" * 40}} if payload is None else payload),
        )

    def test_dependency_cli_stale_head(self) -> None:
        """A stale dependency prefix reports both claimed and live heads with exit one."""
        body = self.write_fixture("body.md", "Depends on #12 head bbbbbbb")
        dependency = self.dependency_json()
        rc, err = self.run_cli(
            "--merge-base", MERGE_BASE, "--dependency-json", f"12={dependency}", str(body)
        )
        self.assertEqual(rc, 1)
        self.assertEqual(
            err, f"{body}: names head bbbbbbb of #12, the live head of #12 is {'a' * 40}\n"
        )

    def test_dependency_cli_current_prefix(self) -> None:
        """A dependency prefix matches a full uppercase live head with exit zero."""
        body = self.write_fixture("body.md", "stacked on pull request #12 (head AAAAAAA)")
        dependency = self.dependency_json({"head": {"sha": "A" * 40}})
        rc, err = self.run_cli(
            "--merge-base", MERGE_BASE, "--dependency-json", f"12={dependency}", str(body)
        )
        self.assertEqual((rc, err), (0, ""))

    def test_dependency_cli_missing_pull(self) -> None:
        """A dependency claim without supplied pull JSON fails closed and names its PR."""
        body = self.write_fixture("body.md", "Depends on #12 head aaaaaaa")
        rc, err = self.run_cli("--merge-base", MERGE_BASE, str(body))
        self.assertEqual(rc, 2)
        self.assertIn("#12", err)

    def test_dependency_cli_missing_json_file_names_path(self) -> None:
        """A supplied dependency JSON path that does not exist returns two with its path."""
        body = self.write_fixture("body.md", "Depends on #12 head aaaaaaa")
        missing = self.tmp / "missing-dependency.json"
        rc, err = self.run_cli(
            "--merge-base", MERGE_BASE, "--dependency-json", f"12={missing}", str(body)
        )
        self.assertEqual(rc, 2)
        self.assertIn(str(missing), err)

    def test_dependency_cli_json_directory_names_path(self) -> None:
        """A directory supplied as dependency JSON returns two and identifies the path."""
        body = self.write_fixture("body.md", "Depends on #12 head aaaaaaa")
        rc, err = self.run_cli(
            "--merge-base", MERGE_BASE, "--dependency-json", f"12={self.tmp}", str(body)
        )
        self.assertEqual(rc, 2)
        self.assertIn(str(self.tmp), err)

    def test_dependency_cli_malformed_option(self) -> None:
        """Malformed dependency mappings and stdin paths return input errors."""
        for value in ("12", "x=file", "0=file", "-1=file", "12345678=file", "12=", "12=-"):
            with self.subTest(value=value):
                rc, err = self.run_cli("--merge-base", MERGE_BASE, f"--dependency-json={value}")
                self.assertEqual(rc, 2)
                self.assertIn("N=PATH", err)
        with self.subTest(separated="x=file"):
            rc, err = self.run_cli("--merge-base", MERGE_BASE, "--dependency-json", "x=file")
            self.assertEqual(rc, 2)
            self.assertIn("N=PATH", err)

    def test_dependency_cli_repeated_number(self) -> None:
        """Repeated dependency PR options are rejected even for the same file."""
        dependency = self.dependency_json()
        rc, err = self.run_cli(
            "--merge-base",
            MERGE_BASE,
            "--dependency-json",
            f"12={dependency}",
            "--dependency-json",
            f"012={dependency}",
        )
        self.assertEqual(rc, 2)
        self.assertIn("repeated", err)
        self.assertIn("#12", err)

    def test_dependency_cli_bad_head(self) -> None:
        """Missing, nonstring, short and nonhex dependency heads fail closed."""
        payloads = [{}, {"head": []}, {"head": {}}] + [
            {"head": {"sha": value}} for value in (None, 123, "a" * 7, "g" * 40, "a" * 41)
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                dependency = self.dependency_json(payload)
                rc, err = self.run_cli(
                    "--merge-base", MERGE_BASE, "--dependency-json", f"12={dependency}"
                )
                self.assertEqual(rc, 2)
                self.assertIn("#12", err)

    def test_dependency_cli_non_object_json(self) -> None:
        """A dependency pull JSON array is an input error even without claims."""
        dependency = self.dependency_json([])
        rc, err = self.run_cli("--merge-base", MERGE_BASE, "--dependency-json", f"12={dependency}")
        self.assertEqual(rc, 2)
        self.assertIn("object", err)

    def test_dependency_cli_list_sorted_unique(self) -> None:
        """Dependency listing merges live and file bodies in sorted unique order."""
        body = self.write_fixture(
            "body.md", "Depends on #12 head aaaaaaa\nBuilds on PR 2 tip bbbbbbb"
        )
        pull = self.write_fixture(
            "pull.json",
            json.dumps(
                {
                    "head": {"sha": "d" * 40},
                    "body": "Based on #3 ends at ccccccc\nDepends on #12 head aaaaaaa",
                }
            ),
        )
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc, err = self.run_cli(
                "--pull-json",
                str(pull),
                "--head",
                "d" * 40,
                "--live-body",
                "--list-dependencies",
                str(body),
            )
        self.assertEqual((rc, err, stdout.getvalue()), (0, "", "2\n3\n12\n"))

    def test_dependency_cli_list_head_mismatch(self) -> None:
        """Dependency listing still refuses a mismatched tested pull head."""
        pull = self.write_fixture("pull.json", json.dumps({"head": {"sha": "d" * 40}}))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc, err = self.run_cli(
                "--pull-json", str(pull), "--head", "a" * 40, "--list-dependencies"
            )
        self.assertEqual(rc, 3)
        self.assertIn("pull head", err)
        self.assertEqual(stdout.getvalue(), "")

    def test_dependency_cli_list_input_error(self) -> None:
        """Dependency listing validates live body input before emitting numbers."""
        pull = self.write_fixture("pull.json", json.dumps({"body": []}))
        rc, err = self.run_cli("--pull-json", str(pull), "--live-body", "--list-dependencies")
        self.assertEqual(rc, 2)
        self.assertIn("string body", err)

    def test_dependency_cli_combined_stale_claims(self) -> None:
        """One validation reports stale base and dependency claims together."""
        body = self.write_fixture("body.md", "Base bbbbbbb; depends on #12 head ddddddd")
        dependency = self.dependency_json()
        rc, err = self.run_cli(
            "--merge-base",
            MERGE_BASE,
            "--label",
            "body",
            "--dependency-json",
            f"12={dependency}",
            str(body),
        )
        self.assertEqual(rc, 1)
        self.assertIn(f"body: names base bbbbbbb, the live merge base is {MERGE_BASE}\n", err)
        self.assertIn(f"body: names head ddddddd of #12, the live head of #12 is {'a' * 40}\n", err)

    def test_dependency_cli_distinct_limit(self) -> None:
        """Nine distinct dependency claims exceed the bound during checking and listing."""
        body = self.write_fixture(
            "body.md", "\n".join(f"Depends on #{number} head aaaaaaa" for number in range(1, 10))
        )
        for flags in ((), ("--list-dependencies",)):
            with self.subTest(flags=flags):
                rc, err = self.run_cli("--merge-base", MERGE_BASE, *flags, str(body))
                self.assertEqual(rc, 2)
                self.assertIn("8", err)

    def test_dependency_cli_option_limit(self) -> None:
        """Nine dependency JSON options exceed the shared bound."""
        dependency = self.dependency_json()
        options = [
            arg
            for number in range(1, 10)
            for arg in ("--dependency-json", f"{number}={dependency}")
        ]
        rc, err = self.run_cli("--merge-base", MERGE_BASE, *options)
        self.assertEqual(rc, 2)
        self.assertIn("8", err)

    def test_dependency_cli_limit_boundary(self) -> None:
        """Exactly eight dependency options and claims are accepted."""
        dependency = self.dependency_json()
        body = self.write_fixture(
            "body.md", "\n".join(f"Depends on #{number} head aaaaaaa" for number in range(1, 9))
        )
        options = [
            arg for number in range(1, 9) for arg in ("--dependency-json", f"{number}={dependency}")
        ]
        rc, err = self.run_cli("--merge-base", MERGE_BASE, *options, str(body))
        self.assertEqual((rc, err), (0, ""))

    def test_dependency_allowlist_cases(self) -> None:
        """Allow-listed continuations pass while unlisted joiners, gaps and breaks fail closed."""
        for label, want, sentence in DEPENDENCY_ALLOWLIST_CASES:
            with self.subTest(case=label):
                if want is None:
                    with self.assertRaises(ValueError) as caught:
                        base_claims.find_dependency_claims(sentence)
                    message = str(caught.exception)
                    self.assertTrue(message.startswith("ambiguous dependency"), message)
                    for match in base_claims.DEPENDENCY_MEMBER.finditer(sentence):
                        self.assertIn(f"#{match.group(1)}", message)
                    continue
                try:
                    actual = base_claims.find_dependency_claims(sentence)
                except ValueError as error:
                    self.fail(f"unexpected ValueError: {error}")
                else:
                    self.assertEqual(actual, want)

    def test_dependency_allowlist_cli_and_chains(self) -> None:
        """Comma chains in see/unrelated prose pass while CLI modes reject unlisted shapes."""
        self.assertEqual(
            base_claims.find_dependency_claims(
                "Depends on #12 (head aaaaaaa), see #14, #15, and PR 16 & #17 for benchmarks."
            ),
            [(12, "aaaaaaa")],
        )
        self.assertEqual(
            base_claims.find_dependency_claims(
                "Depends on #12 (head aaaaaaa), now depends on #13 (head bbbbbbb)."
            ),
            [(12, "aaaaaaa"), (13, "bbbbbbb")],
        )
        hist_body = self.write_fixture(
            "hist.md", "Previously stacked on #12 ~ head aaaaaaa, #13 (head bbbbbbb)."
        )
        self.assertEqual(self.run_cli("--merge-base", MERGE_BASE, str(hist_body)), (0, ""))
        dependency = self.dependency_json()
        for sample in (
            "Depends on #12 (head aaaaaaa) or #13 (head bbbbbbb).",
            "Depends on #12 (head aaaaaaa), formerly stacked on #13 (head bbbbbbb).",
            "Depends on #12 (head aaaaaaa; see #13).",
        ):
            body = self.write_fixture("body.md", sample)
            for flags in ((), ("--list-dependencies",)):
                with self.subTest(sample=sample, flags=flags):
                    rc, err = self.run_cli(
                        "--merge-base",
                        MERGE_BASE,
                        "--dependency-json",
                        f"12={dependency}",
                        *flags,
                        str(body),
                    )
                    self.assertEqual(rc, 2)
                    self.assertIn("ambiguous dependency", err)
                    self.assertIn("#12", err)
                    self.assertIn("#13", err)

    def assert_ambiguous_dependency_refusal(self, sentence: str) -> None:
        """Assert a refusal starts with ambiguous dependency and names each member once."""
        with self.assertRaises(ValueError) as caught:
            base_claims.find_dependency_claims(sentence)
        message = str(caught.exception)
        self.assertTrue(message.startswith("ambiguous dependency"), message)
        for match in base_claims.DEPENDENCY_MEMBER.finditer(sentence):
            self.assertIn(f"#{match.group(1)}", message)
        listed = re.findall(r"#([0-9]{1,7})\b", message)
        self.assertEqual(len(listed), len(set(listed)), message)

    def test_dependency_attribution_cases(self) -> None:
        """Repeat references, brace annotations and head attribution match table cases."""
        for label, want, sentence in DEPENDENCY_ATTRIBUTION_CASES:
            with self.subTest(case=label):
                if want is None:
                    self.assert_ambiguous_dependency_refusal(sentence)
                    continue
                try:
                    actual = base_claims.find_dependency_claims(sentence)
                except ValueError as error:
                    self.fail(f"unexpected ValueError: {error}")
                else:
                    self.assertEqual(actual, want)

    def test_dependency_allowlist_refusal_numbers_are_unique(self) -> None:
        """Every allow-list refusal names each member reference number at most once."""
        for label, want, sentence in DEPENDENCY_ALLOWLIST_CASES:
            if want is not None:
                continue
            with self.subTest(case=label):
                with self.assertRaises(ValueError) as caught:
                    base_claims.find_dependency_claims(sentence)
                message = str(caught.exception)
                listed = re.findall(r"#([0-9]{1,7})\b", message)
                self.assertEqual(len(listed), len(set(listed)), message)

    def assert_scope_refusal_message(self, message: str, sentence: str) -> None:
        """Verify an ambiguity error starts correctly and lists each member once."""
        self.assertTrue(message.startswith("ambiguous dependency"), message)
        for match in base_claims.DEPENDENCY_MEMBER.finditer(sentence):
            self.assertIn(f"#{match.group(1)}", message)
        listed = re.findall(r"#([0-9]{1,7})\b", message)
        self.assertEqual(len(listed), len(set(listed)), message)

    def assert_scope_non_ok_case(self, outcome: str, sentence: str) -> None:
        """Verify find_dependency_claims and _dependency_numbers fail with outcome."""
        limit = f"more than {base_claims.MAX_DEPENDENCIES} dependency PRs with a named head"
        with self.assertRaises(ValueError) as claims_err:
            base_claims.find_dependency_claims(sentence)
        with self.assertRaises(ValueError) as numbers_err:
            base_claims._dependency_numbers([("body", sentence)])
        for caught in (claims_err, numbers_err):
            message = str(caught.exception)
            if outcome == "limit":
                self.assertEqual(message, limit)
            else:
                self.assertEqual(outcome, "refuse")
                self.assert_scope_refusal_message(message, sentence)

    def assert_scope_ok_case(
        self,
        claims: list[tuple[int, str]] | None,
        numbers: list[int] | None,
        sentence: str,
    ) -> None:
        """Verify find_dependency_claims and _dependency_numbers match expected lists."""
        try:
            actual_claims = base_claims.find_dependency_claims(sentence)
            actual_numbers = base_claims._dependency_numbers([("body", sentence)])
        except ValueError as error:
            self.fail(f"unexpected ValueError: {error}")
        else:
            self.assertEqual(actual_claims, claims)
            self.assertEqual(actual_numbers, numbers)

    def test_scope_ok_case_reports_unexpected_value_error(self) -> None:
        """The ok-case helper turns a ValueError into a test failure with its prefix."""
        row = next(item for item in DEPENDENCY_SCOPE_CASES if item[0] == "b-refuse-hidden")
        with self.assertRaises(AssertionError) as caught:
            self.assert_scope_ok_case(None, None, row[4])
        message = str(caught.exception)
        self.assertTrue(message.startswith("unexpected ValueError: ambiguous dependency"), message)

    def test_dependency_scope_cases(self) -> None:
        """Typed brackets, member-local history, lead windows and separators match table."""
        for label, outcome, claims, numbers, sentence in DEPENDENCY_SCOPE_CASES:
            with self.subTest(case=label):
                if outcome != "ok":
                    self.assert_scope_non_ok_case(outcome, sentence)
                    continue
                self.assert_scope_ok_case(claims, numbers, sentence)

    def assert_link_case(
        self, text: str, refused: str | None, html_url: object, listed: str = "12\n"
    ) -> None:
        """Check one linked claim in both CLI modes: its refusal text, or the numbers it lists."""
        body = self.write_fixture("body.md", text)
        pull = self.write_fixture(
            "pull.json", json.dumps({"merge_base": MERGE_BASE, "html_url": html_url})
        )
        dependency = self.dependency_json({"head": {"sha": "a" * 40}})
        for mode in (["--list-dependencies"], ["--dependency-json", f"12={dependency}"]):
            with self.subTest(text=text, mode=mode[0]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    rc, err = self.run_cli("--pull-json", str(pull), *mode, str(body))
                if refused is None:
                    self.assertEqual((rc, err), (0, ""))
                    if mode == ["--list-dependencies"]:
                        self.assertEqual(out.getvalue(), listed)
                else:
                    self.assertEqual(rc, 2, err)
                    self.assertIn(refused, err)

    def test_dependency_link_to_another_pull_is_refused(self) -> None:
        """A claim whose link opens another pull than its number is refused, not guessed."""
        repo = "https://code.ffmpeg.org/FFmpeg/FFmpeg"
        for text in (
            f"Depends on [#12]({repo}/pulls/34) (head aaaaaaa)",
            f"Depends on [**#12**]({repo}/pulls/34) (head aaaaaaa)",
            f"Depends on [pull request #12]({repo}/pulls/34/files) (head aaaaaaa)",
            f"Depends on PR [12]({repo}/pulls/34) (head aaaaaaa)",
            "Depends on [#12](../pulls/34) (head aaaaaaa)",
            "Depends on PR __[12](../pulls/34)__ (head aaaaaaa)",
            "Depends on #[12](../pulls/34) (head aaaaaaa)",
            "Depends on #12 (head aaaaaaa). Depends on [#12](../pulls/34) (head aaaaaaa).",
            "[Depends on #12 (head aaaaaaa)](../pulls/34)",
            "[Depends on #12 (head aaaaaaa)\nand more](../pulls/34)",
            "> [text\nDepends on #12 (head aaaaaaa)](../pulls/34)",
            "[Depends on #12 (head aaaaaaa)\n2. more](../pulls/34)",
        ):
            self.assert_link_case(text, "links to #34", f"{repo}/pulls/1")

    def test_dependency_link_is_judged_by_its_rendered_target(self) -> None:
        """Every way to write a link is judged by the address that a renderer opens."""
        claim = "Depends on [#12]({}) (head aaaaaaa)"
        wrong = [
            claim.format(target)
            for target in (
                "../pulls\\/34",
                "../pulls&#47;34",
                "../pulls&sol;34",
                "../pulls/&#51;4",
                "../&#112;ulls/34",
                "\n../pulls/34",
                "../pulls/34 'title'",
                "../pulls/34 (title)",
            )
        ]
        wrong += [
            "Depends on [#12][dep] (head aaaaaaa)\n\n[dep]: ../pulls/34",
            "Depends on [#12][dep] (head aaaaaaa)\n\n> [dep]: ../pulls/34",
            "Depends on [#12][dep] (head aaaaaaa)\n\n[de*p]: ../pulls/12\n[dep]: ../pulls/34",
            "Depends on [#12][de\np] (head aaaaaaa)\n\n> [de\n> p]: ../pulls/34",
            "Depends on [#12][] (head aaaaaaa)\n\n[#12]: <../pulls/34>",
            "Depends on [#12] (head aaaaaaa)\n\n[#12]: ../pulls/34\n[#12]: ../pulls/12",
            "[Depends on #12 (head aaaaaaa) [x]](../pulls/34)",
            "[][Depends on #12 (head aaaaaaa)](../pulls/34)",
            "[Depends on #12 (head aaaaaaa) \\[x](../pulls/34)",
            "[Depends on #12 (head aaaaaaa) `[` x](../pulls/34)",
            "[Depends on #12 (head aaaaaaa) `](../pulls/12)` x](../pulls/34)",
            "[Depends on ![#12](../pulls/12) (head aaaaaaa)](../pulls/34)",
            "[Depends on #12 (head aaaaaaa) [x]][dep]\n\n[dep]: ../pulls/34",
            "| a | b |\n|---|---|\n| Depends on [#12](../pulls/34) | head aaaaaaa |",
        ]
        for text in wrong:
            self.assert_link_case(text, "links to #34", None)
        right = [claim.format(t) for t in ("<../pulls/12>", " ../pulls/12 ", '../pulls/12 "title"')]
        right += [
            claim.format("../pulls/1&#50;"),
            "Depends on [#12][dep] (head aaaaaaa)\n\n[de*p]: ../pulls/34\n[dep]: ../pulls/12",
            "Depends on [#12][dep] (head aaaaaaa)\n\n[dep]: ../pulls/12",
            "Depends on [#12][dep] (head aaaaaaa)\n\n[#12]: ../pulls/34",
            "Depends on [#12][dep] (head aaaaaaa)\n\n> [dep]:\n> ../pulls/12",
        ]
        for text in right:
            self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")])
            self.assert_link_case(text, None, None)

    def test_dependency_link_to_no_plain_pull_address_is_refused(self) -> None:
        """An address that is not plainly the named pull is refused with the form to write."""
        texts = [
            f"Depends on [#12]({target}) (head aaaaaaa)"
            for target in (
                "../pulls/12/../34",
                "pulls/12",
                "../../pulls/12",
                "../pulls/12/pulls/34",
                "../%70ulls/34",
                "../pulls/%334",
                "../pulls//34",
                "../pulls/1*2",
                "../pulls/12__",
                "https://example.org/blog",
                "a(b(c))",
                "",
            )
        ]
        texts += [
            '<a href="../pulls/34">\n\nDepends on #12 (head aaaaaaa)\n\n</a>',
            '<a href="../pulls/34">\n\n    </a>\n    Depends on #12 (head aaaaaaa)',
            'x <a href="../pulls/34">y\nDepends on #12 (head aaaaaaa)\n</a>',
            '<title><!--</title>\n<a href="../pulls/34">x\n\nDepends on #12 (head aaaaaaa)',
            'x <a href="../pulls/34"/>\nDepends on #12 (head aaaaaaa)',
            '<title><a href="../pulls/34"></title>\n\nDepends on #12 (head aaaaaaa)',
            '<p>\n<plaintext><a href="../pulls/34">\n\nDepends on #12 (head aaaaaaa)',
            'x <![CDATA[ ><a href="../pulls/34"> ]]>\ndepends on #12 (head aaaaaaa)',
            '<![CDATA[ ><a href="../pulls/34"> ]]>\n\nDepends on #12 (head aaaaaaa)',
            '<p>\n<a href="../pulls/34"\n\nDepends on #12 (head aaaaaaa)',
            'x <a href="../pulls/34">\n\n    </a>\n\nDepends on #12 (head aaaaaaa)',
            "Depends on [#12](../pulls/12) (head aaaaaaa) and [#13][d] (head bbbbbbb)\n\n[d]: x",
        ]
        for text in texts:
            self.assertTrue(base_claims.find_dependency_claims(text), text)
            self.assert_link_case(text, "write its link as [#1", None)

    def test_text_that_only_looks_like_a_link_is_read(self) -> None:
        """Code, named anchors and a target cut off by emphasis are no links."""
        for text in (
            "See [`s->priv_data`](x). Depends on #12 (head aaaaaaa). Also [`a->b`](y).",
            "Handles `tab[idx[i]]`; depends on #12 (head aaaaaaa); adds `tab[idx[j]]`.",
            "Depends on `#12` (head `aaaaaaa`), see `[a](../pulls/34)`",
            '    <a href="../pulls/34">\n\nDepends on #12 (head aaaaaaa)',
            "a <a then depends on #12 (head aaaaaaa)",
            "<https://example.org> ![<x@example.org>](y) Depends on #12 (head aaaaaaa)",
            "&#xD800;\n\nDepends on #12 (head aaaaaaa)",
            "![Depends on #12 (head `aaaaaaa`)](x.png)",
            "![![Depends on [#12](../pulls/34)](y) (head **aaaaaaa**)](x.png)",
            "![<a href=y>](x.png) Depends on #12 (head aaaaaaa)",
        ):
            self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")], text)
            self.assert_link_case(text, None, None)
        text = "Depends on [#12]*(../pulls/12)* (head aaaaaaa)\n\n[#12]: ../pulls/34"
        self.assert_link_case(text, "ambiguous dependency heads", None)

    def test_quoted_lines_are_skipped_and_a_line_below_is_read(self) -> None:
        """A quote is not read, but a line without the quote sign right below it is."""
        quote = "> Depends on #2 (head bbbbbbb)\n"
        for text, claims in (
            (quote, []),
            (quote + "Depends on #12 (head aaaaaaa)", [(12, "aaaaaaa")]),
            ("> x\rDepends on #12 (head aaaaaaa)", [(12, "aaaaaaa")]),
            ("> - x\n>   depends on #2 (head bbbbbbb)", []),
            ("> | a |\n> |---|\n> | Depends on #2 (head bbbbbbb) |", []),
            ("> # Depends on #2 (head bbbbbbb)", []),
            ("- > Depends on #2 (head bbbbbbb)\n  > x", []),
            (quote + "> `a\n> b`\nDepends on #12 (head aaaaaaa)", [(12, "aaaaaaa")]),
            (quote + "> [a](b\n> 'c')\nDepends on #12 (head aaaaaaa)", [(12, "aaaaaaa")]),
            (quote + "> ![`a\n> b`\n> c](d)\nDepends on #12 (head aaaaaaa)", [(12, "aaaaaaa")]),
            (quote + "> <i\n> b>\nDepends on #12 (head aaaaaaa)", [(12, "aaaaaaa")]),
            (
                "> Depends on #2 (head bbbbbbb) `a\nb` depends on #12 (head aaaaaaa)",
                [(12, "aaaaaaa")],
            ),
            ("> `a\nDepends on #12 (head aaaaaaa)`", [(12, "aaaaaaa")]),
            ("> `Depends on #2 (head bbbbbbb)\nx`", []),
            ("> ``Depends on #2 (head bbbbbbb)\n`x` ``", []),
            ("> x <!-- Depends on #2 (head bbbbbbb)\nx -->", []),
            ("> \xa0\n> <https://a.b>\nDepends on #12 (head aaaaaaa)", [(12, "aaaaaaa")]),
            ("> a&#10;b\nDepends on #12 (head aaaaaaa)\n> x", [(12, "aaaaaaa")]),
            ("- x\n\n      Depends on #12 (head aaaaaaa)", [(12, "aaaaaaa")]),
            ("<!-- x\nDepends on #12 (head aaaaaaa)\n-->", [(12, "aaaaaaa")]),
            ("Depends on #12&#10;(head aaaaaaa)", [(12, "aaaaaaa")]),
        ):
            self.assertEqual(base_claims.find_dependency_claims(text), claims, text)

    def test_link_on_a_part_of_the_number_is_judged(self) -> None:
        """Each digit of a claimed number counts, not only the first one."""
        for shown in ("#1[2](../pulls/34)", "[#1](../pulls/12)[2](../pulls/34)"):
            self.assert_link_case(f"Depends on {shown} (head aaaaaaa)", "#12 links to #34", None)
        self.assert_link_case("Depends on #1[2](../pulls/12) (head aaaaaaa)", None, None)

    def test_link_tags_named_in_an_html_block_do_not_refuse_a_later_claim(self) -> None:
        """A tag without an address, or one that is closed again, links nothing below it."""
        for code in ("<a>", "</a>", "Vec<A, 4>", '<a href="x">y</a>', "<a data-href=x>"):
            text = f"<details>\n<summary>x</summary>\nThe `{code}` text.\n</details>\n\n"
            self.assert_link_case(text + "Depends on #12 (head aaaaaaa)", None, None)

    def test_marks_next_to_a_space_do_not_hide_a_claim(self) -> None:
        """A mark that Markdown shows as text stays out of the claim."""
        for text in (
            "Depends on * #12 (head aaaaaaa)",
            "Depends on #12 (head *aaaaaaa)",
            "Depends on #12 (head `aaaaaaa)",
            "Depends on ` #12 (head aaaaaaa)",
        ):
            self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")], text)

    def test_claim_with_a_raw_tag_is_refused(self) -> None:
        """A tag or comment anywhere in the line of a claim is refused, whatever it shows."""
        texts = [
            f"Depends on {left}#1{inner}2{right} (head aaaaaaa)"
            for tag in ("b", "br", "code", "span", "svg", "title", "script", "x-y", "a name=x")
            for left, inner, right in (
                (f"<{tag}>", "", f"</{tag.split()[0]}>"),
                ("", f"<{tag}></{tag.split()[0]}>", ""),
                ("[", f"<{tag}>", "](../pulls/34)"),
                ("[", f"<{tag}>", "]"),
            )
        ]
        texts += [
            "Depends on [#<!-- x\ny -->12](../pulls/34) (head aaaaaaa)",
            "Depends on [#12<!---->] (head aaaaaaa)",
            "Depends on #12 (head aaaa<!---->aaa)",
            "Depends on #12 (head aaaaaaa) <!-- x -->",
            "De<b>pends on #12 (head aaaaaaa)",
            "Depends on PR [<b>12</b>] (head aaaaaaa)",
            "<b>Depends</b> on #<title>x</title>12 (head aaaaaaa)",
            "Depends on #12 (head aaaa<x-y>x<i>x</i><img><q>x</q>x</x-y>aaa)",
            "<b>Depends</b> on <x-y>#12</x-y> (head aaaaaaa)",
            "Depends on #[<b>12</b>] (head aaaaaaa)",
            "x<br>De<b></b>pends on #12 (head aaaaaaa)",
            "Depends<br>on #12 (head aaaaaaa)",
            "On<br>to<b></b>p of #12 (head aaaaaaa)",
            "<b>x</b> Stacked on PR<b> 12 (head aaaaaaa)",
            "Builds on pull<br>request 12 (head aaaaaaa)",
            "| <b>x</b> | Based on #12 (head aaaaaaa) |\n|---|---|",
            "    Depends on <b>#12</b> (head aaaaaaa)",
            'Depends on <A\nhref="../pulls/34">#12</A> (head aaaaaaa)',
        ]
        for text in texts:
            self.assert_link_case(text, "write the dependency without raw HTML", None)

    def test_claim_in_an_html_block_is_refused(self) -> None:
        """The text of a block is read as a browser shows it, also over its lines."""
        link = '<a href="../pulls/34">'
        for block in (
            "<p>Depends on #12 (head aaaaaaa)</p>",
            "<details>\nDepends on [#12](../pulls/34) (head aaaaaaa)\n</details>",
            f"<p>\n{link}Depends on <a@b.c>#12</a> (head aaaaaaa)\n</p>",
            "<p>\nDepends on <span a=b=c>#12</span> (head aaaaaaa)\n</p>",
            "<p>\nDepends on #1<b x=y=z></b>2 (head aaaa<a@b.c>aaa)\n</p>",
            f"<title>\n{link}Depends on #12 (head aaaaaaa)</a>\n</title>",
            "<p><plaintext>Depends on #12 (head aaa<b></b><!---->aaaa)",
            "<p>Depends on #12 (head aaa<style>x</style>aaaa)</p>",
            "<title>Depends</title>\n<p>on #12 (head aaaaaaa)</p>",
            "<title>Depends on #12 <!--</title> --> (head aaaaaaa)",
            "<p>\nDepends on &#35;12\n(head&#32;aaaaaaa)\n</p>",
            "<!-- a --!> Depends on #12 (head aaaaaaa)\n-->",
            "<? a > Depends on #12 (head aaaaaaa)\n?>",
        ):
            self.assert_link_case(block, "write the dependency without raw HTML", None)
        quoted = "> <p>Depends on #12 (head aaaaaaa)</p>"
        self.assertEqual(base_claims.find_dependency_claims(quoted), [])

    def test_claim_around_hidden_text_is_refused(self) -> None:
        """A claim counts when it shows only without the text between some of the tags."""
        for text in (
            "[De<span hidden>x</span>pends on #12 (head aaaaaaa)](../pulls/34)",
            "[De<i hidden>x</i>pends on <font>#12</font> (head aaaaaaa)](../pulls/34)",
            'Depends on <a href="../pulls/34">#<span hidden> </span>12</a> (head aaaaaaa)',
            "Depends on #12 (head a<i hidden>x</i>aa<q>a</q>a<i>x</i>aa)",
            "Depends <b hidden>x\ny\nz</b>on [#12](../pulls/34) (head aaaaaaa)",
            "De<b hidden>x\n</b>pends on #1 (head aaa<b hidden>\n</b>aaaa)",
            "| <b>x</b> Depends on #12 | head aaaaaaa |\n|---|---|",
            "<p>Depends on #<i hidden>x</i><q>12</q> (head aaaa<template>x</template>aaa)</p>",
            "<b>\nDepends on\n</b>\n\n<b>\n#12 (head aaaaaaa)\n</b>",
            "<b>x</b> \u017ftac\u212aed on #12 (head aaaaaaa)",
            "<b>x</b> bu\u0131lds on #12 (head aaaaaaa)",
            "<b>x</b> depends  on #12 (head aaaaaaa)",
            "<b>x</b> depends on #0 (head aaaaaaa)",
            "<textarea><!-- Depends on #12 (head aaaaaaa) --></textarea>",
        ):
            self.assert_link_case(text, "write the dependency without raw HTML", None)

    def test_text_behind_an_early_comment_end_is_judged(self) -> None:
        """A browser ends a comment at --!> and a declaration at the first sign."""
        for text in (
            "Depends on #12 <!-- a --!> (head bbbbbbb) <!-- b -->",
            "x <!-- a --!> Depends on <a href=../pulls/34>#12</a> (head bbbbbbb) <!-- b -->",
            "x <? a > Depends on #12 (head bbbbbbb) ?>",
            "x <!A a> Depends on #12 (head bbbbbbb)",
            "x <![CDATA[ a > Depends on #12 (head bbbbbbb) ]]>",
        ):
            self.assert_link_case(text, "write the dependency without raw HTML", None)

    def test_raw_html_without_a_claim_is_read(self) -> None:
        """A raw tag next to words that name no pull with a head refuses nothing."""
        for text in (
            "Rebased on <new head> now.",
            "Rebased onto aaaaaaa, see <branch> for details.",
            "This builds std::vector<int> helpers for #12.",
            '<img src="x.png"> Screenshot based on the new output.',
            "Depends on <b>#12</b>.",
            "See #12 <b>based</b> on aaaaaaa.",
            "A sample-based<br>route for #12 as in aaaaaaa.",
            "<p>Depends on #12</p>",
            "Depends on <b>#12</b> aaaaaa.",
            "Depends on #12.\nRebased onto <b>aaaaaaa</b>.",
            "<b>x</b> Depends on #12.\n\n<b>x</b> Rebased onto aaaaaaa.",
            "Depends on <b>#12</b>, x.\nRebased onto aaaaaaa.\n",
        ):
            self.assertEqual(base_claims.find_dependency_claims(text), [], text)
            self.assert_link_case(text, None, None, listed="")
        for text in (
            "The <b>x</b> text.\nDepends on #12 (head aaaaaaa)",
            "<details>\n<summary>x</summary>\n\nDepends on #12 (head aaaaaaa)\n\n</details>",
            "\ud801\ud802\ud803 x. Depends on #12 (head aaaaaaa)",
        ):
            self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")], text)

    def test_comment_text_is_read_apart(self) -> None:
        """A claim in a comment is read, and words of two comments make no claim."""
        for text in (
            "x <!-- Depends on #12 (head aaaaaaa) -->",
            "x <!-- y --> z <!-- a\nDepends on #12 (head aaaaaaa)\nb -->",
            "Depends on <!-- Depends on #12 (head aaaaaaa) --> x",
            "<p>x <!-- Depends on #12 (head aaaaaaa) --></p>",
        ):
            self.assertEqual(set(base_claims.find_dependency_claims(text)), {(12, "aaaaaaa")}, text)
        for text in (
            "x <!-- Depends on --><!-- #12 (head aaaaaaa) -->",
            "x <!-- Depends on #12 --> y <!-- (head aaaaaaa) -->",
            "<p><!-- Depends on #12 --><!-- (head aaaaaaa) --></p>",
        ):
            self.assertEqual(base_claims.find_dependency_claims(text), [], text)

    def test_reference_in_plain_brackets_is_read(self) -> None:
        """Brackets that make no link are dropped, whatever marks the number inside has."""
        for shown in ("[#12]", "[`#12`]", "[*#12*]", "**[#12]**", "[**PR `12`**][x]", "[ #12 ]"):
            text = f"Depends on {shown} (head aaaaaaa)"
            self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")], text)
            self.assert_link_case(text, None, None)
        text = "See [x] [#1]. Depends on [*#1[2](../pulls/34)*] (head aaaaaaa), [y]"
        self.assert_link_case(text, "#12 links to #34", None)

    def test_literal_mark_before_a_claim_is_no_letter(self) -> None:
        """A star or backtick that a browser shows does not hide the word behind it."""
        for mark in ("*", "**", "`"):
            text = f"x{mark}Depends on #12 (head aaaaaaa)"
            self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")], text)

    def test_too_many_inline_tokens_are_refused(self) -> None:
        """A block with one token more than the limit is an error, not a short reading."""
        text = "Depends on #12 (head aaaaaaa) `a` `b`"
        with unittest.mock.patch.object(base_claims, "MAX_INLINE_TOKENS", 4):
            self.assertEqual(base_claims.find_dependency_claims(text), [(12, "aaaaaaa")])
        with (
            unittest.mock.patch.object(base_claims, "MAX_INLINE_TOKENS", 3),
            self.assertRaisesRegex(ValueError, "more than 3 inline tokens"),
        ):
            base_claims.find_dependency_claims(text)

    def test_text_nested_too_deeply_is_refused(self) -> None:
        """The parser drops very deep blocks, so such a text is refused instead."""
        claim = "Depends on #12 (head aaaaaaa)"
        self.assertEqual(base_claims.find_dependency_claims("- " * 40 + claim), [(12, "aaaaaaa")])
        for start in ("- ", "> ", "1. "):
            with self.assertRaisesRegex(ValueError, "nested too deeply"):
                base_claims.find_dependency_claims(start * 120 + claim)

    def test_missing_parser_is_an_error(self) -> None:
        """Without markdown-it-py the check fails and names the file that installs it."""
        body = self.write_fixture("body.md", "Depends on #12 (head aaaaaaa)")
        with unittest.mock.patch.dict(sys.modules, {"markdown_it": None}):
            rc, err = self.run_cli("--merge-base", MERGE_BASE, "--list-dependencies", str(body))
        self.assertEqual(rc, 2)
        self.assertIn("install requirements-dev.txt", err)

    def test_live_body_with_carriage_returns_is_read_by_line(self) -> None:
        """A live body keeps its line ends, and each kind of them ends a line."""
        body = "Text{0}{0}[Depends on #12 (head aaaaaaa){0}x](../pulls/34)"
        for end in ("\r", "\r\n", "\n"):
            self.assertEqual(
                base_claims.find_dependency_claims(body.format(end)), [(12, "aaaaaaa")]
            )
            with self.subTest(end=end), self.assertRaisesRegex(ValueError, "links to #34"):
                base_claims._check_claim_links([("body", body.format(end))], None)

    def test_dependency_link_check_is_linear(self) -> None:
        """Many labels and links on one line are read in bounded time."""
        texts = (
            "[d]: x<i>\n" * 7000 + "[a][d]" * 20000,
            "[d]: x<i>\n" * 7000 + "[d]\n" * 30000,
            "[" * 30000,
            "[#12](" * 15000,
            "[`" * 30000 + "](" * 15000,
            "Depends on [#12](" + "/a" * 90000 + ") (head aaaaaaa)",
            "[]" * 100000,
            "> a\n" * 30000,
            "> `a\n> b`\n" * 15000,
            "<p>\n" + "<a href=x>y</a>\n" * 15000,
            "<p>\n" + "[x](y '<a href=x>')\n" * 15000,
        )
        started = time.process_time()
        for text in texts:
            with contextlib.suppress(ValueError):
                base_claims._check_claim_links([("body", text)], None)
        self.assertLess(time.process_time() - started, 30)

    def test_dependency_link_over_two_members_is_refused(self) -> None:
        """One link opens one pull, so a second pull with its own head in it is refused."""
        repo = "https://code.ffmpeg.org/FFmpeg/FFmpeg"
        for text in (
            "Depends on [#12 (head aaaaaaa) and #13 (head bbbbbbb)](../pulls/12)",
            "Depends on [**#12** (head aaaaaaa) and PR `13` (head bbbbbbb)](../pulls/12)",
        ):
            self.assert_link_case(text, "#13 links to #12", f"{repo}/pulls/1")

    def test_dependency_link_after_a_right_link_is_refused(self) -> None:
        """Each link on a line is compared with the member it surrounds."""
        text = "Depends on [#12](../pulls/12) (head aaaaaaa) and [#13](../pulls/34) (head bbbbbbb)"
        self.assert_link_case(text, "#13 links to #34", None)

    def test_dependency_link_behind_marked_line_start_is_refused(self) -> None:
        """A marked quote or fence sign at the line start does not hide a wrong link."""
        claim = "depends on [#12](../pulls/34) (head aaaaaaa)"
        for start in ("`>=5.0` is needed; ", "**>** ", "**~~~** "):
            self.assert_link_case(start + claim, "#12 links to #34", None)
        self.assert_link_case("> " + claim, None, None, listed="")

    def test_dependency_link_to_another_repository_is_refused(self) -> None:
        """The same number in another repository is another pull than the one that is read."""
        repo = "https://code.ffmpeg.org/FFmpeg/FFmpeg"
        text = "Depends on [#12](https://code.ffmpeg.org/other/FFmpeg/pulls/12) (head aaaaaaa)"
        self.assert_link_case(text, "in another repository", f"{repo}/pulls/1")
        text = "Depends on [#12](/other/FFmpeg/pulls/12) (head aaaaaaa)"
        self.assert_link_case(text, "in another repository", f"{repo}/pulls/1")

    def test_dependency_link_host_is_compared_as_an_address(self) -> None:
        """Ports and IPv6 spellings of one host are equal, and other hosts are foreign."""
        claim = "Depends on [#12]({}/o/r/pulls/12) (head aaaaaaa)"
        for own, same, other in (
            ("https://h.org", "https://h.org:443", "https://h.org:80"),
            ("https://h.org:443", "//h.org", "https://h.org:444"),
            ("http://h.org:80", "https://h.org", "http://h.org:443"),
            ("https://h.org:8443", "//h.org:8443", "https://h.org"),
            ("https://[2001:db8::1]", "https://[2001:DB8:0::1]:443", "https://[2001:db8::2]"),
            ("https://[2001:db8::1]:8443", "//[2001:db8::1]:8443", "https://[2001:db8::1]"),
            ("https://h.org", "https://h.org:", "https://[2001:db8::1]"),
            ("https://[:::]", "//[:::]:443", "https://[::]"),
            ("https://h.org", "https://h.org:0443", "https://h.org:4430"),
            ("https://h.org:08443", "//h.org:8443", "https://h.org:0443"),
            ("https://[2001:db8::1]", "//[2001:db8::1]:00443", "https://[2001:db8::1]:000"),
            ("http://h.org:0080", "http://h.org", "http://h.org:0"),
            ("https://h.org:0", "https://h.org:000", "https://h.org"),
        ):
            own_url = f"{own}/o/r/pulls/1"
            self.assert_link_case(claim.format(same), None, own_url)
            self.assert_link_case(claim.format(other), "in another repository", own_url)
        self.assert_link_case(claim.format("https://[::x]"), "write its link as", None)

    def test_dependency_link_is_read_as_it_is_written(self) -> None:
        """An escape in a link target is refused, for a browser may open another address."""
        for host in (
            "https://%5B2001:db8::1%5D",
            "https://[2001:db8::1%5D",
            "//%5b2001:db8::1]",
            "https://%5B2001:db8::1%5D:443",
            "https://h%2Eorg",
        ):
            for own in ("https://[2001:db8::1]/o/r/pulls/1", "https://h.org/o/r/pulls/1", None):
                target = f"{host}/o/r/pulls/12"
                for text in (
                    f"Depends on [#12]({target}) (head aaaaaaa)",
                    f"Depends on [#12](<{target}>) (head aaaaaaa)",
                    f"Depends on [#12][d] (head aaaaaaa)\n\n[d]: {target}",
                ):
                    self.assert_link_case(text, "write its link as", own)

    def test_dependency_link_to_the_named_pull_is_read(self) -> None:
        """Links to the named pull, to no pull, or outside the claim stay accepted."""
        repo = "https://code.ffmpeg.org/FFmpeg/FFmpeg"
        for text in (
            f"Depends on [#12]({repo}/pulls/12) (head aaaaaaa)",
            f"Depends on [#12]({repo}/pulls/12/files#diff-34) (head aaaaaaa)",
            f"Depends on [#12]({repo.upper().replace('HTTPS', 'https')}/pulls/12) (head aaaaaaa)",
            f"Depends on [#12]({repo}/issues/12) (head aaaaaaa)",
            "Depends on [#12](../pulls/12) (head aaaaaaa)",
            "Depends on [#12](/FFmpeg/FFmpeg/pulls/12?a=1#issuecomment-34) (head aaaaaaa)",
            f"Depends on [#12]({repo}/pulls/12/commits/aaaaaaa) (head aaaaaaa)",
            "Depends on [#12][dep] (head aaaaaaa)",
            "- [x] Depends on #12 (head `aaaaaaa`), see [notes](../wiki/a_(b)) and [log][n]",
            "- [v2](x) `a` \\[b\n- Depends on #12 (head aaaaaaa)\n- [v3](y) \\]",
            "Depends on #12 (head [aaaaaaa](x)). See [#13](../pulls/13) and [#14](y).",
            "Depends on #12 (head aaaaaaa), see [a][n].\n\n[n]: ../pulls/3\n\n> [n]: ../pulls/4",
            "Depends on #12 [head aaaaaaa]\n\n[^1]: note",
            "Depends on #12 [note](head aaaaaaa.)",
            f"Depends on #12 (head [aaaaaaa]({repo}/commit/aaaaaaa))",
            f"Depends on #12 (head aaaaaaa), see [#14]({repo}/pulls/34) for benchmarks.",
            f"Depends on #12 (head aaaaaaa).\n[#12]({repo}/pulls/34) is unrelated.",
            "Depends on #12 (head aaaaaaa). [#12](../pulls/34) is unrelated.",
            "[#12](../pulls/34) is unrelated. Depends on #12 (head aaaaaaa).",
            "Depends on #12 (head aaaaaaa). See [#12] too.\n\n[#12]: ../pulls/34",
        ):
            self.assert_link_case(text, None, f"{repo}/pulls/1")
        foreign = "Depends on [#12](https://example.org/pulls/12) (head aaaaaaa)"
        self.assert_link_case(foreign, None, None)
        for html_url in ("stub/pulls/1", "//h.org/o/r/pulls/1", "https://h.org/o/r", "", 7):
            self.assert_link_case(foreign, "is no pull address to compare", html_url)
            self.assert_link_case("Depends on [#12](../pulls/12) (head aaaaaaa)", None, html_url)

    def test_linked_head_of_digits_is_no_member(self) -> None:
        """A linked head that looks like a number is not compared with the pull number."""
        text = "Depends on #12 (head [1234567](../pulls/12/commits/1234567))"
        self.assertEqual(base_claims.find_dependency_claims(text), [(12, "1234567")])
        base_claims._check_claim_links([("body", text)], None)


if __name__ == "__main__":
    unittest.main()
