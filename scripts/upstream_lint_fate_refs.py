# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Flag empty FATE references whose test command can exit 0 after an error.

An empty reference compares no output, so only the exit status decides the test. This is an
allow-list: a test program run by path, or a command with an explicit `test $$? -eq|-ne N`.
Every other form is a finding, ffprobe and bare ffmpeg to the null muxer included.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

TEST_PROGRAM = re.compile(r"^(?:\$\(TARGET_PATH\)/)?(?:lib[a-z0-9_]+|tools|tests)/\S+$")
EXIT_STATUS_TEST = re.compile(r"(?:^|[\s;(])test \$\$\? -(?:eq|ne) \d+(?![\w])")
ADVICE = (
    "compare output the success path must produce, such as framecrc with -xerror, "
    "or test the exit status"
)


def accepted(command: str) -> bool:
    """Return True when an empty reference cannot hide an error of this command."""
    tokens = command.split()
    if len(tokens) >= 2 and tokens[0] == "run" and TEST_PROGRAM.match(tokens[1]):
        return True
    return EXIT_STATUS_TEST.search(command) is not None


def _label(command: str) -> str:
    """Name a command by its first token, or by its first two tokens after run."""
    tokens = command.split()
    if not tokens:
        return "an empty command"
    return " ".join(tokens[:2]) if tokens[0] == "run" else tokens[0]


def findings(empty_refs: Sequence[str], commands: Mapping[str, Sequence[str]]) -> list[str]:
    """Return one finding per empty reference whose test command is not on the allow-list."""
    found = []
    for name in sorted(set(empty_refs)):
        target = f"fate-{name}"
        variants = commands.get(target, ())
        if not variants:
            found.append(f"{target}: empty reference and no CMD in tests/fate")
            continue
        rejected = [command for command in variants if not accepted(command)]
        if rejected:
            found.append(
                f"{target}: empty reference, but `{_label(rejected[0])}` can exit 0 after "
                f"an error; {ADVICE}"
            )
    return found
