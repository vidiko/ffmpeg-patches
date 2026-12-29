# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Find else comments that repeat a condition an earlier branch of the chain already took."""

from __future__ import annotations

import re
import sys
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator, Sequence
from itertools import islice

COMMENT = re.compile(r"/\*(.*?)\*/|//([^\n]*)", re.DOTALL)
COMMENTS = re.compile(rf"(?:\s*(?:{COMMENT.pattern}))+", re.DOTALL)
# Stars belong to the comment frame, as do slashes and an exclamation mark at its opening.
COMMENT_CONDITION = re.compile(r"[*/]*+!?+[\s*]*+if\s*(\(.*\))[\s*]*(?:\{[\s*]*)?", re.DOTALL)
# The star that starts a further line of a block comment, also part of the frame.
FRAME = re.compile(r"\n[^\S\n]*\*+(?=\s|\Z)")
NAME = r"[\w$]|[^\x00-\x7f\s]|\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8}"
# C tokens of text without line splices (C23 6.4); the first alternative that matches wins.
# An unterminated comment or literal is one token to its end, as in clang.
TOKENS = {
    "comment": r"/\*.*?(?:\*/|\Z)|//[^\n]*",
    "space": r"\s+",
    "literal": r"""(?:u8|[uUL])?(?:"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?)""",
    "number": rf"\.?[0-9](?:[eEpP][+-]|'[0-9A-Za-z_]|\.|{NAME})*",
    "word": f"(?:{NAME})+",
    "operator": r"%:%:|<<=|>>=|\.\.\.|->|\+\+|--|<<|>>|&&|\|\||##|::"
    r"|<:|:>|<%|%>|%:|[-+*/%&|^<>=!]=",
    "other": r".",
}
TOKEN = re.compile("|".join(f"(?P<{kind}>{text})" for kind, text in TOKENS.items()), re.DOTALL)
CONDITIONAL = re.compile(r"\s*#\s*(if|el|endif)")
# The walk ends here; branches further back are not compared.
MAX_CHAIN = 64

Lines = tuple[int, int]


def _partners(code: str, pair: str) -> dict[int, int]:
    """Map the offset of each closing bracket to that of the bracket it closes."""
    opened: list[int] = []
    partners = {}
    for match in re.finditer(f"[{re.escape(pair)}]", code):
        if match[0] == pair[0]:
            opened.append(match.start())
        elif opened:
            partners[match.start()] = opened.pop()
    return partners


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


class _Chains:
    """The brackets and preprocessor conditionals of one file, each read once."""

    def __init__(self, code: str, conditionals: Sequence[tuple[int, str]]) -> None:
        """Index code, whose conditionals hold a logical line offset and a kind each."""
        self.code = code
        self.braces = _partners(code, "{}")
        self.parens = _partners(code, "()")
        self.conditionals = [offset for offset, _ in conditionals]
        # The number of the conditional that began the part around each gap between two
        # conditionals; two places have the same number when they share that part.
        self.parts = [0]
        around = [0]
        for number, (_, kind) in enumerate(conditionals, 1):
            if kind != "if":
                around.pop()
            if kind != "endif" or not around:
                around.append(number)
            self.parts.append(around[-1])

    def _adjacent(self, start: int, end: int) -> bool:
        """Report whether no preprocessor conditional lies from start up to end."""
        return bisect_left(self.conditionals, start) == bisect_left(self.conditionals, end)

    def _same_part(self, start: int, end: int) -> bool:
        """Report whether every conditional from start up to end opens and ends there."""
        first, last = (bisect_left(self.conditionals, place) for place in (start, end))
        return self.parts[first] == self.parts[last]

    def taken(self, start: int) -> Iterator[tuple[int, int]]:
        """Yield the condition spans of the braced branches before the else at start.

        The walk ends at a branch that a preprocessor conditional may take out of the chain.
        """
        for _ in range(MAX_CHAIN):
            brace = _last_code(self.code, start)
            body = self.braces.get(brace, -1)
            if body < 0 or not self._adjacent(brace, start):
                return
            close = _last_code(self.code, body)
            first = self.parens.get(close, -1)
            if first < 0 or not self._same_part(close, brace):
                return
            head = _word_before(self.code, first, "if")
            if head < 0:
                return
            yield first, close + 1
            start = _word_before(self.code, head, "else")
            if start < 0 or not self._adjacent(start, head):
                return


def _tokens(
    text: str, start: int = 0, end: int = sys.maxsize, most: int | None = None
) -> tuple[str, ...]:
    """Return the C tokens of text[start:end] without line splices, up to most of them.

    Comments and spaces only separate tokens.
    """
    matches = TOKEN.finditer(text, start, end)
    words = (match[0] for match in matches if match.lastgroup not in ("comment", "space"))
    return tuple(islice(words, most))


def _named_conditions(logical: str, start: int) -> Iterator[tuple[tuple[int, int], str]]:
    """Yield the span and the condition of each comment after start that holds just an if.

    Each comment is read on its own, and the run of comments ends at the first other text.
    """
    run = COMMENTS.match(logical, start)
    for comment in COMMENT.finditer(logical, *run.span()) if run else ():
        named = COMMENT_CONDITION.fullmatch(FRAME.sub("\n", comment[1] or comment[2] or ""))
        if named:
            yield comment.span(), named[1]


def repeated_conditions(
    source: str, code: str, directives: Iterable[tuple[int, str]], offsets: Sequence[int]
) -> list[tuple[Lines, Lines, str]]:
    """Return the else, the comment and the condition of each comment naming a taken branch.

    The else and the comment are given as their first and last line, counted from 1.
    code is source with comments, literals and directives blanked at equal offsets.
    directives holds the first line, counted from 0, and the text without line splices of each.
    offsets maps each character left after the removal of line splices to its place in source.
    """
    lines = [0, *(match.end() for match in re.finditer("\n", source))]
    kinds = ((line, CONDITIONAL.match(text)) for line, text in directives)
    conditionals = [(bisect_left(offsets, lines[line]), kind[1]) for line, kind in kinds if kind]
    logical, code = ("".join(text[offset] for offset in offsets) for text in (source, code))
    chains = _Chains(code, conditionals)

    def physical(span: tuple[int, int]) -> Lines:
        first, last = (bisect_right(lines, offsets[place]) for place in (span[0], span[1] - 1))
        return first, last

    found = []
    for word in re.finditer(r"\belse\b", code):
        named = [
            (span, condition, _tokens(condition))
            for span, condition in _named_conditions(logical, word.end())
        ]
        if not named:
            continue
        # One token more than the longest label tells a longer condition apart.
        most = 1 + max(len(tokens) for _, _, tokens in named)
        taken = {_tokens(logical, *span, most) for span in chains.taken(word.start())}
        found += [
            (physical(word.span()), physical(span), " ".join(condition.split()))
            for span, condition, tokens in named
            if tokens in taken
        ]
    return found
