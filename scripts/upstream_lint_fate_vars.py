# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Expand make variables of FATE test commands from the assignments below tests/.

A variable counts as known when its assignments give one plain value; those scoped to the test
come before file-level ones, whichever makefile holds them. A second different value, +=, !=,
define, a computed name or target that may fit, a function call and a variable that is set
nowhere leave the reference unread. It then stays in the text as UNREAD_START name UNREAD_END.
After the start, RISKY says that a value it can have names a drop option or an argument of a
define, and UNSET that a value is not set below tests/ or comes from a shell command. Without
either, no value it can have names a drop option, whichever make picks.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from scripts.upstream_lint_fate_refs import (
    ASSIGN,
    DEFINED_NAME,
    ENDEF,
    HARNESS_VARIABLES,
    LITERAL_NAME,
    MODIFIERS,
    NAME_WORD,
    NESTING,
    NESTING_RE,
    LiteralCmd,
    MakeLine,
    Reading,
)

MAX_ROUNDS = 20
MAX_COMMAND = 65536
# Private-use characters mark a reference that no single plain value replaces.
UNREAD_START, UNREAD_END, RISKY, UNSET = "\ue000", "\ue001", "\ue002", "\ue003"
DROP_TEXT = re.compile(r"discard|drop")
DOLLAR_OR_REFERENCE = re.compile(rf"\$\$|{NESTING}")
# $@ and $(@:a%=b%) are made from the name of the test, which holds no option.
TARGET_NAME = re.compile(r"\$(?:@|[({]@[:)}]).*")
VARIABLE = re.compile(r"\$(?:\(([A-Za-z0-9_.-]+)\)|\{([A-Za-z0-9_.-]+)\}|([A-Za-z0-9_]))")
ASSIGNMENT = re.compile(
    rf"(?:(?P<targets>[^=]*?[^:=]):[ \t]*)??{MODIFIERS}"
    rf"(?P<name>{NAME_WORD})(?P<operator>{ASSIGN})[ \t]*(?P<value>.*)"
)
ANY_ASSIGNED = re.compile(rf"(?<![A-Za-z0-9_.+-])([A-Za-z0-9_.-]+){ASSIGN}")
# $1, $(1) and ${1} stand for an argument of a define, which this reader does not follow.
ARGUMENT = re.compile(r"\$(?:[0-9]|\([0-9]+\)|\{[0-9]+\})")
# The start of a call to a function of make. shell is left out, so its output counts as not set
# below tests/.
FUNCTION = re.compile(
    r"\$[({](?:abspath|addprefix|addsuffix|and|basename|call|dir|filter|filter-out|findstring"
    r"|firstword|foreach|if|join|lastword|notdir|or|patsubst|realpath|sort|strip|subst|suffix"
    r"|wildcard|word|wordlist|words)[ \t]"
)
NUMBER = re.compile(r"[0-9.+-]+")


@dataclass(frozen=True)
class Assignment:
    """One assignment of a variable: its line, its target text if any, and its plain value."""

    line: MakeLine
    targets: str | None
    value: str | None

    def concerns(self, target: str) -> bool:
        """Return True when the target text, references and % read as wildcards, can fit."""
        words = NESTING_RE.sub("%", self.targets or "").split()
        patterns = (".*".join(map(re.escape, word.split("%"))) for word in words)
        return any(re.fullmatch(pattern, target) for pattern in patterns)


@dataclass
class Variables:
    """The assignments of each literal name, and those whose name holds a reference."""

    named: dict[str, list[Assignment]] = field(default_factory=dict)
    computed: list[tuple[re.Pattern[str], Assignment]] = field(default_factory=list)

    def add(self, name: str, item: Assignment) -> None:
        """Record one assignment; each reference in the name can stand for any text."""
        if "$" in name:
            pieces = map(re.escape, NESTING_RE.split(name))
            self.computed.append((re.compile(".*".join(pieces)), item))
        else:
            self.named.setdefault(name, []).append(item)

    def assigned(self, name: str) -> list[Assignment]:
        """Return the assignments whose name is, or can be, this one."""
        fitting = [item for pattern, item in self.computed if pattern.fullmatch(name)]
        return [*self.named.get(name, []), *fitting]


def _line_assignments(line: MakeLine) -> list[tuple[str, Assignment]]:
    """Return the variables one line sets; a form that is not read has no value."""
    match = ASSIGNMENT.fullmatch(line.text)
    if match:
        plain = match["operator"].strip()[0] in ":=?" and "$" not in match["name"]
        value = match["value"] if plain and not line.in_define else None
        return [(match["name"], Assignment(line, match["targets"], value))]
    return [(name, Assignment(line, None, None)) for name in ANY_ASSIGNED.findall(line.text)]


def assignments(lines: Iterable[MakeLine]) -> Variables:
    """Return the assignments below tests/; each line of a define is a value of its name."""
    found, open_names = Variables(), list[str]()
    for line in lines:
        defined = DEFINED_NAME.match(line.text)
        if defined:
            open_names.append(defined[1])
        elif not line.in_define:
            open_names.clear()
        elif ENDEF.match(line.text) and open_names:
            open_names.pop()
        for name in open_names:
            found.add(name, Assignment(line, None, None))
        for name, assignment in _line_assignments(line):
            found.add(name, assignment)
    return found


def _applying(name: str, targets: Sequence[str], known: Variables) -> list[Assignment]:
    """Return the assignments of a variable that no target text keeps away from the test."""
    return [
        item
        for item in known.assigned(name)
        if item.targets is None or any(map(item.concerns, targets))
    ]


def _names(reference: str) -> list[str]:
    """Return each word of a reference that can name a variable, once."""
    words = dict.fromkeys(re.findall(LITERAL_NAME, FUNCTION.sub("", reference)))
    return [word for word in words if NUMBER.fullmatch(word) is None]


def _risk(reference: str, literal: LiteralCmd, known: Variables) -> str:
    """Return RISKY, UNSET or nothing for what the values behind a reference can hold."""
    queue, unset = [reference], False
    for text in queue:
        if TARGET_NAME.fullmatch(text):
            continue
        if ARGUMENT.search(text) or DROP_TEXT.search(text):
            return RISKY
        for name in _names(text):
            items = _applying(name, literal.targets, known)
            values = [item.line.text if item.value is None else item.value for item in items]
            if any(map(DROP_TEXT.search, values)):
                return RISKY
            unset = unset or not (values or name in HARNESS_VARIABLES)
            unset = unset or any("!=" in value for value in values)
            reads = [read for value in values for read in NESTING_RE.findall(value)]
            queue.extend(read for read in dict.fromkeys(reads) if read not in queue)
    return UNSET if unset else ""


def _unread(reference: str, literal: LiteralCmd, known: Variables) -> str:
    """Return the mark that keeps an unread reference visible in the expanded text."""
    # The name is plain text without $, quotes or blanks, so the shell split keeps it whole.
    name = "_".join(re.findall(LITERAL_NAME, reference))
    return f"{UNREAD_START}{_risk(reference, literal, known)}{name}{UNREAD_END}"


def _single_value(name: str, literal: LiteralCmd, known: Variables) -> str:
    """Return the one plain value of the variable for the command, or its unread mark."""
    applying = _applying(name, literal.targets, known)
    scoped = [item for item in applying if item.targets]
    # A target text with a variable in it may not name this test, so file-level values stay open.
    sure = any("$" not in item.targets for item in scoped)
    values = {item.value for item in (scoped if sure else applying)}
    value = values.pop() if len(values) == 1 else None
    return _unread(f"$({name})", literal, known) if value is None else value


def _replacement(reference: str, literal: LiteralCmd, known: Variables) -> str:
    """Return the text for one reference; harness paths and $$ stay, other forms are unread."""
    if reference == "$$":
        return reference
    match = VARIABLE.fullmatch(reference)
    if match is None:
        return _unread(reference, literal, known)
    name = match[1] or match[2] or match[3]
    return name if name in HARNESS_VARIABLES else _single_value(name, literal, known)


def _round(text: str, literal: LiteralCmd, known: Variables) -> str:
    """Replace every reference once; text over MAX_COMMAND characters is an error."""
    parts, size, end = [], 0, 0
    for match in DOLLAR_OR_REFERENCE.finditer(text):
        part = text[end : match.start()] + _replacement(match[0], literal, known)
        end = match.end()
        size += len(part)
        if size > MAX_COMMAND:
            break
        parts.append(part)
    if size + len(text) - end > MAX_COMMAND:
        raise ValueError(f"{literal.line.where}: the command expands over {MAX_COMMAND} characters")
    return "".join([*parts, text[end:]])


def expand(literal: LiteralCmd, known: Variables) -> str:
    """Return the shell text of a command; a variable that never ends expanding is an error."""
    text = literal.text
    for _ in range(MAX_ROUNDS):
        expanded = _round(text, literal, known)
        if expanded == text:
            return text.replace("$$", "$")
        text = expanded
    raise ValueError(f"{literal.line.where}: the command still expands after {MAX_ROUNDS} rounds")


def commands(reading: Reading, targets: Sequence[str]) -> dict[str, list[str]]:
    """Map each wanted target to the expanded texts of its literal CMD lines."""
    known = assignments(reading.lines)
    found: dict[str, list[str]] = {}
    for literal in reading.literals:
        for target in set(targets).intersection(literal.targets):
            own = LiteralCmd(literal.line, (target,), literal.text)
            found.setdefault(target, []).append(expand(own, known))
    return found
