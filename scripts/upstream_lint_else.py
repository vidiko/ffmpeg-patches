# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Find else comments that repeat a condition an earlier branch of the chain already took."""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterable, Iterator, Sequence

ELSE_COMMENT = re.compile(r"\belse[ \t]*(?:/\*(.*?)\*/|//([^\n]*))", re.DOTALL)
COMMENT_CONDITION = re.compile(r"\s*if\s*(\(.*\))\s*(?:\{\s*)?", re.DOTALL)
NAME = r"[\w$]|[^\x00-\x7f\s]|\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8}"
# C tokens of text without line splices (C23 6.4); the first alternative that matches wins.
TOKENS = {
    "comment": r"/\*.*?\*/|//[^\n]*",
    "space": r"\s+",
    "literal": r"""(?:u8|[uUL])?(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')""",
    "number": rf"\.?[0-9](?:[eEpP][+-]|'\w|\.|{NAME})*",
    "word": f"(?:{NAME})+",
    "operator": r"%:%:|<<=|>>=|\.\.\.|->|\+\+|--|<<|>>|&&|\|\||##|::"
    r"|<:|:>|<%|%>|%:|[-+*/%&|^<>=!]=",
    "other": r".",
}
TOKEN = re.compile("|".join(f"(?P<{kind}>{text})" for kind, text in TOKENS.items()), re.DOTALL)
CONDITIONAL = re.compile(r"\s*#\s*(if|el|endif)")
# The walk ends here; branches further back are not compared.
MAX_CHAIN = 64


def _opening(code: str, end: int, pair: str) -> int:
    """Return the offset of the bracket that code[end] closes, or -1."""
    depth = 0
    for position in range(end, -1, -1):
        if code[position] == pair[1]:
            depth += 1
        elif code[position] == pair[0]:
            depth -= 1
            if depth == 0:
                return position
    return -1


def _last_code(code: str, end: int) -> int:
    """Return the offset of the last non-blank character before end, or -1."""
    for position in range(end - 1, -1, -1):
        if not code[position].isspace():
            return position
    return -1


def _word_before(code: str, end: int, word: str) -> int:
    """Return the offset of word if it is the last code before end, or -1."""
    last = _last_code(code, end) + 1
    match = re.compile(rf"\b{word}\Z").search(code, max(0, last - len(word)), last)
    return match.start() if match else -1


def _conditionals(
    source: str, directives: Iterable[tuple[int, str]], offsets: Sequence[int]
) -> list[tuple[int, str]]:
    """Return the logical line offset and the kind of each preprocessor conditional."""
    lines = [0, *(match.end() for match in re.finditer("\n", source))]
    kinds = ((line, CONDITIONAL.match(text)) for line, text in directives)
    return [(bisect_left(offsets, lines[line]), kind[1]) for line, kind in kinds if kind]


def _between(conditionals: list[tuple[int, str]], start: int, end: int) -> list[str]:
    """Return the kinds of the conditionals from start up to end."""
    return [kind for offset, kind in conditionals if start <= offset < end]


def _is_whole(kinds: list[str]) -> bool:
    """Report whether every preprocessor conditional in a body opens and ends there."""
    depth = 0
    for kind in kinds:
        depth += {"if": 1, "el": 0, "endif": -1}[kind]
        if depth < 0 or (depth == 0 and kind == "el"):
            return False
    return depth == 0


def _taken_conditions(
    code: str, conditionals: list[tuple[int, str]], start: int
) -> Iterator[tuple[int, int]]:
    """Yield the condition spans of the braced branches before the else at start.

    The walk ends at a branch that a preprocessor conditional may take out of the chain.
    """
    for _ in range(MAX_CHAIN):
        brace = _last_code(code, start)
        if brace < 0 or code[brace] != "}" or _between(conditionals, brace, start):
            return
        body = _opening(code, brace, "{}")
        close = _last_code(code, body) if body >= 0 else -1
        if close < 0 or code[close] != ")" or not _is_whole(_between(conditionals, close, brace)):
            return
        first = _opening(code, close, "()")
        head = _word_before(code, first, "if") if first >= 0 else -1
        if head < 0:
            return
        yield first, close + 1
        start = _word_before(code, head, "else")
        if start < 0 or _between(conditionals, start, head):
            return


def _tokens(text: str) -> tuple[str, ...]:
    """Return the C tokens of text without line splices; comments and spaces only separate."""
    matches = TOKEN.finditer(text)
    return tuple(match[0] for match in matches if match.lastgroup not in ("comment", "space"))


def repeated_conditions(
    source: str, code: str, directives: Iterable[tuple[int, str]], offsets: Sequence[int]
) -> list[tuple[int, int, str]]:
    """Return first line, last line and condition of each else comment naming a taken branch.

    code is source with comments, literals and directives blanked at equal offsets.
    directives holds the first line, counted from 0, and the text without line splices of each.
    offsets maps each character left after the removal of line splices to its place in source.
    """
    conditionals = _conditionals(source, directives, offsets)
    logical, code = ("".join(text[offset] for offset in offsets) for text in (source, code))
    found = []
    for word in re.finditer(r"\belse\b", code):
        match = ELSE_COMMENT.match(logical, word.start())
        if match is None:
            continue
        named = COMMENT_CONDITION.fullmatch(match[1] if match[1] is not None else match[2])
        if named is None:
            continue
        spans = _taken_conditions(code, conditionals, match.start())
        taken = {_tokens(logical[a:b]) for a, b in spans}
        if _tokens(named[1]) in taken:
            line = source.count("\n", 0, offsets[match.start()]) + 1
            last = source.count("\n", 0, offsets[match.end() - 1]) + 1
            found.append((line, last, " ".join(named[1].split())))
    return found
