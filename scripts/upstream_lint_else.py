# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Find else comments that repeat a condition an earlier branch of the chain already took."""

from __future__ import annotations

import re
from collections.abc import Iterator

ELSE_COMMENT = re.compile(r"\belse[ \t]*(?:/\*(.*?)\*/|//([^\n]*))", re.DOTALL)
COMMENT_CONDITION = re.compile(r"\s*if\s*(\(.*\))\s*(?:\{\s*)?", re.DOTALL)
LITERAL = r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""
GAP = r"/\*.*?\*/|//[^\n]*|\s+|\\\r?\n"
OPERATOR = r"<<=|>>=|\.\.\.|->|\+\+|--|<<|>>|&&|\|\||[-+*/%&|^<>=!]="
TOKEN = re.compile(rf"{GAP}|({LITERAL}|\w+|{OPERATOR}|.)", re.DOTALL)
CONDITIONAL = re.compile(r"^[ \t]*#[ \t]*(if|el|endif)", re.MULTILINE)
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


def _is_whole(source: str, start: int, end: int) -> bool:
    """Report whether every preprocessor conditional in the body opens and ends there."""
    depth = 0
    for directive in CONDITIONAL.finditer(source, start, end):
        depth += {"if": 1, "el": 0, "endif": -1}[directive[1]]
        if depth < 0 or (depth == 0 and directive[1] == "el"):
            return False
    return depth == 0


def _taken_conditions(source: str, code: str, start: int) -> Iterator[tuple[int, int]]:
    """Yield the condition spans of the braced branches before the else at start.

    The walk ends at a branch that a preprocessor conditional may take out of the chain.
    """
    for _ in range(MAX_CHAIN):
        brace = _last_code(code, start)
        if brace < 0 or code[brace] != "}" or CONDITIONAL.search(source, brace, start):
            return
        body = _opening(code, brace, "{}")
        close = _last_code(code, body) if body >= 0 else -1
        if close < 0 or code[close] != ")" or not _is_whole(source, close, brace):
            return
        first = _opening(code, close, "()")
        head = _word_before(code, first, "if") if first >= 0 else -1
        if head < 0:
            return
        yield first, close + 1
        start = _word_before(code, head, "else")
        if start < 0 or CONDITIONAL.search(source, start, head):
            return


def _tokens(text: str) -> tuple[str, ...]:
    """Return the C tokens; two spellings may differ in comments, spaces and spliced lines."""
    return tuple(match[1] for match in TOKEN.finditer(text) if match[1])


def repeated_conditions(source: str, code: str) -> list[tuple[int, int, str]]:
    """Return first line, last line and condition of each else comment naming a taken branch.

    code is source with comments, literals and directives blanked at equal offsets.
    """
    found = []
    for word in re.finditer(r"\belse\b", code):
        match = ELSE_COMMENT.match(source, word.start())
        if match is None:
            continue
        named = COMMENT_CONDITION.fullmatch(match[1] if match[1] is not None else match[2])
        if named is None:
            continue
        taken = {_tokens(source[a:b]) for a, b in _taken_conditions(source, code, match.start())}
        if _tokens(named[1]) in taken:
            line = source.count("\n", 0, match.start()) + 1
            last = line + match[0].count("\n")
            found.append((line, last, " ".join(named[1].split())))
    return found
