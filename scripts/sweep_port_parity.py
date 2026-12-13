#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Compare CPU sample normalization in vf_*.c with linked Vulkan shader loaders."""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.spirv_slice import CLIP_CALL, SliceState, slice_state  # noqa: E402
from scripts.sweep_vulkan_features import (  # noqa: E402
    SHADER_PATH,
    diff_names,
    linked_shaders,
    owners_for_shaders,
)
from scripts.variant_sweep import (  # noqa: E402
    MAX_REPORT_BYTES,
    REPORT_TABLES,
    check_deadline,
    check_limit,
    git,
    mask_literals,
    read_sources,
)

TABLE = REPORT_TABLES["port-parity"]
MAX_PAIRS = 64
FILTER_PAIR = re.compile(r"libavfilter/vf_(\w+)\.c\Z")
VULKAN_PAIR = re.compile(r"libavfilter/vf_(\w+)_vulkan\.c\Z")
SAMPLE_READ = re.compile(
    r"(?:\bsrc\s*\[[^\]]+\]|AV_RN16[A-Z]?\s*\(|AV_RL16\s*\(|AV_RB16\s*\()",
    re.ASCII,
)
MASK = re.compile(r"&\s*0x[0-9A-Fa-f]+[uUlL]?", re.ASCII)
SHIFT = re.compile(r">>\s*(?:\([^)]+\)|\w+)", re.ASCII)
CLIP = CLIP_CALL
CLAMP = re.compile(r"\bclamp\s*\(", re.ASCII)
_LOOP_HEADER = re.compile(r"^\s*(?:for|while)\s*\(", re.ASCII)
_FOR_LOOP = re.compile(r"^\s*for\b", re.ASCII)
_OPERAND_OPS = 64
_SUBSCRIPT_DEPTH = 32
_WHITESPACE = " \t\n\r"
_VALUE_ASSIGNMENT = re.compile(r"\s*(?:<<=|>>=|[+*/%&|^\-]=|=(?!=))", re.ASCII)
_TARGET_PARENS = 8
# Keywords whose parenthesized operand counts as never running. sizeof runs an operand of variable
# length array type and typeof one of variably modified type; the scan follows that for sizeof
# alone. _Generic brackets are judged per association instead.
_UNEVALUATED = frozenset(
    {
        "sizeof",
        "_Alignof",
        "alignof",
        "__alignof",
        "__alignof__",
        "typeof",
        "__typeof",
        "__typeof__",
        "typeof_unqual",
        "__typeof_unqual__",
    }
)
# Keywords whose operand may be a unary expression without grouping parentheses (C11 6.5.3; GNU
# __alignof__ takes an expression too).
_UNARY_UNEVALUATED = frozenset({"sizeof", "_Alignof", "alignof", "__alignof", "__alignof__"})
_PREFIX_OPERATORS = "*&+-~!"
_OPERAND_WORD = re.compile(r"\w+", re.ASCII)
# Type specifier and qualifier keywords that open a type name; after struct, union or enum the
# next identifier is a tag. bool stays out: before C23 it names an object unless stdbool.h
# defines it, which the scan cannot tell, as with a typedef name.
_TYPE_WORDS = frozenset(
    {
        "void",
        "char",
        "short",
        "int",
        "long",
        "float",
        "double",
        "signed",
        "unsigned",
        "_Bool",
        "_Complex",
        "const",
        "volatile",
        "restrict",
        "_Atomic",
        "struct",
        "union",
        "enum",
    }
)
_TAG_WORDS = frozenset({"struct", "union", "enum"})
_TYPE_NAME_WORDS = 8
_IDENTIFIER = re.compile(r"[A-Za-z_]\w*", re.ASCII)


def pair_name(path: str) -> str | None:
    """Return the filter stem for a CPU or Vulkan C path."""
    if match := VULKAN_PAIR.fullmatch(path):
        return match[1]
    if match := FILTER_PAIR.fullmatch(path):
        return match[1]
    return None


def pair_paths_at_head(directory: str, head: str, stems: list[str], deadline: float) -> set[str]:
    """Return CPU and Vulkan filter paths that exist at head for up to MAX_PAIRS stems."""
    paths: list[str] = []
    for stem in stems[:MAX_PAIRS]:
        paths.append(f"libavfilter/vf_{stem}.c")
        paths.append(f"libavfilter/vf_{stem}_vulkan.c")
    if not paths:
        return set()
    text = git(
        directory,
        "ls-tree",
        "-r",
        "--name-only",
        head,
        "--",
        *paths,
        deadline=deadline,
    )
    return {line for line in text.splitlines() if line}


def collect_pairs(
    directory: str, head: str, names: set[str], deadline: float
) -> dict[str, tuple[str, str, bool]]:
    """Map filter stems to CPU/Vulkan pairs and whether the diff touched them."""
    shaders = {path for path in names if SHADER_PATH.fullmatch(path)}
    stems: dict[str, bool] = {}
    for path in names:
        if stem := pair_name(path):
            stems[stem] = True
    for path in owners_for_shaders(directory, head, shaders, deadline):
        if stem := pair_name(path):
            stems[stem] = True
    check_limit("filter pair count", len(stems), MAX_PAIRS)
    stems_sorted = sorted(stems)
    existing = pair_paths_at_head(directory, head, stems_sorted, deadline)
    pairs: dict[str, tuple[str, str, bool]] = {}
    for stem in stems_sorted:
        cpu = f"libavfilter/vf_{stem}.c"
        vk = f"libavfilter/vf_{stem}_vulkan.c"
        if cpu in existing and vk in existing:
            pairs[stem] = (cpu, vk, stems[stem])
    return pairs


def statement_spans(masked: str) -> list[tuple[int, int]]:
    """Split at top-level statement delimiters."""
    spans: list[tuple[int, int]] = []
    start = 0
    paren_depth = 0
    index = 0
    limit = len(masked)
    while index < limit:
        ch = masked[index]
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            if paren_depth > 0:
                paren_depth -= 1
        elif paren_depth == 0 and ch in ";{}":
            end = index + 1
            spans.append((start, end))
            start = end
        index += 1
    if start < limit:
        piece = masked[start:limit]
        if piece.strip():
            spans.append((start, limit))
    return spans


def matching_close_paren(text: str, open_index: int) -> int | None:
    """Return the index of ')' that balances '(' at open_index."""
    depth = 0
    limit = len(text)
    for index in range(open_index, limit):
        ch = text[index]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return index
    return None


_MACRO_READ = re.compile(r"\b(?:AV_RN16[A-Z]?|AV_RL16|AV_RB16)\s*\(", re.ASCII)


def _sample_subscript_end(statement: str, opening: int, read_end: int) -> int:
    """Return the outer subscript end, falling back to the initial match."""
    depth = 1
    for index in range(opening + 1, len(statement)):
        ch = statement[index]
        if ch == "[":
            depth += 1
            if depth > _SUBSCRIPT_DEPTH:
                break
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return index + 1
    return read_end


def sample_read_end(statement: str, read_start: int, read_end: int) -> int:
    """Extend a sample read through its balanced subscript or macro arguments."""
    if read_end > read_start and statement[read_end - 1] == "]":
        opening = statement.find("[", read_start, read_end)
        if opening >= 0:
            return _sample_subscript_end(statement, opening, read_end)
    if read_end <= read_start or statement[read_end - 1] != "(":
        return read_end
    prefix = statement[read_start:read_end]
    if _MACRO_READ.match(prefix) is None:
        return read_end
    close_index = matching_close_paren(statement, read_end - 1)
    if close_index is None:
        return read_end
    return close_index + 1


def _comma_discards(text: str, start: int, end: int, read_start: int, read_end: int) -> bool:
    """Return whether one expression level has the read left of a comma operator in a ?: middle.

    Each open conditional keeps the start of its current middle operand, so the ':' of a nested
    conditional ends that nested level without moving the outer comma operand start."""
    starts: list[int] = []
    for index in _top_level_separators(text, start, end, "?,:"):
        ch = text[index]
        if ch == "?":
            starts.append(index + 1)
        elif ch == ":":
            if starts:
                starts.pop()
        elif starts:
            if starts[-1] <= read_start and read_end <= index:
                return True
            starts[-1] = index + 1
    return False


def _paren_group_around(text: str, start: int, end: int, position: int) -> tuple[int, int] | None:
    """Return the inner bounds of the directly nested paren group that holds position."""
    depth = 0
    opening = start
    for index in range(start, end):
        ch = text[index]
        if ch == "(":
            if depth == 0:
                opening = index
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
            if depth == 0 and opening < position < index:
                return opening + 1, index
    return None


def comma_discarded(text: str, start: int, end: int, read_start: int, read_end: int) -> bool:
    """Return whether a comma operator in a conditional middle operand discards the read."""
    for _ in range(_TARGET_PARENS):
        if _comma_discards(text, start, end, read_start, read_end):
            return True
        group = _paren_group_around(text, start, end, read_start)
        if group is None:
            return False
        start, end = group
    return False


def enclosing_clip_focus(statement: str, read_start: int, read_end: int) -> str | None:
    """Return enclosing clip text, or clamp text when the read is in its value argument."""
    for pattern in (CLIP, CLAMP):
        for match in pattern.finditer(statement):
            open_index = match.end() - 1
            close_index = matching_close_paren(statement, open_index)
            if close_index is None or not (open_index < read_start < read_end <= close_index):
                continue
            if comma_discarded(statement, open_index + 1, close_index, read_start, read_end):
                continue
            if pattern is CLAMP:
                value_end = next(
                    _call_argument_separators(statement, open_index + 1, close_index),
                    close_index,
                )
                if read_end > value_end:
                    continue
            return statement[match.start() : close_index + 1]
    return None


def loop_header_bounds(statement: str) -> tuple[int, int] | None:
    """Return the inclusive header bounds for a leading for/while statement."""
    trimmed = statement.lstrip()
    lead = len(statement) - len(trimmed)
    match = _LOOP_HEADER.match(trimmed)
    if match is None:
        return None
    open_index = lead + match.end() - 1
    close_index = matching_close_paren(statement, open_index)
    if close_index is None:
        return None
    return open_index + 1, close_index


def _skip_space(text: str, position: int, limit: int) -> int:
    """Advance past ASCII whitespace."""
    for index in range(position, limit):
        if text[index] not in _WHITESPACE:
            return index
    return limit


def _extend_shift_tail(text: str, position: int, limit: int) -> int:
    """Advance past the rhs of one '>>' shift attached to a sample operand."""
    for _ in range(16):
        if position >= limit:
            break
        ch = text[position]
        if ch.isdigit() or ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_":
            position += 1
            continue
        if ch == "(":
            close = matching_close_paren(text, position)
            if close is not None:
                position = close + 1
            break
        break
    return position


def _extend_mask_tail(text: str, position: int, limit: int) -> int:
    """Advance past the rhs of one '&' mask attached to a sample operand."""
    for _ in range(32):
        if position >= limit or text[position] not in "0123456789xXaAbBcCdDeEfFuUlL":
            break
        position += 1
    return position


def _operand_scan_end(
    statement: str,
    read_end: int,
    depth: int,
    *,
    shift_rhs_spans: list[tuple[int, int]] | None = None,
    result_parens: int = 0,
) -> int:
    """Return the attached operator tail's end, optionally recording shift counts."""
    limit = len(statement)
    position = read_end
    saw_shift = False
    for _ in range(_OPERAND_OPS):
        position = _skip_space(statement, position, limit)
        op = position
        # A mask after a group around the shifted value is not part of its count.
        while saw_shift and result_parens and op < limit and statement[op] == ")":
            result_parens -= 1
            depth -= 1
            op = _skip_space(statement, op + 1, limit)
        if op >= limit or (statement[op] == "," and depth == 0):
            break
        if statement.startswith(">>", op):
            after = _skip_space(statement, op + 2, limit)
            position = _extend_shift_tail(statement, after, limit)
            if shift_rhs_spans is not None:
                shift_rhs_spans.append((after, position))
            saw_shift = True
            continue
        if statement[op] == "&" and op + 1 < limit and statement[op + 1] != "&":
            position = _extend_mask_tail(statement, _skip_space(statement, op + 1, limit), limit)
            continue
        break
    return position


def _attached_result_parens(statement: str, read_start: int) -> int:
    """Count grouping opens immediately before the operand that the tail can cross."""
    count = 0
    start = read_start
    for _ in range(_TARGET_PARENS):
        opening = _non_space_index(statement, start - 1, 0)
        if opening is None or statement[opening] != "(":
            return count
        previous = _non_space_index(statement, opening - 1, 0)
        # Do not cross a call boundary or a group used as another shift's count.
        if (
            previous is not None
            and statement[previous] not in "=(,;?:{|^"
            and re.search(r"\breturn$", statement[: previous + 1]) is None
        ):
            return count
        count += 1
        start = opening
    return count


def attached_operator_text(statement: str, read_start: int, read_end: int) -> str:
    """Return attached operator text with shift-count normalization excluded."""
    depth = statement[:read_start].count("(") - statement[:read_start].count(")")
    shift_rhs_spans: list[tuple[int, int]] = []
    end = _operand_scan_end(
        statement,
        read_end,
        depth,
        shift_rhs_spans=shift_rhs_spans,
        result_parens=_attached_result_parens(statement, read_start),
    )
    pieces: list[str] = []
    start = read_end
    for rhs_start, rhs_end in shift_rhs_spans:
        pieces.append(statement[start:rhs_start])
        # Keep offsets stable for callers that clip the focus to a header boundary.
        count = statement[rhs_start:rhs_end].replace("&", " ")
        for pattern in (CLIP, CLAMP):
            count = pattern.sub(lambda match: " " * (len(match[0]) - 1) + "(", count)
        pieces.append(count)
        start = rhs_end
    pieces.append(statement[start:end])
    return "".join(pieces)


def header_inner_call_depth(statement: str, read_start: int, bounds: tuple[int, int]) -> int:
    """Return parenthesis depth at read_start from the loop header opening parenthesis."""
    depth = 0
    for index in range(max(0, bounds[0] - 1), read_start):
        ch = statement[index]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
    return depth


def _whole_word_at(text: str, index: int, name: str) -> bool:
    """Return whether name appears as a whole identifier at index."""
    if not text.startswith(name, index):
        return False
    after = index + len(name)
    if index > 0 and (text[index - 1].isalnum() or text[index - 1] == "_"):
        return False
    return not (after < len(text) and (text[after].isalnum() or text[after] == "_"))


def for_init_clause_end(statement: str, bounds: tuple[int, int]) -> int:
    """Return the index of the first ';' that ends the for-init clause in bounds."""
    depth = 0
    for index in range(bounds[0], bounds[1]):
        ch = statement[index]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == ";" and depth == 0:
            return index
    return bounds[1]


def _non_space_index(statement: str, index: int, floor: int) -> int | None:
    """Return the highest index at or above floor that is not whitespace."""
    for idx in range(index, floor - 1, -1):
        if statement[idx] not in _WHITESPACE:
            return idx
    return None


def _identifier_span_backward(statement: str, end: int, floor: int) -> tuple[int, int] | None:
    """Return the inclusive identifier span ending at end when it starts at or above floor."""
    if end < floor or not (statement[end].isalnum() or statement[end] == "_"):
        return None
    start = end
    for idx in range(end - 1, floor - 1, -1):
        ch = statement[idx]
        if ch.isalnum() or ch == "_":
            start = idx
        else:
            break
    name = statement[start : end + 1]
    if not name or not (name[0].isalpha() or name[0] == "_"):
        return None
    return start, end


def _for_init_lhs_prefix_ok(statement: str, name_start: int, init_start: int) -> bool:
    """Return whether text before name_start allows a declared for-init loop variable."""
    precede = _non_space_index(statement, name_start - 1, init_start - 1)
    if precede is None or precede < init_start:
        return True
    ch = statement[precede]
    return ch == "," or ch.isalnum() or ch == "_"


def _declared_name_at_equals(statement: str, eq_index: int, init_start: int) -> str | None:
    """Return a simple lhs name at '=' only when declarator shape permits for-init binding."""
    pos = _non_space_index(statement, eq_index - 1, init_start)
    if pos is None or pos < init_start:
        return None
    span = _identifier_span_backward(statement, pos, init_start)
    if span is None:
        return None
    name_start, name_end = span
    if not _for_init_lhs_prefix_ok(statement, name_start, init_start):
        return None
    return statement[name_start : name_end + 1]


def for_init_bound_name(
    statement: str, read_start: int, read_end: int, bounds: tuple[int, int]
) -> tuple[str, int] | None:
    """Return bound for-init name and its clause end when the read is the whole initializer."""
    if _FOR_LOOP.match(statement.lstrip()) is None:
        return None
    init_end = for_init_clause_end(statement, bounds)
    if read_start >= init_end:
        return None
    depth = statement[:read_start].count("(") - statement[:read_start].count(")")
    rhs_end = _operand_scan_end(statement, read_end, depth)
    paren_depth = 0
    init_start = bounds[0]
    for index in range(init_start, init_end):
        ch = statement[index]
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
        elif ch == "=" and paren_depth == 0:
            name = _declared_name_at_equals(statement, index, init_start)
            if name is None:
                continue
            rhs_start = _skip_space(statement, index + 1, init_end)
            if rhs_start != read_start or rhs_end > init_end:
                continue
            tail_at = _skip_space(statement, rhs_end, init_end)
            if _binding_survives(statement, name, tail_at, init_end):
                return (name, init_end)
    return None


def _binding_survives(statement: str, name: str, tail_at: int, init_end: int) -> bool:
    """Return whether the init clause ends at tail_at, or goes on past a comma without a later
    plain assignment to name; a compound assignment keeps the value derived from the sample."""
    if tail_at == init_end:
        return True
    return statement[tail_at] == "," and not _overwritten_later(statement, name, tail_at, init_end)


def _overwritten_later(statement: str, name: str, floor: int, end: int) -> bool:
    """Return whether every path from floor to end runs a plain '=' with name as its whole
    target and a value other than name itself; _always_written judges the paths."""
    writes = frozenset(_plain_writes(statement, name, floor, end))
    return bool(writes) and _always_written(statement, floor, end, writes)


def _plain_writes(statement: str, name: str, floor: int, end: int) -> Iterator[int]:
    """Yield where name starts as the whole target of a plain '=' after floor before end whose
    value is not name itself; a compound assignment keeps the value derived from the sample."""
    index = floor + 1
    for _ in range(_OPERAND_OPS):
        hit = statement.find(name, index, end)
        if hit < 0:
            return
        index = hit + len(name)
        whole = _whole_word_at(statement, hit, name)
        if not whole or _follows_member_operator(statement, hit, floor):
            continue
        rhs = _header_assignment_rhs(statement, hit, len(name), floor, end)
        if rhs is None or statement[rhs - 2] in "+-*/%&|^<>":
            continue
        if not _value_is_name(statement, rhs, end, name):
            yield hit


def _value_is_name(statement: str, rhs: int, end: int, name: str) -> bool:
    """Return whether the value starting at rhs is name alone, optionally in parentheses."""
    text = statement[rhs : _value_end(statement, rhs, end)].strip()
    for _ in range(_TARGET_PARENS):
        if not text.startswith("(") or matching_close_paren(text, 0) != len(text) - 1:
            break
        text = text[1:-1].strip()
    return text == name


def _value_end(statement: str, rhs: int, end: int) -> int:
    """Return where the assignment value starting at rhs ends: at an ungrouped ',' or ')', or
    at a ':' whose '?' comes before rhs, as in c ? v = v : w; a '?' inside the value pairs
    with the next ':'."""
    pending = 0
    for index in _top_level_separators(statement, rhs, end, "?:,)"):
        if statement[index] == "?":
            pending += 1
        elif statement[index] == ":" and pending:
            pending -= 1
        else:
            return index
    return end


class _Arm:
    """One operand open at a bracket depth: its comma sequence, or one arm of a ternary. A plain
    class, not a dataclass: variant_sweep.sibling_module runs this file without an entry in
    sys.modules, and dataclass looks the module up there."""

    __slots__ = ("kind", "skip", "then_writes", "writes")

    def __init__(self, kind: str = "seq") -> None:
        self.kind = kind  # "seq", "then" (between '?' and ':') or "else" (after ':')
        self.writes = False  # a write here runs whenever this operand runs
        self.skip = False  # a && or || opened here, so a later write here may not run
        self.then_writes = False  # for an "else" arm: whether its then arm always writes


class _Depth:
    """The operands open at one bracket depth and whether that bracket never runs; for a
    _Generic bracket, how many of its parts have ended (the controlling expression, then each
    association) and whether every association ended so far writes."""

    __slots__ = ("arms", "associations", "chosen_writes", "generic", "unevaluated")

    def __init__(self, unevaluated: bool, generic: bool = False) -> None:
        self.unevaluated = unevaluated
        self.generic = generic
        self.associations = 0  # the first comma ends the controlling expression
        self.chosen_writes = True
        self.arms = [_Arm()]


def _always_written(statement: str, floor: int, end: int, writes: frozenset[int]) -> bool:
    """Return whether a write starting at an index in writes runs on every path from floor to
    end: comma operands and call arguments always run; a right operand of && or || may not; a
    ternary writes when its condition does or both of its arms do; a write in the operand of
    sizeof, alignof or typeof, or in the controlling expression of _Generic, which never runs,
    counts for nothing. sizeof does run an operand of variable length array type, as in
    sizeof(int[(v = x)]), so a write in its bound counts; _Generic runs the association it
    selects, so a write in each of its associations counts. A typeof operand of variably
    modified type also runs but still counts for nothing, as does a sizeof operand whose array
    type starts with a typedef name or bool or has a pointer declarator, and a sizeof or
    alignof operand that is more than one parenthesized group, as in sizeof x[i]."""
    depths = [_Depth(False)]
    spans = _unparenthesized_operands(statement, floor, end)
    closes: list[int] = []
    for index in range(floor + 1, end):
        _close_spans(closes, index, depths)
        if index in spans:
            depths.append(_Depth(True))
            closes.append(spans[index])
        if index in writes:
            _note_write(depths[-1].arms[-1])
        else:
            _scan_operator(statement, index, depths)
    return _depth_writes(depths[0])


def _unparenthesized_operands(statement: str, floor: int, end: int) -> dict[int, int]:
    """Map the start of each sizeof or alignof operand after floor before end that is more
    than one parenthesized group, as in sizeof x[i] or sizeof (x)[i], to its end; a single
    group stays with _paren_depth, which knows variable length array types."""
    spans: dict[int, int] = {}
    for match in _IDENTIFIER.finditer(statement, floor + 1, end):
        if match[0] not in _UNARY_UNEVALUATED:
            continue
        start = _skip_space(statement, match.end(), end)
        stop = _unary_operand_end(statement, start, end)
        one_group = statement.startswith("(", start) and _group_end(statement, start, end) == stop
        if stop > start and not one_group:
            spans[start] = stop
    return spans


def _unary_operand_end(statement: str, start: int, end: int) -> int:
    """Return where the unary operand starting at start ends (C11 6.5.3): prefix operators,
    then a name, constant or bracket group with its postfix brackets, calls, member accesses
    and ++ or --; a name after a group is the operand of a cast. The end excludes trailing
    space. A span that runs long only makes more writes count for nothing."""
    index, need = start, True
    for _ in range(end - start):
        token = _skip_space(statement, index, end)
        step = _operand_step(statement, token, end, need) if token < end else None
        if step is None:
            return index
        index, need = step
    return index


def _operand_step(statement: str, index: int, end: int, need: bool) -> tuple[int, bool] | None:
    """Return where the operand token at index ends and whether an operand must still follow,
    or None when the operand ended before index: at a binary operator, a separator or a
    closing bracket. need tells a prefix operator from a binary one."""
    if statement[index] in "([{":
        return _group_end(statement, index, end), False
    if statement.startswith(("++", "--"), index):
        return index + 2, need
    if statement.startswith("->", index):
        return index + 2, True
    if statement[index] == ".":
        return index + 1, True
    if statement[index] in _PREFIX_OPERATORS:
        return (index + 1, True) if need else None
    match = _OPERAND_WORD.match(statement, index)
    return None if match is None else (match.end(), False)


def _group_end(statement: str, open_at: int, end: int) -> int:
    """Return the index after the bracket that closes the one at open_at, or end when none
    does before end."""
    depth = 0
    for index in range(open_at, end):
        if statement[index] in "([{":
            depth += 1
        elif statement[index] in ")]}":
            depth -= 1
            if depth == 0:
                return index + 1
    return end


def _close_spans(closes: list[int], index: int, depths: list[_Depth]) -> None:
    """End each unparenthesized sizeof or alignof operand that ends at index; its brackets are
    balanced, so its depth is the innermost one."""
    for _ in range(len(closes)):
        if closes[-1] != index:
            return
        closes.pop()
        _close_depth(depths)


def _scan_operator(statement: str, index: int, depths: list[_Depth]) -> None:
    """Apply the bracket, ternary, comma or short-circuit operator at index to depths."""
    ch = statement[index]
    arms = depths[-1].arms
    if ch == "(":
        depths.append(_paren_depth(statement, index))
    elif ch in "[{":
        depths.append(_Depth(False))
    elif ch in ")]}":
        _close_depth(depths)
    elif ch == "?":
        arms[-1].skip = False  # the condition ends here, with any && or || operand in it
        arms.append(_Arm("then"))
    elif ch == ":":
        _enter_else_arm(arms)
    elif ch == ",":
        _scan_comma(depths[-1])
    elif statement.startswith(("&&", "||"), index):
        arms[-1].skip = True


def _scan_comma(depth: _Depth) -> None:
    """Apply a comma at depth: it starts the next comma operand, also inside an open then arm,
    whose operand is a whole expression (C11 6.5.15); otherwise in a _Generic bracket it ends
    the controlling expression or one association."""
    _close_else_arms(depth.arms)
    if depth.generic and depth.arms[-1].kind != "then":
        _end_association(depth)
    else:
        depth.arms[-1].skip = False


def _end_association(depth: _Depth) -> None:
    """End the controlling expression or one association of a _Generic bracket; a write in
    the controlling expression never runs (C11 6.5.1.1p3)."""
    if depth.associations:
        depth.chosen_writes = depth.chosen_writes and _depth_writes(depth)
    depth.associations += 1
    depth.arms = [_Arm()]


def _note_write(arm: _Arm) -> None:
    """Record a write that runs whenever arm runs, unless a && or || before it may skip it."""
    if not arm.skip:
        arm.writes = True


def _close_else_arms(arms: list[_Arm]) -> None:
    """End each finished ternary on top of arms; one writes when both of its arms write."""
    for _ in range(len(arms) - 1):
        if arms[-1].kind != "else":
            return
        arm = arms.pop()
        if arm.then_writes and arm.writes:
            _note_write(arms[-1])


def _enter_else_arm(arms: list[_Arm]) -> None:
    """Turn the innermost open then arm into its else arm; a ':' without one (a _Generic
    association) changes nothing."""
    _close_else_arms(arms)
    arm = arms[-1]
    if arm.kind == "then":
        arm.kind, arm.then_writes = "else", arm.writes
        arm.writes = arm.skip = False


def _close_depth(depths: list[_Depth]) -> None:
    """End the innermost bracket depth; its writes count in the operand holding it unless the
    bracket never runs, and a _Generic bracket writes when the association it selects does."""
    if len(depths) == 1:
        return
    depth = depths.pop()
    if depth.generic:
        writes = _generic_writes(depth)
    else:
        writes = _depth_writes(depth) and not depth.unevaluated
    if writes:
        _note_write(depths[-1].arms[-1])


def _generic_writes(depth: _Depth) -> bool:
    """Return whether a closed _Generic bracket always writes: it has an association and each
    association writes, so whichever one it selects (C11 6.5.1.1p3) writes."""
    _end_association(depth)
    return depth.associations > 1 and depth.chosen_writes


def _depth_writes(depth: _Depth) -> bool:
    """Return whether the comma sequence of depth always writes once its finished ternaries
    end; a ternary still missing its ':' adds nothing."""
    _close_else_arms(depth.arms)
    return depth.arms[0].writes


def _paren_depth(statement: str, open_at: int) -> _Depth:
    """Return the depth the '(' at open_at opens. A _Generic bracket is judged per association.
    The operand of sizeof, alignof or typeof, in their C11, C23 or GNU spelling, counts as
    never running, except a sizeof operand of variable length array type, which runs (C11
    6.5.3.4p2). _Alignof never runs its operand (C11 6.5.3.4p3); a typeof operand of variably
    modified type runs but still counts as never running."""
    keyword = _keyword_before(statement, open_at)
    if keyword == "_Generic":
        return _Depth(False, generic=True)
    if keyword == "sizeof" and _array_type_operand(statement, open_at):
        return _Depth(False)
    return _Depth(keyword in _UNEVALUATED)


def _keyword_before(statement: str, open_at: int) -> str:
    """Return the identifier right before the '(' at open_at, or '' when none is there."""
    end = _non_space_index(statement, open_at - 1, 0)
    span = None if end is None else _identifier_span_backward(statement, end, 0)
    return "" if span is None else statement[span[0] : span[1] + 1]


def _array_type_operand(statement: str, open_at: int) -> bool:
    """Return whether the operand opened at open_at is a type name of keywords followed by an
    array declarator, as in sizeof(unsigned char[n]). No expression starts with these
    keywords, and a bound that holds an assignment is no integer constant expression (C11
    6.6p3), so the array has variable length. A typedef name or bool, which this scan cannot
    tell from an object, and a pointer declarator, whose bound may stay unevaluated (C11
    6.7.6.2p5), give False."""
    index, words, tag = open_at + 1, 0, False
    for _ in range(_TYPE_NAME_WORDS):
        index = _skip_space(statement, index, len(statement))
        match = _IDENTIFIER.match(statement, index)
        if match is None:
            break
        if not tag and match[0] not in _TYPE_WORDS:
            return False
        tag = not tag and match[0] in _TAG_WORDS
        words, index = words + 1, match.end()
    return words > 0 and not tag and statement.startswith("[", index)


def _follows_member_operator(statement: str, name_start: int, floor: int) -> bool:
    """Return whether non-space text before name_start ends with '->' or '.'."""
    precede = _non_space_index(statement, name_start - 1, floor)
    if precede is None:
        return False
    if statement[precede] == ".":
        return True
    return precede > 0 and statement[precede - 1 : precede + 1] == "->"


def _top_level_separators(text: str, start: int, end: int, delimiters: str) -> Iterator[int]:
    """Yield ungrouped delimiter positions up to the current expression's close."""
    depth = 0
    for index in range(start, end):
        ch = text[index]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                if ch in delimiters:
                    yield index
                return
            depth -= 1
        elif depth == 0 and ch in delimiters:
            yield index


def _unwrap_target_parens(
    statement: str, start: int, end: int, floor: int, limit: int
) -> tuple[int, int]:
    """Extend a target span through balanced parentheses holding it alone."""
    for _ in range(_TARGET_PARENS):
        left = _non_space_index(statement, start - 1, floor)
        right = _skip_space(statement, end, limit)
        if left is None or right >= limit or statement[left] != "(" or statement[right] != ")":
            break
        start, end = left, right + 1
    return start, end


def _header_assignment_rhs(
    statement: str, hit: int, name_len: int, floor: int, limit: int
) -> int | None:
    """Return the RHS start of a header assignment with the name as its whole LHS."""
    lhs_start, lhs_end = _unwrap_target_parens(statement, hit, hit + name_len, floor, limit)
    previous = _non_space_index(statement, lhs_start - 1, floor)
    if previous is not None and statement[previous] not in "(,;?:":
        return None
    match = _VALUE_ASSIGNMENT.match(statement, lhs_end, limit)
    return match.end() if match is not None else None


def _compound_assignment_focus(statement: str, rhs: int, end: int) -> str:
    """Return attached-operator text when the assignment ending at rhs is compound."""
    if statement.endswith(">>=", 0, rhs):
        # The whole RHS is the count; only the shift applies to the old value.
        return ">> 0"
    if statement.endswith("<<=", 0, rhs):
        return ""
    if rhs >= 2 and statement[rhs - 2] in "+-*/%&|^":
        prefix = statement[rhs - 2 : rhs - 1]
    else:
        return ""
    synthetic = f"{prefix} {statement[rhs:end]}"
    return synthetic[: _operand_scan_end(synthetic, 0, 0)]


def bound_variable_operator_focus(statement: str, name: str, init_end: int, header_end: int) -> str:
    """Return attached mask or shift text from later non-member uses of one loop variable."""
    pieces: list[str] = []
    index = init_end
    name_len = len(name)
    for _ in range(_OPERAND_OPS):
        if index >= header_end:
            break
        hit = statement.find(name, index, header_end)
        if hit < 0:
            break
        if not _whole_word_at(statement, hit, name):
            index = hit + 1
            continue
        if _follows_member_operator(statement, hit, init_end):
            index = hit + 1
            continue
        pieces.append(attached_operator_text(statement, hit, hit + name_len))
        rhs = _header_assignment_rhs(statement, hit, name_len, init_end, header_end)
        if rhs is not None:
            end = next(_top_level_separators(statement, rhs, header_end, ",;)]}"), header_end)
            pieces.append(_compound_assignment_focus(statement, rhs, end))
            header_end = end
        index = hit + name_len
    return "".join(pieces)


def normalization_focus(statement: str, read_start: int, read_end: int) -> str:
    """Return the statement slice searched for normalization on one sample read."""
    clip_text = enclosing_clip_focus(statement, read_start, read_end)
    if clip_text is not None:
        return clip_text
    tail = attached_operator_text(statement, read_start, read_end)
    bounds = loop_header_bounds(statement)
    if bounds is not None and bounds[0] <= read_start <= bounds[1]:
        header_end = bounds[1] + 1
        tail_end = min(read_end + len(tail), header_end)
        tail_slice = tail[: tail_end - read_end]
        if header_inner_call_depth(statement, read_start, bounds) > 1:
            return tail_slice
        if normalization_kind(tail_slice) is not None:
            return tail_slice
        bound = for_init_bound_name(statement, read_start, read_end, bounds)
        if bound is not None:
            name, init_end = bound
            return bound_variable_operator_focus(statement, name, init_end, bounds[1])
        return tail_slice
    return tail


def normalization_kind(text: str) -> str | None:
    """Classify one sample expression slice as mask, shift, clip, or clamp."""
    if CLIP.search(text):
        return "clip"
    if CLAMP.search(text):
        return "clamp"
    if MASK.search(text):
        return "mask"
    if SHIFT.search(text):
        return "shift"
    return None


def _sample_read_matches(statement: str) -> Iterator[re.Match[str]]:
    """Yield every sample-read match in statement, including nested subscript reads."""
    cursor = 0
    for _ in range(_OPERAND_OPS + 1):
        match = SAMPLE_READ.search(statement, cursor)
        if match is None:
            return
        yield match
        opening = statement.find("[", match.start(), match.end())
        cursor = opening + 1 if opening >= 0 else match.end()


def statement_sites(masked: str, start: int, end: int) -> list[tuple[int, str]]:
    """Classify every sample read of one statement span with its own operators and line."""
    statement = masked[start:end]
    sites: list[tuple[int, str]] = []
    for count, read_match in enumerate(_sample_read_matches(statement)):
        read_start = read_match.start()
        if count >= _OPERAND_OPS:
            break
        read_end = sample_read_end(statement, read_start, read_match.end())
        kind = normalization_kind(normalization_focus(statement, read_start, read_end))
        if kind is not None:
            sites.append((masked.count("\n", 0, start + read_start) + 1, kind))
    return sites


def cpu_sites(source: str) -> list[tuple[int, str]]:
    """List sample-load normalization sites in one CPU filter source."""
    sites: list[tuple[int, str]] = []
    seen: set[tuple[int, str]] = set()
    masked = mask_literals(source)
    for start, end in statement_spans(masked):
        for site in statement_sites(masked, start, end):
            if site not in seen:
                seen.add(site)
                sites.append(site)
    return sites


def _call_argument_separators(text: str, start: int, end: int) -> Iterator[int]:
    """Yield call-separating commas, skipping conditional middle operands."""
    pending = 0
    for index in _top_level_separators(text, start, end, "?,:"):
        ch = text[index]
        if ch == "?":
            pending += 1
        elif ch == ":":
            if pending:
                pending -= 1
        elif pending == 0:
            yield index


SHADER_STAGE = "comp"
SEPARATOR = "| --- | --- | --- | --- | --- |"
MAX_SHADER_BYTES = 2 * 1024 * 1024


def shader_site(shader_path: str, source: str, kind: str, deadline: float) -> SliceState:
    """Return the compiled-slice state of one linked compute shader for one kind."""
    return slice_state(shader_path, source, kind, SHADER_STAGE, deadline)


def first_shader_match(
    directory: str,
    head: str,
    shaders: list[str],
    kind: str,
    deadline: float,
) -> SliceState:
    """Return the first site over the sorted shaders, else unknown naming each, else none."""
    unknown: list[str] = []
    for shader_path in sorted(shaders):
        source = git(
            directory,
            "show",
            f"{head}:{shader_path}",
            deadline=deadline,
            maximum=MAX_SHADER_BYTES,
            limit_name="shader source size",
        )
        state = shader_site(shader_path, source, kind, deadline)
        if state.state == "site":
            return state
        if state.state == "unknown":
            unknown.append(f"{shader_path}: {state.detail}")
    if unknown:
        return SliceState("unknown", "; ".join(unknown))
    return SliceState("none", "")


def slice_cells(state: SliceState) -> tuple[str, str]:
    """Return the (shader site, slice state) table cells for one verdict."""
    if state.state == "site":
        return state.detail, "site"
    if state.state == "unknown":
        return "none", f"unknown: {state.detail}"
    return "none", "none"


def sweep_rows(
    directory: str, head: str, pair: tuple[str, str], lines: list[str], deadline: float
) -> int:
    """Append the port-parity rows of one CPU/Vulkan pair to lines and return their count."""
    cpu_path, vk_path = pair
    sources: dict[str, str] = {}
    read_sources(directory, head, {cpu_path, vk_path}, sources, deadline)
    if cpu_path not in sources or vk_path not in sources:
        return 0
    shaders = linked_shaders(sources[vk_path])
    match_cache: dict[str, SliceState] = {}
    count = 0
    for line_number, kind in cpu_sites(sources[cpu_path]):
        if kind not in match_cache:
            match_cache[kind] = first_shader_match(directory, head, shaders, kind, deadline)
        site, state = slice_cells(match_cache[kind])
        lines.append(f"| {cpu_path}:{line_number} | {kind} | {site} | {state} | TODO |")
        check_limit("report size", len(("\n".join(lines) + "\n").encode()), MAX_REPORT_BYTES)
        count += 1
    return count


def sweep(directory: str, base: str, head: str, deadline: float) -> str:
    """Render port-parity rows for CPU/Vulkan filter pairs touched by the diff."""
    names = diff_names(directory, base, head, deadline)
    pairs = collect_pairs(directory, head, names, deadline)
    touched_pairs = {stem: paths for stem, paths in pairs.items() if paths[2]}
    lines = ["class: port-parity", f"head: {head}", "", TABLE, SEPARATOR]
    count = 0
    for cpu_path, vk_path, _touched in touched_pairs.values():
        check_deadline(deadline)
        count += sweep_rows(directory, head, (cpu_path, vk_path), lines, deadline)
    if not count:
        lines.append("no hits")
    if not touched_pairs:
        lines.append("")
        return "\n".join(lines)
    check_deadline(deadline)
    report = "\n".join(lines) + "\n"
    check_limit("report size", len(report.encode()), MAX_REPORT_BYTES)
    return report
