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
A linked reference with a head is read only as [#N](target), where the target is a
plain address of pull N, relative or in the repository of the pull JSON. Every other
link around it is rejected: a renderer may open another pull than the number shown.
Known limits: a head on another line than its reference, a head after a plain "at",
a head with other words between marker and hex, and a pull of another repository
(owner/repo#N) are not read; nor is a link whose own text holds a bracket or an escape.
A raw HTML link is seen only in the paragraph of the reference. Without html_url in
the pull JSON, or for a link such as ../pulls/N, only the number of a link is compared.
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import sys
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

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
# Brackets with an inline target (one level of parentheses), a label, or nothing after them.
LINK_USE = re.compile(
    r"\[([^\[\]]*)\](?:\(([^()\[\]\n]*+(?:\([^()\[\]\n]*+\)[^()\[\]\n]*+)*+)\)|\[([^\[\]\n]*)\]|(?=[(\[]))?"
)
# Link text whose brackets every renderer pairs alike: no escape or tag, and whole code spans.
SURE_TEXT = re.compile(r"(?:[^\\<>`]|`[^\\<>`]+`)*+")
# The only link targets that are read as a pull: no escape, entity, percent sign or dot segment.
PULL_TARGET = re.compile(
    r"((?:https?:)?//[\w.:-]++(?:/[\w.-]++)*/|/(?:[\w.-]++/)*|(?:\.\./)*+)"
    r"(?:pulls?|issues)/([0-9]{1,18})(?:/[a-z]++(?:/[0-9a-f]++)?)?/?(?:\?[\w=&.-]*+)?(?:#[\w.-]*+)?",
    re.ASCII | re.IGNORECASE,
)
# Parentheses that no renderer takes for a target: a second word that starts no title.
PLAIN_WORDS = re.compile(r"\s*+[^\s<]\S*+\s++[^\s\"'(].*+")
HTML_LINK = re.compile(r"<a[\s/]", re.IGNORECASE)
LINE_BREAK = re.compile(r"\r\n?|\n")
# A blank line, or a line that starts a list item or heading: no link reaches across it.
BLOCK_START = re.compile(r"[ \t>]*$| {0,3}(?:[-*+]|1[.)]|#{1,6})[ \t]+\S")
# Bold marks around a reference or a head; the marked text stays, and link targets are kept.
MARKS = re.compile(r"(\]\([^()\[\]\n]*+\))|[*]|(?<!\w)__(?=[^\s_])|(?<=[^\s_])__(?!\w)")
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
# Bracket text that a definition could turn into a link to a reference.
SHORTCUT = re.compile(DEPENDENCY_MEMBER.pattern + r"|^\W*[0-9]{1,7}\W*$", re.IGNORECASE)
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


class _Shown(NamedTuple):
    """A block without marks and links: the spans of link texts, and where another link may lie."""

    text: str
    spans: list[tuple[int, int, str | None]]
    unsure: tuple[int, int]


def _link_target(link: re.Match[str], defines: bool) -> tuple[bool, str | None]:
    """Report whether brackets may be a link, and its inline target.

    A label opens a pull only when the text can define one; a bare label is kept otherwise.
    """
    inline = link.group(2)
    if inline is not None:
        return PLAIN_WORDS.fullmatch(inline) is None, inline or None
    if link.group(0) != f"[{link.group(1)}]":
        return True, None if defines or _label_is_shown(link) else ""
    if link.string[link.end() : link.end() + 1] in ("(", "["):
        return True, None
    return defines and SHORTCUT.search(link.group(1).replace("`", "")) is not None, None


def _label_is_shown(link: re.Match[str]) -> bool:
    """Report whether a label reads as text with a reference: a link may start at it instead."""
    label = link.group(3) or ""
    return " " in label and DEPENDENCY_MEMBER.search(label) is not None


def _link_text(link: re.Match[str]) -> str:
    """Return the text to read for a link, without losing words that a renderer may show."""
    text = link.group(1)
    if _label_is_shown(link):
        return f"{text} {link.group(3)}"
    if link.group(2) is not None or link.group(3) is not None:
        return text
    before, after = link.string[: link.start()][-1:], link.string[link.end() :][:1]
    return " " * before.isalnum() + text + " " * after.isalnum()


def _is_sure(link: re.Match[str]) -> bool:
    """Report whether every renderer pairs these two brackets with each other."""
    escaped = link.string[: link.start()].endswith("\\")
    return not escaped and all(SURE_TEXT.fullmatch(link.group(part) or "") for part in (1, 3))


def _show_links(block: str, defines: bool) -> _Shown:
    """Replace each link of a block by its text and drop code and bold marks."""
    block = MARKS.sub(lambda mark: mark.group(1) or "", block)
    pieces: list[str] = []
    spans: list[tuple[int, int, str | None]] = []
    opened: list[int] = []
    closed = -1
    cursor = length = 0

    def add(piece: str, brackets: bool) -> None:
        """Append a piece without code marks, noting its outer brackets when they count."""
        nonlocal closed, length
        plain = piece.replace("`", "")
        if brackets and "[" in plain:
            opened.append(length + plain.index("["))
        if brackets and "]" in plain:
            closed = length + plain.rindex("]")
        pieces.append(plain)
        length += len(plain)

    for link in LINK_USE.finditer(block):
        add(block[cursor : link.start()], True)
        cursor = link.end()
        is_link, target = _link_target(link, defines)
        start, sure = length, _is_sure(link)
        add(_link_text(link) if is_link else link.group(0), not sure)
        if is_link:
            spans.append((start, length, target))
        if not sure:
            opened.append(start)
            closed = length
    add(block[cursor:], True)
    text = "".join(pieces)
    tag = HTML_LINK.search(text)
    if tag is not None:
        opened, closed = [*opened, tag.start()], length
    return _Shown(text, spans, (min(opened, default=length), closed))


def _claim_blocks(text: str) -> Iterator[tuple[_Shown, list[int]]]:
    """Yield the blocks that a link can span, each with the indexes of its claim lines."""
    lines = LINE_BREAK.split(text)
    claim_lines = set(_claim_line_numbers(lines))
    defines = "]:" in text
    starts = [index for index, line in enumerate(lines) if index and BLOCK_START.match(line)]
    for start, end in pairwise([0, *starts, len(lines)]):
        inside = [index - start for index in range(start, end) if index in claim_lines]
        if inside:
            yield _show_links("\n".join(lines[start:end]), defines), inside


def _plain_line_records(plain: str) -> list[tuple[int, str | None]]:
    """Collect the member records of one line whose marks are already removed."""
    return [
        claim
        for sentence in _split_claim_sentences(plain)
        for claim in _sentence_dependencies(sentence)
    ]


def _dependency_records(text: str) -> list[tuple[int, str | None]]:
    """Collect bounded member records with marks removed, rejecting ambiguous lists."""
    records: list[tuple[int, str | None]] = []
    for shown, inside in _claim_blocks(text):
        lines = shown.text.split("\n")
        records += [claim for index in inside for claim in _plain_line_records(lines[index])]
    _check_dependency_count(records)
    return records


def find_dependency_claims(text: str) -> list[tuple[int, str]]:
    """Return members' own nonhistorical heads; raise ValueError on ambiguity or excess."""
    return [(number, head) for number, head in _dependency_records(text) if head is not None]


def _pull_repository(payload: dict[str, object]) -> str | None:
    """Return //host/owner/repo/ from the html_url of the pull JSON, or None without one."""
    url = payload.get("html_url")
    match = PULL_TARGET.fullmatch(url) if isinstance(url, str) else None
    scheme, separator, repository = (match.group(1) if match else "").partition("//")
    if not separator or scheme.lower() not in ("http:", "https:"):
        return None
    return f"//{repository}".casefold()


def _is_foreign(prefix: str, repository: str | None) -> bool:
    """Report whether an absolute link prefix names another repository than ours."""
    if repository is None:
        return False
    prefix = re.sub(r"^https?:", "", prefix, flags=re.IGNORECASE).casefold()
    if prefix.startswith("//"):
        return prefix != repository
    return prefix.startswith("/") and prefix != "/" + repository[2:].partition("/")[2]


def _link_fault(number: int, target: str | None, repository: str | None) -> str | None:
    """Return why a link target does not surely open the shown number, or None when it does."""
    pull = PULL_TARGET.fullmatch(target or "")
    if pull is None:
        return f"#{number}: write its link as [#{number}](../pulls/{number})"
    if int(pull.group(2)) != number:
        return f"#{number} links to #{int(pull.group(2))}: {target}"
    if _is_foreign(pull.group(1), repository):
        return f"#{number} links to #{number} in another repository: {target}"
    return None


def _blank_wrong_members(shown: _Shown, repository: str | None) -> tuple[str, dict[int, str]]:
    """Write #0 for each member whose link may open another pull; also return why, by number."""
    starts = [start for start, _, _ in shown.spans]
    wrong: dict[int, str] = {}

    def blanked(member: re.Match[str]) -> str:
        """Return the member unchanged, or numbered 0 when a link around it is wrong."""
        number, position = int(member.group(1)), member.start(1)
        index = bisect.bisect_right(starts, position) - 1
        fault = None
        if shown.unsure[0] < position < shown.unsure[1]:
            fault = _link_fault(number, None, repository)
        elif index >= 0 and position < shown.spans[index][1] and shown.spans[index][2] != "":
            fault = _link_fault(number, shown.spans[index][2], repository)
        if fault is None:
            return member.group(0)
        wrong.setdefault(number, fault)
        return member.group(0).removesuffix(member.group(1)) + "0"

    return DEPENDENCY_MEMBER.sub(blanked, shown.text), wrong


def _claims_or_none(plain: str) -> list[tuple[int, str]] | None:
    """Return the claims of a line without marks, or None when they are ambiguous."""
    try:
        return [(number, head) for number, head in _plain_line_records(plain) if head is not None]
    except ValueError:
        return None


def _check_claim_links(targets: list[tuple[str, str]], repository: str | None) -> None:
    """Raise ValueError when a claimed number may link to a pull other than the one read for it.

    Links count only when blanking their wrong members changes the claims read from the line.
    """
    for label, text in targets:
        for shown, inside in _claim_blocks(text):
            blanked, wrong = _blank_wrong_members(shown, repository)
            if not wrong:
                continue
            before, after = shown.text.split("\n"), blanked.split("\n")
            for index in inside:
                claims = _claims_or_none(before[index])
                if not claims or _claims_or_none(after[index]) == claims:
                    continue
                claimed = {number for number, _ in claims}
                reasons = [reason for number, reason in wrong.items() if number in claimed]
                raise ValueError(f"{label}: " + "; ".join(reasons or wrong.values()))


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
