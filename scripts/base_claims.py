#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Check pull-request bodies and comments for stale base and dependency-head claims.

With --pull-json, --head HEX requires an exact match between pull head.sha and
full 40-hex HEX (exiting 3 on mismatch) before checking claims, and --label TEXT
overrides the display label for FILE arguments in stale-claim diagnostics.
Repeat --dependency-json N=PATH to supply each dependency PR's live head (no stdin).
With --list-dependencies, print the sorted unique numbers of the dependency PRs
whose head is named instead of checking claims, after the same input and
optional pull-head validation.
Dependency lists pair each reference with its own head; an ambiguous lone
trailing head is rejected. Only members that name a head count toward the limit.
Dependency claims are read from the text as markdown-it renders it, without code fences and
quotes. Indented code is read too, because a list line with a few spaces too many becomes code. A
linked reference with a head must open the pull it names: the link target is a plain address of
pull N, relative or in the repository of the pull JSON. Any other link around it, and a raw HTML
link, is rejected. So is a line or HTML block with a raw tag or comment in which a dependency
wording, a reference and seven hex digits follow each other. As a browser may hide the text between
any two tags, parts that only come together without such text count too. The HTML blocks of a text
are judged as one line. The text of a comment is read apart from the line around it.
Known limits: a head on another line than its reference, a head after a plain "at",
a head with other words between marker and hex, and a pull of another repository
(owner/repo#N) are not read. Without html_url in the pull JSON, or for a link such as
../pulls/N, only the number of a link is compared. An html_url that is no pull address is an
error for a claim whose link names a repository. A browser repairs broken HTML and the
check does not: text between a raw <table> tag and its cells is read as if it stayed there,
and </a> ends an open raw link even where a browser ignores it, as in a table cell.
"""

from __future__ import annotations

import argparse
import bisect
import contextlib
import dataclasses
import ipaddress
import itertools
import json
import re
import sys
from collections.abc import Callable, Iterator
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from markdown_it import MarkdownIt
    from markdown_it.rules_inline import StateInline
    from markdown_it.token import Token

BASE_CLAIM = re.compile(
    r"\bbase\b[:\s]+(?:(?:ffmpeg|master|is|commit)\s+){0,3}([0-9a-f]{7,40})\b",
    re.IGNORECASE,
)
DEPENDENCY_MEMBER = re.compile(
    r"(?:#|\bPR\s+#?|\bpull\s+request\s+#?)([0-9]{1,7})\b", re.IGNORECASE
)
DEPENDENCY_REFERENCE = re.compile(
    r"\b(?:depends\s+on|stacked\s+on|on\s+top\s+of|builds\s+on|based\s+on)"
    r"(?:\s*:\s*|\s+)(?:(?:the|upstream|PRs|pull\s+requests)\s+){0,2}" + DEPENDENCY_MEMBER.pattern,
    re.IGNORECASE,
)
DEPENDENCY_SEPARATOR = re.compile(r"\s*(?:,\s*(?:and\s+)?|\band\s+|&\s*)", re.IGNORECASE)
DEPENDENCY_NONMEMBER_PREFIX = re.compile(r"\s*\b(?:and\s+)?(?:see|unrelated)\s+", re.IGNORECASE)
DEPENDENCY_LEAD_GAP = re.compile(r"\s+(?:(?:and\s+)?now|previously)\s+", re.IGNORECASE)
DEPENDENCY_HEAD = re.compile(
    r"(?:\b(?:heads?|ending\s+at|ends\s+at|currently\s+at|tip)|(?<=[(\[{])at)\b"
    r"(?:[\s:(=]|\b(?:commit|sha|is|now|at)\b)*([0-9a-f]{7,40})\b",
    re.IGNORECASE,
)
DEPENDENCY_ANNOTATION = re.compile(
    r"\s*(?:[:,|\u2013\u2014-]\s*)?(?:[a-z]+\s+)*(?:\([^()\[\]#&;]*"
    + DEPENDENCY_HEAD.pattern
    + r"[^()\[\]#&;]*\)+|\[[^\[\]#&;]*"
    + DEPENDENCY_HEAD.pattern
    + r"[^\[\]#&;]*\]|"
    + DEPENDENCY_HEAD.pattern
    + r"\)*)",
    re.IGNORECASE,
)
SENTENCE_BREAK = re.compile(r"[.!?]\s|;")
CLAUSE_BREAK = re.compile(r"[;,|()]|\.\s")
# The only link targets that are read as a pull: no escape, entity, percent sign or dot segment.
PULL_TARGET = re.compile(
    r"((?:https?:)?//(?:\[[0-9a-f:.]++\](?::[0-9]*+)?|[\w.:-]++)(?:/[\w.-]++)*/"
    r"|/(?:[\w.-]++/)*|\.\./)"
    r"(?:pulls?|issues)/([0-9]{1,18})(?:/(?:files|changes|commits?|checks)(?:/[0-9a-f]++)?)?/?"
    r"(?:\?[\w=&.-]*+)?(?:#[\w.-]*+)?",
    re.ASCII | re.IGNORECASE,
)
PORT = re.compile(r":([0-9]*+)$", re.ASCII)
DEFAULT_PORTS = {"http:": "80", "https:": "443"}
# The sign of a quote at a line start, also behind the markers of list items.
QUOTE_SIGN = re.compile(r"\s*(?:(?:[-*+]|\d{1,9}[.)])\s+)*>")
LINE_BREAK = re.compile(r"\r\n?|\n")
# Marks that stay in rendered text because a space or word stands next to them. A star or backtick
# before a word still parts it from the text in front.
WORD_MARK = re.compile(r"[*`](?=\w)")
MARKS = re.compile(r"[*`]|(?<!\w)__(?=[^\s_])|(?<=[^\s_])__(?!\w)")
# Stands in a line for a raw tag or comment. _show replaces it in the text it reads.
TAG = "\ud801"
# The parts of a claim in their order, at least as wide as what the readers below accept in a line
# whose tags and square brackets are dropped. A space stands for any number of spaces, N for a
# digit and H for a hex digit.
CLAIM_PARTS = (
    ("depends on", "stacked on", "builds on", "based on", "on top of"),
    ("#N", "pr N", "pull request N"),
    ("H" * 7,),
)
CLAIM_SIGNS = {"N": "0123456789", "H": "0123456789abcdef"}
# Letters that a pattern without regard to case takes for a plain one; square brackets are dropped.
FOLDED = str.maketrans("\u017f\u0131\u0130", "sii", "[]")
# A reference in brackets that no definition turns into a link.
UNLINKED = re.compile(r"\[([^\[\]\n]*)\](?:\[[^\[\]\n]*\])?")
# A deeper block is dropped by the parser, so a text that comes close is refused.
MAX_NESTING = 100
# The most inline tokens of one block; each of them needs at least one character of the text.
MAX_INLINE_TOKENS = 1_000_000
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
HISTORY_WORDS = re.compile(r"\b(previous|prior|earlier|former|old)\b", re.IGNORECASE)
# A dependency or a head is old when only words of these lists follow the history word.
HISTORY = r"\b(?:previous|previously|prior|earlier|former|formerly|old)\b"
LEAD_HISTORY = re.compile(
    HISTORY + r"(?:[\s:,]|\b(?:dependency|dependencies|it|pull|request|the|this|was|were)\b)*$",
    re.IGNORECASE,
)
HEAD_HISTORY = re.compile(
    HISTORY + r"(?:[\s:,=(\[{]|\b(?:at|base|commit|is|one|series|state|the|version|was)\b)*$",
    re.IGNORECASE,
)
HEX_SHA = re.compile(r"[0-9a-fA-F]{40}")
BRACKET_PAIRS: dict[str, str] = {"(": ")", "[": "]", "{": "}"}
MAX_DEPENDENCIES = 8


def _step_fence(line: str, fence: tuple[str, int] | None) -> tuple[tuple[str, int] | None, bool]:
    """Update CommonMark fence state for one line and report whether to skip it."""
    match = FENCE.match(line)
    if fence is None:
        if match is None:
            return None, False
        run, rest = match.group(1), match.group(2)
        if run[0] == "~" or "`" not in rest:
            return (run[0], len(run)), True
        return None, False
    open_char, open_len = fence
    if (
        match is not None
        and match.group(1)[0] == open_char
        and len(match.group(1)) >= open_len
        and not match.group(2).strip()
    ):
        return None, True
    return fence, True


def _line_claims(line: str) -> list[str]:
    """Extract base-commit hex claims from one non-fenced, non-quoted line."""
    claims: list[str] = []
    prev_end = 0
    for match in BASE_CLAIM.finditer(line):
        clause_start = prev_end
        for sep in CLAUSE_BREAK.finditer(line, prev_end, match.start()):
            clause_start = sep.end()
        if HISTORY_WORDS.search(line, clause_start, match.start()) is None:
            claims.append(match.group(1).lower())
        prev_end = match.end()
    return claims


def _claim_line_numbers(lines: list[str]) -> Iterator[int]:
    """Yield the indexes of lines outside CommonMark fences and block quotes."""
    fence: tuple[str, int] | None = None
    for index, line in enumerate(lines):
        fence, skipped = _step_fence(line, fence)
        if not skipped and not line.lstrip().startswith(">"):
            yield index


def find_base_claims(text: str) -> list[str]:
    """Return lowercased base-commit hex claims outside fences, quotes and history clauses."""
    lines = LINE_BREAK.split(text)
    return [claim for index in _claim_line_numbers(lines) for claim in _line_claims(lines[index])]


def _dependency_bracket_depths(sentence: str) -> list[int]:
    """Return bracket depth immediately before each sentence index in one bounded pass."""
    depths = [0] * (len(sentence) + 1)
    stack: list[str] = []
    for index, char in enumerate(sentence):
        depths[index] = len(stack)
        if char in BRACKET_PAIRS:
            stack.append(char)
        elif stack and char == BRACKET_PAIRS[stack[-1]]:
            stack.pop()
    depths[len(sentence)] = len(stack)
    return depths


def _dependency_prose_break(sentence: str, depths: list[int], index: int) -> bool:
    """Report whether an index is a depth-zero prose clause or list boundary."""
    if index >= len(sentence) or depths[index] != 0:
        return False
    char = sentence[index]
    if char in ",;|":
        return True
    return char == "." and index + 1 < len(sentence) and sentence[index + 1].isspace()


def _dependency_clause_start(
    sentence: str, depths: list[int], start: int, end: int, fallback: int = 0
) -> int:
    """Return the last depth-zero prose boundary in a range or the supplied fallback."""
    clause_start = fallback
    for index in range(start, end):
        if _dependency_prose_break(sentence, depths, index):
            clause_start = index + 1 if sentence[index] != "." else index + 2
    return clause_start


def _dependency_bracket_extent(sentence: str, depths: list[int], open_index: int, end: int) -> int:
    """Return the index after the bracket opened at open_index, or end when unclosed."""
    if open_index >= end or sentence[open_index] not in BRACKET_PAIRS:
        return end
    base_depth = depths[open_index]
    for cursor in range(open_index + 1, end + 1):
        if depths[cursor] == base_depth:
            return cursor
    return end


def _dependency_head_clause_start(
    sentence: str, depths: list[int], scope_start: int, head_index: int, depth: int
) -> int:
    """Return the start of the depth-local clause holding head_index."""
    clause_start = scope_start
    for index in range(scope_start, head_index):
        if depths[index] == depth and sentence[index] in ",;":
            clause_start = index + 1
    return clause_start


def _dependency_open_text(sentence: str, depths: list[int], start: int, head_index: int) -> str:
    """Return the text that can qualify a head: after an earlier head, without closed brackets."""
    for earlier in DEPENDENCY_HEAD.finditer(sentence, start, head_index):
        start = earlier.end()
    kept = []
    lowest = depths[head_index]
    for index in range(head_index - 1, start - 1, -1):
        lowest = min(lowest, depths[index])
        if depths[index] == lowest:
            kept.append(sentence[index])
    return "".join(reversed(kept))


def _dependency_head_scope_start(
    sentence: str, depths: list[int], reference_end: int, head_index: int
) -> int:
    """Return the search start for history in the scope that owns head_index."""
    head_depth = depths[min(head_index, len(sentence))]
    if head_depth != 0:
        return reference_end
    index = reference_end
    for _ in range(head_index - reference_end + 1):
        if index >= head_index:
            break
        if sentence[index] in BRACKET_PAIRS:
            index = _dependency_bracket_extent(sentence, depths, index, head_index)
            continue
        if sentence[index].isspace() or sentence[index] in ",;|":
            index += 1
            continue
        break
    return index


def _dependency_head_is_historical(
    sentence: str,
    depths: list[int],
    reference: re.Match[str],
    head: re.Match[str],
    reference_clause_start: int,
) -> bool:
    """Check history in the reference lead and the clause at the head marker's depth."""
    head_index = head.start()
    reference_lead = sentence[reference_clause_start : reference.start()]
    if LEAD_HISTORY.search(reference_lead):
        return True
    head_depth = depths[min(head_index, len(sentence))]
    scope_start = _dependency_head_scope_start(sentence, depths, reference.end(), head_index)
    clause_start = _dependency_head_clause_start(
        sentence, depths, scope_start, head_index, head_depth
    )
    clause = _dependency_open_text(sentence, depths, clause_start, head_index)
    return HEAD_HISTORY.search(clause) is not None


def _dependency_member_end(sentence: str, depths: list[int], start: int, end: int) -> int:
    """Consume annotation heads without crossing depth-zero member separators."""
    cursor = start
    for _ in range(end - start + 1):
        separator = DEPENDENCY_SEPARATOR.match(sentence, cursor, end)
        if separator is not None and _dependency_prose_break(sentence, depths, separator.start()):
            break
        annotation = DEPENDENCY_ANNOTATION.match(sentence, cursor, end)
        if annotation is None:
            break
        cursor = annotation.end()
    return cursor


def _sentence_member_numbers(sentence: str) -> str:
    """Format each member reference number in a sentence once in appearance order."""
    numbers = dict.fromkeys(match.group(1) for match in DEPENDENCY_MEMBER.finditer(sentence))
    return ", ".join(f"#{number}" for number in numbers)


def _dependency_sentence_error(sentence: str, subject: str, fix: str) -> ValueError:
    """Build an ambiguity error naming every sentence member and one repair clause."""
    numbers = _sentence_member_numbers(sentence)
    return ValueError(f"ambiguous dependency {subject} for {numbers}: {fix}")


def _dependency_attribution_error(sentence: str) -> ValueError:
    """Name sentence references when a head or hidden member cannot be safely attributed."""
    numbers = _sentence_member_numbers(sentence)
    return ValueError(
        f"ambiguous dependency heads for {numbers}: unpaired head or hidden member; "
        "write the head right after each reference or one dependency per sentence"
    )


def _dependency_list_lead_historical(
    sentence: str,
    depths: list[int],
    first: re.Match[str],
    lead_start: int,
    end: int | None = None,
) -> bool:
    """Return whether list history appears right before the first lead words."""
    _ = depths
    window = len(sentence) if end is None else end
    lead = sentence[lead_start : min(first.start(), window)]
    return LEAD_HISTORY.search(lead) is not None


def _dependency_lead_annotation_end(
    sentence: str, depths: list[int], member_start: int, end: int
) -> int:
    """Return the furthest bracketed annotation end before prose or a depth-zero member."""
    cursor = member_start
    for index in range(member_start, end):
        if _dependency_prose_break(sentence, depths, index):
            return cursor
        if depths[index] == 0 and DEPENDENCY_MEMBER.match(sentence, index, end) is not None:
            return cursor
        if sentence[index] in BRACKET_PAIRS:
            cursor = max(cursor, _dependency_bracket_extent(sentence, depths, index, end))
    return cursor


def _dependency_separated_member(
    sentence: str, depths: list[int], start: int, end: int
) -> re.Match[str] | None:
    """Return the member after the next depth-zero list separator, or None on prose."""
    for separator in DEPENDENCY_SEPARATOR.finditer(sentence, start, end):
        if depths[separator.start()] != 0:
            continue
        return DEPENDENCY_MEMBER.match(sentence, separator.end(), end)
    return None


def _reject_hidden_dependency_members(
    sentence: str,
    depths: list[int],
    members: list[tuple[re.Match[str], int]],
    end: int,
) -> None:
    """Reject unparsed members hidden inside parsed member annotations."""
    first = members[0][0]
    parsed_starts = {reference.start() for reference, _ in members[1:]}
    for member in DEPENDENCY_MEMBER.finditer(sentence, first.end(), end):
        if member.start() in parsed_starts or member.start() <= first.start():
            continue
        if depths[member.start()] == 0:
            continue
        raise _dependency_attribution_error(sentence)


def _dependency_nonmember_introducer(sentence: str, start: int, end: int) -> bool:
    """Report whether clause text before a later reference is an allowed introducer."""
    return DEPENDENCY_NONMEMBER_PREFIX.fullmatch(sentence, start, end) is not None


def _is_repeat_dependency_member(
    sentence: str, member: re.Match[str], member_numbers: set[int], end: int, fix: str
) -> bool:
    """Accept a headless repeat of a listed member and reject a repeat with a head."""
    if int(member.group(1)) not in member_numbers:
        return False
    if _dependency_member_heads(sentence, member, end):
        raise _dependency_sentence_error(sentence, "references", fix)
    return True


def _reject_unlisted_later_references(
    sentence: str,
    depths: list[int],
    members: list[tuple[re.Match[str], int]],
    bounds: tuple[int, int],
    lead_historical: bool,
) -> None:
    """Reject later window references on current leads unless allow-listed."""
    if lead_historical:
        return
    floor, end = bounds
    member_numbers = {int(reference.group(1)) for reference, _ in members}
    fix = "write the head right after its reference or one dependency per sentence"
    chain_end: int | None = None
    for member in DEPENDENCY_MEMBER.finditer(sentence, floor, end):
        if depths[member.start()] != 0:
            raise _dependency_sentence_error(sentence, "references", fix)
        if _is_repeat_dependency_member(sentence, member, member_numbers, end, fix):
            chain_end = None
            continue
        if chain_end is not None and DEPENDENCY_SEPARATOR.fullmatch(
            sentence, chain_end, member.start()
        ):
            chain_end = member.end()
            continue
        clause_start = _dependency_clause_start(sentence, depths, floor, member.start(), floor)
        if not _dependency_nonmember_introducer(sentence, clause_start, member.start()):
            raise _dependency_sentence_error(sentence, "references", fix)
        chain_end = member.end()


def _dependency_member_heads(
    sentence: str, reference: re.Match[str], end: int
) -> list[re.Match[str]]:
    """Attribute heads to their nearest preceding reference, including nonmembers."""
    following = DEPENDENCY_MEMBER.search(sentence, reference.end(), end)
    stop = following.start() if following else end
    return list(DEPENDENCY_HEAD.finditer(sentence, reference.end(), stop))


def _widened_head_gap_allowed(sentence: str, own_end: int, head_start: int) -> bool:
    """Report whether text from a single member's annotation end to a head lacks digits."""
    gap = DEPENDENCY_HEAD.sub("", sentence[own_end:head_start])
    return not any("0" <= char <= "9" for char in gap)


def _reject_ambiguous_member_heads(
    sentence: str,
    own_ends: list[int],
    current: list[list[re.Match[str]]],
) -> None:
    """Reject multiple distinct current heads per member or digit-bearing single-member gaps."""
    fix = "write the head right after its reference or one dependency per sentence"
    for member_heads in current:
        if len({head.group(1).lower() for head in member_heads}) > 1:
            raise _dependency_sentence_error(sentence, "heads", fix)
    if len(own_ends) == 1:
        own_end = own_ends[0]
        for head in current[0]:
            if head.start() > own_end and not _widened_head_gap_allowed(
                sentence, own_end, head.start()
            ):
                raise _dependency_sentence_error(sentence, "heads", fix)


def _reject_unpaired_dependency_heads(
    sentence: str,
    depths: list[int],
    members: list[tuple[re.Match[str], int]],
    own_ends: list[int],
    list_bounds: tuple[int, int],
) -> None:
    """Reject current member-owned heads outside the shared annotation grammar."""
    list_end, _ = list_bounds
    heads = [_dependency_member_heads(sentence, reference, list_end) for reference, _ in members]
    current = _current_dependency_heads(sentence, depths, members, heads, list_bounds)
    for (_, member_end), member_heads in zip(members, current, strict=True):
        for head in member_heads:
            if head.end() > member_end:
                raise ValueError(
                    f"{_dependency_attribution_error(sentence)}: {head.group(1).lower()}"
                )
    _reject_ambiguous_member_heads(sentence, own_ends, current)


def _dependency_lead_gap_allowed(gap: str) -> bool:
    """Report whether text from clause start to a later lead verb is allow-listed."""
    return DEPENDENCY_LEAD_GAP.fullmatch(gap) is not None


def _dependency_next_lead_start(
    sentence: str, depths: list[int], prev_floor: int, reference: re.Match[str]
) -> int:
    """Validate a later lead's depth and clause gap and return its history-window start."""
    fix = "write one dependency per sentence"
    if depths[reference.start()] != 0:
        raise _dependency_sentence_error(sentence, "leads", fix)
    lead_start = _dependency_clause_start(
        sentence, depths, prev_floor, reference.start(), prev_floor
    )
    if not _dependency_lead_gap_allowed(sentence[lead_start : reference.start()]):
        raise _dependency_sentence_error(sentence, "leads", fix)
    return lead_start


def _split_claim_sentences(line: str) -> list[str]:
    """Split a claim line only at depth-zero sentence breaks."""
    depths = _dependency_bracket_depths(line)
    sentences: list[str] = []
    start = 0
    for match in SENTENCE_BREAK.finditer(line):
        if depths[match.start()] == 0:
            sentences.append(line[start : match.start()])
            start = match.end()
    sentences.append(line[start:])
    return sentences


def _reject_bracketed_sentence_break(
    sentence: str, depths: list[int], floor: int, list_end: int, lead_start: int
) -> None:
    """Reject a sentence break in a bracket opened before the list's last annotation or head."""
    heads = DEPENDENCY_HEAD.finditer(sentence, floor, list_end)
    owned_end = max([floor, *(head.end() for head in heads)])
    opened = lead_start
    breaks = {match.start() for match in SENTENCE_BREAK.finditer(sentence)}
    for index in range(lead_start, list_end):
        if depths[index] == 0:
            opened = index
        elif index in breaks and opened < owned_end:
            raise _dependency_sentence_error(
                sentence, "annotation", "write no sentence break inside the annotation"
            )


def _parse_dependency_members(
    sentence: str, depths: list[int], first: re.Match[str], list_end: int
) -> list[tuple[re.Match[str], int]]:
    """Parse separator-joined list members and their own supported annotation ends."""
    reference = first
    members: list[tuple[re.Match[str], int]] = []
    for _ in range(list_end - reference.end() + 1):
        member_end = _dependency_member_end(sentence, depths, reference.end(), list_end)
        members.append((reference, member_end))
        separator = DEPENDENCY_SEPARATOR.match(sentence, member_end, list_end)
        following = (
            DEPENDENCY_MEMBER.match(sentence, separator.end(), list_end)
            if separator is not None and depths[separator.start()] == 0
            else None
        )
        if following is None:
            break
        reference = following
    return members


def _dependency_list_floor(
    sentence: str,
    depths: list[int],
    members: list[tuple[re.Match[str], int]],
    list_end: int,
) -> int:
    """Return the end of the last member's annotation and bracket extent."""
    first_bracket = _dependency_lead_annotation_end(sentence, depths, members[0][0].end(), list_end)
    last_bracket = _dependency_lead_annotation_end(sentence, depths, members[-1][0].end(), list_end)
    return max(members[-1][1], first_bracket, last_bracket)


def _validate_dependency_list(
    sentence: str,
    depths: list[int],
    members: list[tuple[re.Match[str], int]],
    bounds: tuple[int, int, int],
) -> None:
    """Validate hidden members, later references and current head attribution for one list."""
    floor, list_end, lead_start = bounds
    lead_historical = _dependency_list_lead_historical(
        sentence, depths, members[0][0], lead_start, list_end
    )
    if lead_historical:
        return
    own_ends = [member_end for _, member_end in members]
    _reject_hidden_dependency_members(sentence, depths, members, floor)
    _reject_unlisted_later_references(sentence, depths, members, (floor, list_end), lead_historical)
    widened = [(members[0][0], list_end)] if len(members) == 1 else members
    _reject_unpaired_dependency_heads(sentence, depths, widened, own_ends, (list_end, lead_start))


def _dependency_lists(
    sentence: str, depths: list[int] | None = None
) -> Iterator[tuple[list[tuple[re.Match[str], int]], int, int]]:
    """Yield grammar spans, rejecting unlisted continuations and unpaired heads."""
    if depths is None:
        depths = _dependency_bracket_depths(sentence)
    references = list(DEPENDENCY_REFERENCE.finditer(sentence))
    prev_floor = 0
    for index, first in enumerate(references):
        list_end = references[index + 1].start() if index + 1 < len(references) else len(sentence)
        lead_start = (
            _dependency_clause_start(sentence, depths, 0, first.start())
            if index == 0
            else _dependency_next_lead_start(sentence, depths, prev_floor, first)
        )
        members = _parse_dependency_members(sentence, depths, first, list_end)
        floor = _dependency_list_floor(sentence, depths, members, list_end)
        _reject_bracketed_sentence_break(sentence, depths, floor, list_end, lead_start)
        _validate_dependency_list(sentence, depths, members, (floor, list_end, lead_start))
        if len(members) == 1:
            members[0] = (members[0][0], list_end)
        prev_floor = floor
        yield members, list_end, lead_start


def _reject_ambiguous_dependency_list(
    sentence: str,
    members: list[tuple[re.Match[str], int]],
    heads: list[list[re.Match[str]]],
    current: list[list[re.Match[str]]],
) -> None:
    """Reject a lone trailing current head that could belong to one member or the list."""
    if len(members) > 1 and current[-1] and not any(heads[:-1]):
        numbers = _sentence_member_numbers(sentence)
        prefix = current[-1][0].group(1).lower()
        raise ValueError(
            f"ambiguous dependency heads for {numbers}: {prefix}; "
            "write the head right after each reference or one dependency per sentence"
        )


def _dependency_list_history(
    sentence: str,
    depths: list[int],
    first: re.Match[str],
    list_bounds: tuple[int, int],
) -> tuple[int, bool]:
    """Locate the lead clause and judge history shared by every list member."""
    list_end, lead_start = list_bounds
    historical = _dependency_list_lead_historical(sentence, depths, first, lead_start, list_end)
    return lead_start, historical


def _current_dependency_heads(
    sentence: str,
    depths: list[int],
    members: list[tuple[re.Match[str], int]],
    heads: list[list[re.Match[str]]],
    list_bounds: tuple[int, int],
) -> list[list[re.Match[str]]]:
    """Filter member heads through unchanged clause history before ambiguity judgement."""
    first = members[0][0]
    lead_start, historical = _dependency_list_history(sentence, depths, first, list_bounds)
    current = []
    for (reference, _), member_heads in zip(members, heads, strict=True):
        clause_start = lead_start if reference is first else reference.start()
        current.append(
            [
                head
                for head in member_heads
                if not historical
                and not _dependency_head_is_historical(
                    sentence, depths, reference, head, clause_start
                )
            ]
        )
    return current


def _dependency_list_claims(
    sentence: str,
    depths: list[int],
    members: list[tuple[re.Match[str], int]],
    list_bounds: tuple[int, int],
) -> list[tuple[int, str | None]]:
    """Pair nearest-reference member heads, judging history before ambiguity."""
    list_end, lead_start = list_bounds
    if _dependency_list_lead_historical(sentence, depths, members[0][0], lead_start, list_end):
        return []
    heads = [_dependency_member_heads(sentence, reference, list_end) for reference, _ in members]
    current = _current_dependency_heads(sentence, depths, members, heads, list_bounds)
    _reject_ambiguous_dependency_list(sentence, members, heads, current)
    claims: list[tuple[int, str | None]] = []
    for (reference, _), member_heads in zip(members, current, strict=True):
        number = int(reference.group(1))
        if number == 0:
            continue
        if len(members) > 1:
            claims.append((number, None))
        claims.extend((number, head.group(1).lower()) for head in member_heads)
    return claims


def _sentence_dependencies(sentence: str) -> list[tuple[int, str | None]]:
    """Extract list members and their own heads, raising ValueError for ambiguous lists."""
    depths = _dependency_bracket_depths(sentence)
    return [
        claim
        for members, list_end, lead_start in _dependency_lists(sentence, depths)
        for claim in _dependency_list_claims(sentence, depths, members, (list_end, lead_start))
    ]


def _check_dependency_count(records: list[tuple[int, str | None]]) -> None:
    """Reject more distinct members that name a head, each costing a fetch, than the limit."""
    if len({number for number, head in records if head is not None}) > MAX_DEPENDENCIES:
        raise ValueError(f"more than {MAX_DEPENDENCIES} dependency PRs with a named head")


class _RawHtml(HTMLParser):
    """The text with a sign for each tag, the comments and the link state of a piece of HTML."""

    def __init__(self, html: str, *, is_open: bool, tags_in_text: bool) -> None:
        """Read html after a given state; tags_in_text reads tags in a title or script too."""
        super().__init__()
        self.is_open = is_open
        self.tags_in_text = tags_in_text
        self.texts: list[str] = []
        self.comments: list[str] = []
        # A browser ends a CDATA section at the first ">", like any other declaration.
        # The next tag of the page ends one that is cut off here.
        self.feed(html.replace("<![", "<! ") + ">")
        self.close()

    def set_cdata_mode(self, *args: object, **kwargs: object) -> None:
        """Start to read tags as text, as a browser does in a title or script."""
        if not self.tags_in_text:
            super().set_cdata_mode(*args, **kwargs)

    def handle_data(self, data: str) -> None:
        """Keep the text."""
        self.texts.append(data)

    def handle_comment(self, data: str) -> None:
        """Keep the text of the comment."""
        self.texts.append(TAG)
        self.comments.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Open a link at a link tag with an address; a named anchor ends an open link."""
        self.texts.append(TAG)
        if tag == "a":
            self.is_open = any(name == "href" for name, _value in attrs)

    # A browser ignores the slash of <a href="x"/>, so the link stays open.
    handle_startendtag = handle_starttag

    def handle_endtag(self, tag: str) -> None:
        """End the open link."""
        self.texts.append(TAG)
        if tag == "a":
            self.is_open = False

    def text(self) -> str:
        """Return the text on one line, without the character that __init__ adds."""
        return "".join(self.texts).removesuffix(">").replace("\n", " ")


def _raw_readings(html: str, *, is_open: bool) -> list[_RawHtml]:
    """Read HTML both ways: a forge shows a title or script as HTML or as text."""
    return [_RawHtml(html, is_open=is_open, tags_in_text=tags) for tags in (True, False)]


@dataclasses.dataclass(frozen=True, slots=True)
class _Piece:
    """An inline token with the first and last source line of its text."""

    token: Token
    first: int
    last: int
    in_image: bool

    def content_outside(self, quoted: list[bool]) -> str:
        """Return the content, without its quoted lines when other lines continue it."""
        flags = quoted[self.first : self.last + 1]
        source = self.token.meta.get("source", self.token.content).split("\n")
        if len(source) != len(flags) or not any(flags):
            return self.token.content
        kept = [line for line, flag in zip(source, flags, strict=True) if not flag]
        return "\n".join(kept).strip("`")

    def is_raw(self) -> bool:
        """Report whether this is a raw tag or comment outside an image description."""
        return self.token.type == "html_inline" and not self.in_image

    def note(self, quoted: list[bool]) -> str:
        """Return the lines of a comment, and nothing for any other token."""
        is_comment = self.is_raw() and self.token.content.startswith("<!--")
        return self.content_outside(quoted) if is_comment else ""

    def text(self, quoted: list[bool]) -> str:
        """Return the shown text, with a sign for a raw tag or comment.

        A browser can end a comment or declaration before the parser does and show the rest.
        """
        if self.is_raw():
            return TAG + _RawHtml(self.token.content, is_open=False, tags_in_text=True).text()
        if self.token.type in ("softbreak", "hardbreak"):
            return "\n"
        content = self.content_outside(quoted).replace("\n", " ")
        return MARKS.sub("", WORD_MARK.sub(" ", content)) if self.token.type == "text" else content


def _pieces(tokens: list[Token]) -> list[_Piece]:
    """Return the inline tokens with their source lines, an image as those of its description.

    Raises ValueError for more than MAX_INLINE_TOKENS tokens.
    """
    pieces = []
    line = images = 0
    starts: list[int] = []
    pending = tokens[::-1]
    for _ in range(MAX_INLINE_TOKENS + 1):
        if not pending:
            return pieces
        token = pending.pop()
        if token.type == "image":
            end = dataclasses.replace(token, type="image_close", content="", children=None)
            pending += [end, *reversed(token.children or [])]
            images += 1
        first = line
        if token.type in ("image", "link_open"):
            starts.append(line)
        elif token.type in ("image_close", "link_close"):
            line = starts.pop() + token.meta.get("breaks", 0)
            images -= token.type == "image_close"
        elif token.type in ("softbreak", "hardbreak"):
            line += 1
        elif token.type == "html_inline":
            line += token.content.count("\n")
        else:
            line += token.meta.get("breaks", 0)
        if token.type not in ("image", "image_close"):
            pieces.append(_Piece(token, first, line, images > 0))
    raise ValueError(f"more than {MAX_INLINE_TOKENS} inline tokens in one block")


class _Track:
    """Text with the target of the link around each part of it."""

    def __init__(self) -> None:
        """Start without text."""
        self.pieces: list[str] = []
        self.length = 0
        self.starts: list[int] = []
        self.targets: list[str | None] = []

    def add(self, piece: str, target: str | None = None) -> None:
        """Append text with the target of the link around it, or None outside links."""
        self.starts.append(self.length)
        self.targets.append(target)
        self.pieces.append(piece)
        self.length += len(piece)

    def text(self) -> str:
        """Return the text."""
        return "".join(self.pieces)

    def target_at(self, position: int) -> str | None:
        """Return the target of the link around a position, or None without a link."""
        return self.targets[bisect.bisect_right(self.starts, position) - 1]

    def without_brackets(self) -> _Track:
        """Return the track without the brackets around references that are no links."""
        text = self.text()
        kept = []
        start = 0
        for brackets in UNLINKED.finditer(text):
            if DEPENDENCY_MEMBER.fullmatch(brackets.group(1).strip()):
                kept += [(start, brackets.start()), brackets.span(1)]
                start = brackets.end()
        track = _Track()
        for first, last in [*kept, (start, len(text))]:
            places = range(
                bisect.bisect_right(self.starts, first), bisect.bisect_left(self.starts, last)
            )
            cuts = [first, *(self.starts[place] for place in places), last]
            for left, right in itertools.pairwise(cuts):
                if left < right:
                    track.add(text[left:right], self.target_at(left))
        return track


class _Shown:
    """Rendered text of a Markdown document and the lines of its comments."""

    def __init__(self) -> None:
        """Start without text and outside any link."""
        self.body = _Track()
        self.notes: list[str] = []
        # The text of the HTML blocks, once for each reading: a browser can show two on one line.
        self.html = ("", "")
        # The other blocks with a raw tag, and the text of the one that is not ended yet.
        self.raw_blocks: list[str] = []
        self.block: list[str] = []
        self.linked: str | None = None
        self.raw = False

    def add_html(self, html: str, *, is_quoted: bool) -> None:
        """Note the text of an HTML block, once for each reading."""
        readings = _raw_readings(html, is_open=self.raw)
        self.raw = any(reading.is_open for reading in readings)
        if is_quoted:
            return
        as_html, as_text = (TAG + reading.text() for reading in readings)
        self.html = (self.html[0] + as_html, self.html[1] + as_text)
        notes = [
            line for reading in readings for note in reading.comments for line in note.split("\n")
        ]
        self.notes += dict.fromkeys(notes)

    def add_inline(
        self, pieces: list[_Piece], quoted: list[bool], *, in_code: bool = False
    ) -> None:
        """Append the shown text of inline tokens, except what quoted lines hold.

        A raw tag in code is text for a browser, so it opens and ends no link.
        """
        for piece in pieces:
            token = piece.token
            if piece.is_raw() and not in_code:
                readings = _raw_readings(token.content, is_open=self.raw)
                self.raw = any(reading.is_open for reading in readings)
            if token.type == "link_open" and not piece.in_image:
                self.linked = str(token.attrGet("href") or "")
            elif token.type == "link_close" and not piece.in_image:
                self.linked = None
            text = piece.text(quoted)
            if text == "\n" or not all(quoted[piece.first : piece.last + 1] or [False]):
                self.body.add(text, "" if self.raw else self.linked)
                self.block.append(text)
                self.notes += piece.note(quoted).split("\n")

    def end(self, sign: str) -> None:
        """Append the sign behind a table cell, or the line break that ends a block."""
        self.body.add(sign)
        self.block.append(sign)
        if sign == "\n":
            block = "".join(self.block)
            self.block.clear()
            if TAG in block:
                self.raw_blocks.append(block)

    def lines(self) -> list[str]:
        """Return the shown lines and, after them, those of the comments."""
        return [*self.body.text().split("\n"), *self.notes]


def _count_breaks(rule: Callable[[StateInline, bool], bool]) -> Callable[[StateInline, bool], bool]:
    """Return an inline rule that notes what it reads on the last token it adds."""

    def counted(state: StateInline, silent: bool) -> bool:  # noqa: FBT001 - set by the parser.
        """Run the rule and note the breaks in its source, and the source of a code span."""
        start, count = state.pos, len(state.tokens)
        found = rule(state, silent)
        if len(state.tokens) > count:
            token = state.tokens[-1]
            token.meta["breaks"] = state.src.count("\n", start, state.pos)
            if token.type == "code_inline":
                token.meta["source"] = state.src[start : state.pos]
        return found

    return counted


def _markdown_parser() -> MarkdownIt:
    """Return a CommonMark parser with tables, or raise ValueError when it is not installed."""
    try:
        from markdown_it import MarkdownIt, rules_inline  # noqa: PLC0415 - the import can fail.
    except ModuleNotFoundError as error:
        raise ValueError("markdown-it-py is missing: install requirements-dev.txt") from error

    class Parser(MarkdownIt):
        """Keeps each link target as it is written."""

        def normalizeLink(self, url: str) -> str:  # noqa: N802 - the name is the parser's.
            """Return url; an escape added here would hide whether the text has it."""
            return url

    parser = Parser("commonmark", {"maxNesting": MAX_NESTING}).enable("table")
    # These drop the line breaks inside them from the text.
    parser.inline.ruler.at("backticks", _count_breaks(rules_inline.backtick))
    parser.inline.ruler.at("link", _count_breaks(rules_inline.link))
    parser.inline.ruler.at("image", _count_breaks(rules_inline.image))
    return parser


def _shown_lines(content: str, lines: list[str]) -> list[str]:
    """Return the source lines from the first line of content on.

    The parser drops first lines of a paragraph that hold only unusual spaces.
    """
    start = content.split("\n", 1)[0].strip()
    first = next((index for index, line in enumerate(lines) if line.strip().endswith(start)), 0)
    return lines[first:]


def _show(text: str) -> _Shown:
    """Render the text outside fences and quotes, one line for each shown line.

    A line without the quote sign that continues a quoted paragraph is shown.
    """
    parser = _markdown_parser()
    text = LINE_BREAK.sub("\n", text).replace(TAG, "\ufffd")
    source = text.split("\n")
    references: dict[str, object] = {}
    shown = _Shown()
    quotes = 0
    in_row = False

    for token in parser.parse(text, references):
        if token.level >= MAX_NESTING - 2:
            raise ValueError("the text is nested too deeply to read")
        quotes += token.nesting * (token.type in ("blockquote_open", "blockquote_close"))
        if token.type in ("tr_open", "tr_close"):
            in_row = token.nesting > 0
            shown.end("\n")
        if token.type not in ("inline", "html_block", "code_block"):
            continue
        lines = source[slice(*(token.map or (0, 0)))] if quotes else []
        if token.type == "inline":
            lines = _shown_lines(token.content, lines)
        quoted = [QUOTE_SIGN.match(line) is not None for line in lines]
        if token.type == "inline":
            shown.add_inline(_pieces(token.children or []), quoted)
        elif token.type == "html_block":
            shown.add_html(token.content, is_quoted=bool(quoted) and all(quoted))
        else:
            # A list line with a few spaces too many is code for the parser.
            code = parser.parseInline(token.content.removesuffix("\n"), references)
            shown.add_inline(_pieces(code[0].children or []), quoted, in_code=True)
        shown.end("|" if in_row else "\n")
    shown.body = shown.body.without_brackets()
    return shown


def _plain_line_records(plain: str) -> list[tuple[int, str | None]]:
    """Collect the member records of one rendered line without raw tags."""
    return [
        claim
        for sentence in _split_claim_sentences(plain)
        for claim in _sentence_dependencies(sentence)
    ]


def _advance(place: tuple[int, str], char: str) -> set[tuple[int, str]]:
    """Return the places in a claim after one more character.

    A place is the index of a part and what is left of it; nothing left of it stands for the text
    in front of the part.
    """
    part, left = place
    found = set() if left else {place}
    for rest in (left,) if left else CLAIM_PARTS[part]:
        if rest[0] == " " and char.isspace():
            found.add((part, rest))
        needed = rest.removeprefix(" ")
        if char in CLAIM_SIGNS.get(needed[0], needed[0]):
            found.add((part, needed[1:]) if needed[1:] else (part + 1, ""))
    return found


def _may_claim(block: str) -> bool:
    """Report whether a line with a raw tag may show the parts of a claim.

    Any text between two tags of the block may be hidden, so a part that is begun at one tag can
    go on at each later one.
    """
    at_tags: set[tuple[int, str]] = set()
    for line in block.translate(FOLDED).lower().split("\n"):
        if TAG not in line:
            continue
        places: set[tuple[int, str]] = set()
        for char in line:
            if char == TAG:
                at_tags |= places
                places = set(at_tags)
                continue
            places = {after for place in {*places, (0, "")} for after in _advance(place, char)}
            if (len(CLAIM_PARTS), "") in places:
                return True
    return False


def _refuse_raw_claims(blocks: list[str]) -> None:
    """Raise ValueError for a block with a raw tag that may show a claim."""
    for block in blocks:
        if _may_claim(block):
            shown = " ".join(block.replace(TAG, " ").split())
            raise ValueError(
                "write the dependency without raw HTML, in a paragraph of its own: " + shown[:200]
            )


def _dependency_records(text: str) -> list[tuple[int, str | None]]:
    """Collect bounded member records of the rendered text, rejecting ambiguous lists."""
    shown = _show(text)
    _refuse_raw_claims([*shown.raw_blocks, *dict.fromkeys(shown.html)])
    records = [claim for line in shown.lines() for claim in _plain_line_records(line)]
    _check_dependency_count(records)
    return records


def find_dependency_claims(text: str) -> list[tuple[int, str]]:
    """Return members' own nonhistorical heads; raise ValueError on ambiguity or excess."""
    return [(number, head) for number, head in _dependency_records(text) if head is not None]


def _plain_address(prefix: str, scheme: str) -> str:
    """Return scheme://host/owner/repo/ in one spelling, without a default port.

    scheme counts for a prefix that names none.
    """
    given, _, place = prefix.casefold().partition("//")
    authority, _, path = place.partition("/")
    scheme = given or scheme
    host, *digits = PORT.split(authority)[:2]
    # Port 0443 is 443, and port 000 is 0.
    port = "".join(digits).lstrip("0") or "".join(digits)[:1]
    port = "" if port in {"", DEFAULT_PORTS[scheme]} else f":{port}"
    if host.startswith("["):
        # A literal that is no address stays as written and equals only the same text.
        with contextlib.suppress(ValueError):
            host = f"[{ipaddress.IPv6Address(host[1:-1]).compressed}]"
    return f"{scheme}//{host}{port}/{path}"


def _pull_repository(payload: dict[str, object]) -> str | None:
    """Return the repository address from html_url, None without one, "" for an unusable one."""
    url = payload.get("html_url")
    if url is None:
        return None
    match = PULL_TARGET.fullmatch(url) if isinstance(url, str) else None
    prefix = match.group(1) if match else ""
    if prefix.partition("//")[0].lower() not in DEFAULT_PORTS:
        return ""
    return _plain_address(prefix, "")


def _is_foreign(prefix: str, repository: str | None) -> bool:
    """Report whether a link prefix names another repository than ours; http is as https."""
    if not repository or prefix == "../":
        return False
    scheme, _, place = repository.partition("//")
    if "//" in prefix:
        return _plain_address(prefix, scheme).partition("//")[2] != place
    return prefix.casefold() != "/" + place.partition("/")[2]


def _link_fault(number: int, target: str, repository: str | None) -> str | None:
    """Return why a link target does not surely open the shown number, or None when it does."""
    pull = PULL_TARGET.fullmatch(target)
    if pull is None:
        return f"#{number}: write its link as [#{number}](../pulls/{number})"
    if int(pull.group(2)) != number:
        return f"#{number} links to #{int(pull.group(2))}: {target}"
    if repository == "" and pull.group(1) != "../":
        return (
            f"#{number}: the html_url of the pull JSON is no pull address to compare {target} with"
        )
    if _is_foreign(pull.group(1), repository):
        return f"#{number} links to #{number} in another repository: {target}"
    return None


def _blank_wrong_members(
    track: _Track, plain: str, repository: str | None
) -> tuple[str, dict[int, str]]:
    """Write #0 for each member whose link opens another pull; also return why, by number.

    plain is the text of the track with one character for each of its characters.
    """
    wrong: dict[int, str] = {}

    def blanked(member: re.Match[str]) -> str:
        """Return the member unchanged, or numbered 0 when a link on a digit is wrong."""
        number = int(member.group(1))
        targets = {track.target_at(place) for place in range(*member.span(1))} - {None}
        faults = [_link_fault(number, target, repository) for target in sorted(targets)]
        fault = next(filter(None, faults), None)
        if fault is None:
            return member.group(0)
        wrong.setdefault(number, fault)
        return member.group(0).removesuffix(member.group(1)) + "0"

    return DEPENDENCY_MEMBER.sub(blanked, plain), wrong


def _claims_or_none(plain: str) -> list[tuple[int, str]] | None:
    """Return the claims of a rendered line, or None when they are ambiguous."""
    try:
        return [(number, head) for number, head in _plain_line_records(plain) if head is not None]
    except ValueError:
        return None


def _check_text_links(label: str, text: str, repository: str | None) -> None:
    """Raise ValueError for a wrong link on a claimed number of one text.

    Links count only when blanking their wrong members changes the claims read from the line.
    """
    track = _show(text).body
    plain = track.text()
    blanked, wrong = _blank_wrong_members(track, plain, repository)
    for before, after in zip(plain.split("\n"), blanked.split("\n"), strict=True):
        claims = _claims_or_none(before) if wrong and before != after else None
        if not claims or _claims_or_none(after) == claims:
            continue
        claimed = {number for number, _ in claims}
        reasons = [reason for number, reason in wrong.items() if number in claimed]
        raise ValueError(f"{label}: " + "; ".join(reasons))


def _check_claim_links(targets: list[tuple[str, str]], repository: str | None) -> None:
    """Raise ValueError when a claimed number links to a pull other than the one read for it."""
    for label, text in targets:
        _check_text_links(label, text, repository)


def stale_claims(text: str, merge_base: str) -> list[str]:
    """Return base claims in text that are not a prefix of merge_base."""
    normalized = merge_base.lower()
    return [claim for claim in find_base_claims(text) if not normalized.startswith(claim)]


def _validate_options(args: argparse.Namespace) -> None:
    """Reject option combinations and --head values outside the CLI contract."""
    if args.pull_json is None:
        if args.live_body:
            raise ValueError("--live-body requires --pull-json")
        if args.head is not None:
            raise ValueError("--head requires --pull-json")
    if args.head is not None and HEX_SHA.fullmatch(args.head) is None:
        raise ValueError("--head must be a full 40-hex commit id")


def _read_pull_payload(path_or_dash: str) -> dict[str, object]:
    """Load and type-check the pull-request JSON object from a path or stdin."""
    raw = (
        sys.stdin.read() if path_or_dash == "-" else Path(path_or_dash).read_text(encoding="utf-8")
    )
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("pull JSON must be an object")
    return payload


def _check_pull_head(payload: dict[str, object], expected_head: str | None) -> str | None:
    """Verify pull JSON head.sha against expected_head, returning a mismatch message."""
    if expected_head is None:
        return None
    head = payload.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    if not isinstance(sha, str) or HEX_SHA.fullmatch(sha) is None:
        raise ValueError(f"invalid pull head: {sha!r}")
    actual, wanted = sha.lower(), expected_head.lower()
    if actual != wanted:
        return f"pull head {actual} is not {wanted}"
    return None


def _load_targets(
    args: argparse.Namespace,
) -> tuple[str | None, object, list[tuple[str, str]], str | None]:
    """Read head mismatch, merge base, labelled texts and repository from CLI arguments."""
    _validate_options(args)
    targets: list[tuple[str, str]] = []
    merge_base: object = args.merge_base
    repository: str | None = None
    if args.pull_json is not None:
        payload = _read_pull_payload(args.pull_json)
        mismatch = _check_pull_head(payload, args.head)
        if mismatch is not None:
            return mismatch, None, [], None
        repository = _pull_repository(payload)
        merge_base = payload.get("merge_base")
        if args.live_body:
            body = payload.get("body")
            if not isinstance(body, str):
                raise ValueError("pull JSON missing string body")
            targets.append(("live PR body", body))
    targets.extend(
        (args.label if args.label is not None else path, Path(path).read_text(encoding="utf-8"))
        for path in args.files
    )
    return None, merge_base, targets, repository


def _build_parser() -> argparse.ArgumentParser:
    """Construct the parser for base checks, dependency heads and dependency listing."""
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--merge-base", metavar="HEX", help="live 40-hex merge base")
    source.add_argument("--pull-json", metavar="PATH", help="pull JSON path or '-' for stdin")
    parser.add_argument(
        "--head",
        metavar="HEX",
        help="require pull JSON head.sha to match full 40-hex HEX exactly (exit 3 on mismatch)",
    )
    parser.add_argument(
        "--live-body",
        action="store_true",
        help="check the pull JSON body field as 'live PR body'",
    )
    parser.add_argument(
        "--label",
        metavar="TEXT",
        help="label every FILE argument as TEXT instead of its path",
    )
    parser.add_argument(
        "--dependency-json",
        action="append",
        default=[],
        metavar="N=PATH",
        help="dependency PR number and pull JSON path (repeatable, no stdin)",
    )
    parser.add_argument(
        "--list-dependencies",
        action="store_true",
        help="list the dependency PRs whose head is named without checking claims",
    )
    parser.add_argument("files", nargs="*", metavar="FILE", help="body file to check")
    return parser


def _dependency_numbers(targets: list[tuple[str, str]]) -> list[int]:
    """List all member numbers, including headless members; reject ambiguity and overflow."""
    records = [record for _, text in targets for record in _dependency_records(text)]
    _check_dependency_count(records)
    return sorted({number for number, _ in records})


def _claimed_numbers(targets: list[tuple[str, str]]) -> list[int]:
    """List the members that name a current head, after judging every member."""
    _dependency_numbers(targets)
    return sorted({number for _, text in targets for number, _ in find_dependency_claims(text)})


def _dependency_option(option: str) -> tuple[int, str]:
    """Parse one positive bounded PR number and non-stdin dependency JSON path."""
    number_text, separator, path = option.partition("=")
    if not separator or re.fullmatch(r"[0-9]{1,7}", number_text) is None:
        raise ValueError(f"invalid --dependency-json N=PATH: {option!r}")
    number = int(number_text)
    if number == 0 or not path or path == "-":
        raise ValueError(f"invalid --dependency-json N=PATH: {option!r}")
    return number, path


def _load_dependencies(options: list[str]) -> dict[int, str]:
    """Validate bounded N=PATH options and load full live dependency heads."""
    if len(options) > MAX_DEPENDENCIES:
        raise ValueError(f"more than {MAX_DEPENDENCIES} --dependency-json options")
    heads: dict[int, str] = {}
    for option in options:
        number, path = _dependency_option(option)
        if number in heads:
            raise ValueError(f"repeated --dependency-json for #{number}")
        payload = _read_pull_payload(path)
        head = payload.get("head")
        sha = head.get("sha") if isinstance(head, dict) else None
        if not isinstance(sha, str) or HEX_SHA.fullmatch(sha) is None:
            raise ValueError(f"invalid dependency pull #{number} head: {sha!r}")
        heads[number] = sha.lower()
    return heads


def _base_diagnostics(targets: list[tuple[str, str]], merge_base: object) -> list[str]:
    """Validate the merge base when needed and format stale base diagnostics."""
    if not any(find_base_claims(text) for _, text in targets):
        return []
    if not isinstance(merge_base, str) or HEX_SHA.fullmatch(merge_base) is None:
        raise ValueError(f"invalid merge base: {merge_base!r}")
    return [
        f"{label}: names base {claim}, the live merge base is {merge_base}"
        for label, text in targets
        for claim in stale_claims(text, merge_base)
    ]


def _dependency_diagnostics(targets: list[tuple[str, str]], heads: dict[int, str]) -> list[str]:
    """Format stale dependency-head diagnostics from validated live heads."""
    return [
        f"{label}: names head {claim} of #{number}, the live head of #{number} is {heads[number]}"
        for label, text in targets
        for number, claim in find_dependency_claims(text)
        if not heads[number].startswith(claim)
    ]


def main(argv: list[str] | None = None) -> int:
    """Check claims or list bounded dependency members, refusing ambiguous heads with rc 2."""
    args = _build_parser().parse_args(argv)
    try:
        mismatch, merge_base, targets, repository = _load_targets(args)
        if mismatch is not None:
            print(mismatch, file=sys.stderr)
            return 3
        numbers = _claimed_numbers(targets)
        _check_claim_links(targets, repository)
        heads = _load_dependencies(args.dependency_json)
        if args.list_dependencies:
            for number in numbers:
                print(number)
            return 0
        for number in numbers:
            if number not in heads:
                raise ValueError(f"missing --dependency-json for #{number}")
        stale = _base_diagnostics(targets, merge_base)
        stale.extend(_dependency_diagnostics(targets, heads))
    except (OSError, UnicodeError, ValueError) as error:
        print(f"base_claims: {error}", file=sys.stderr)
        return 2
    for message in stale:
        print(message, file=sys.stderr)
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
