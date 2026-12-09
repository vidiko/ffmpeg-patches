# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Flag empty FATE references whose test command can exit 0 after an error.

An empty reference compares no output, so only the exit status decides the test. This is an
allow-list: a test program run by path with plain arguments, or one command followed by a last
top-level `; test $$? -eq N` (N not 0) or `; test $$? -ne 0`, which expects a failure; that
command starts with a plain command word, so no `!`, grouping or shell reserved word.
Every other form is a finding, ffprobe and bare ffmpeg to the null muxer included.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

TEST_PROGRAM = re.compile(
    r"(?:\$\(TARGET_PATH\)/)?(?:lib[a-z0-9_]+|tools|tests)/(?:[A-Za-z0-9_./-]|\$\([A-Za-z0-9_]+\))+"
)
PLAIN_ARGUMENT = re.compile(r"(?:[A-Za-z0-9_./=:+,@%-]|\$\([A-Za-z0-9_]+\))+")
COMMAND_WORD = re.compile(r"(?:[A-Za-z0-9_./-]|\$\([A-Za-z0-9_]+\))+")
RESERVED_WORDS = frozenset(
    (
        "case",
        "coproc",
        "do",
        "done",
        "elif",
        "else",
        "esac",
        "fi",
        "for",
        "function",
        "if",
        "in",
        "select",
        "then",
        "time",
        "until",
        "while",
    )
)
EXIT_STATUS_TEST = re.compile(r"\s*test \$\$\? -(?P<op>eq|ne) (?P<code>\d+)\s*")
SCAN_START = ("", False)
ADVICE = (
    "compare output the success path must produce, such as framecrc with -xerror, "
    "or test the exit status"
)


def _scan_step(state: tuple[str, bool], char: str) -> tuple[str, bool]:
    """Advance the (open quote, pending backslash) state of a shell word scan by one character."""
    quote, escaped = state
    if escaped or (quote == "'" and char != "'"):
        return quote, False
    if char == "\\":
        return quote, True
    if char in "'\"" and quote in ("", char):
        return ("" if quote else char), False
    return quote, False


def _separators(command: str) -> list[tuple[int, str]] | None:
    """Return each unquoted, unescaped ; | & and its index, or None for an unquoted #."""
    state = SCAN_START
    found = []
    for index, char in enumerate(command):
        if state == SCAN_START and char in "#;|&":
            if char == "#":
                return None
            found.append((index, char))
        state = _scan_step(state, char)
    return found


def _test_program_run(tokens: Sequence[str]) -> bool:
    """Return True for `run <test program path>` followed by plain arguments only."""
    return (
        len(tokens) >= 2
        and tokens[0] == "run"
        and TEST_PROGRAM.fullmatch(tokens[1]) is not None
        and all(PLAIN_ARGUMENT.fullmatch(token) for token in tokens[2:])
    )


def _plain_command_word(word: str) -> bool:
    """Return True for a command name that cannot negate, group or open a shell construct."""
    return COMMAND_WORD.fullmatch(word) is not None and word not in RESERVED_WORDS


def _expects_failure(command: str) -> bool:
    """Return True for one plain command then a last `; test $$?` that a zero exit status fails."""
    separators = _separators(command)
    if separators is None or [char for _, char in separators] != [";"]:
        return False
    cut = separators[-1][0]
    head = command[:cut].split()
    match = EXIT_STATUS_TEST.fullmatch(command, cut + 1)
    if not head or not _plain_command_word(head[0]) or match is None:
        return False
    code = int(match["code"])
    return code != 0 if match["op"] == "eq" else code == 0


def accepted(command: str) -> bool:
    """Return True when an empty reference cannot hide an error of this command."""
    return _test_program_run(command.split()) or _expects_failure(command)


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
