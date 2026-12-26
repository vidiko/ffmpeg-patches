# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Expand make variables of FATE test commands from the assignments below tests/.

A variable counts as known when its assignments give one plain value; those scoped to the test
come before file-level ones, whichever makefile holds them. $(call F,a) becomes the plain value
of F with the arguments in place. A second different value, +=, !=, define, a computed name or
target that may fit, any other function and a variable that is set nowhere leave the reference
unread. It then stays in the text as UNREAD_START name UNREAD_END.
After the start, RISKY says that a value it can have names a drop option or an argument of a
define, and UNSET that a value is not set below tests/ or comes from a shell command. A name
that holds a reference, as in $(OPTS_$(X)), can be each variable that fits, or one that is not
set. Without a mark, no value it can have names a drop option, whichever make picks.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import chain

from scripts.upstream_lint_fate_refs import (
    ASSIGN,
    ASSIGNED_NAME,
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
    _fits,
)

MAX_ROUNDS = 20
MAX_COMMAND = 65536
MAX_READS = 1000
OVER_LENGTH = f"the command expands over {MAX_COMMAND} characters"
# Private-use characters mark a reference that no single plain value replaces.
UNREAD_START, UNREAD_END, RISKY, UNSET = "\ue000", "\ue001", "\ue002", "\ue003"
DROP_TEXT = re.compile(r"\b(?:discard|drop)\b")
DOLLAR_OR_REFERENCE = re.compile(rf"\$\$|{NESTING}")
# $@ and $(@:a%=b%) are made from the name of the test, which holds no option.
TARGET_NAME = re.compile(r"\$(?:@|[({]@[:)}]).*")
VARIABLE = re.compile(r"\$(?:\(([A-Za-z0-9_.-]+)\)|\{([A-Za-z0-9_.-]+)\}|([A-Za-z0-9_]))")
ASSIGNMENT = re.compile(
    rf"(?:(?P<targets>[^=]*?[^:=]):[ \t]*)??{MODIFIERS}"
    rf"(?P<name>{NAME_WORD})(?P<operator>{ASSIGN})[ \t]*(?P<value>.*)"
)
# $1, $(1) and ${1} stand for an argument of a macro; $$ is matched first, as $$1 is shell text.
ARGUMENT = re.compile(r"\$\$|\$(?:([0-9])|\(([0-9]+)\)|\{([0-9]+)\})")
CALL = re.compile(r"\$[({]call[ \t]+(.*)[)}]")
# What stands before the name of a variable in a reference.
NAME_START = re.compile(r"\$[({](?:(?:call|value)[ \t]+)?")
# $(X:a=b) and $(X:%.a=%.b) read X and change the ends of its words.
SUFFIX_CHANGE = re.compile(r"\$[({]([A-Za-z0-9_.-]+):[^=]*=.*[)}]")
# The start of a call to a function of make, whose plain words name no variable. shell is left
# out, so its output counts as not set below tests/.
FUNCTION = re.compile(
    r"\$[({](?:abspath|addprefix|addsuffix|and|basename|call|dir|eval|filter|filter-out"
    r"|findstring|firstword|foreach|if|join|lastword|notdir|or|patsubst|realpath|sort|strip|subst|suffix"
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
        return any(_fits(word.split("%"), target) for word in words)


@dataclass
class Variables:
    """The assignments of each literal name, and those whose name holds a reference."""

    named: dict[str, list[Assignment]] = field(default_factory=dict)
    computed: list[tuple[list[str], Assignment]] = field(default_factory=list)

    def add(self, name: str, item: Assignment) -> None:
        """Record one assignment; each reference in the name can stand for any text."""
        if "$" in name:
            self.computed.append((NESTING_RE.split(name), item))
        else:
            self.named.setdefault(name, []).append(item)

    def assigned(self, name: str) -> list[Assignment]:
        """Return the assignments whose name is, or can be, this one."""
        fitting = [item for literals, item in self.computed if _fits(literals, name)]
        return [*self.named.get(name, []), *fitting]

    def fitting(self, literals: Sequence[str]) -> list[Assignment]:
        """Return the assignments a name with any text between the literals can read."""
        named = (items for name, items in self.named.items() if _fits(literals, name))
        return [*chain.from_iterable(named), *(item for _, item in self.computed)]


def _line_assignments(line: MakeLine) -> list[tuple[str, Assignment]]:
    """Return the variables one line sets; a form that is not read has no value."""
    match = ASSIGNMENT.fullmatch(line.text)
    if match:
        plain = match["operator"].strip()[0] in ":=?" and "$" not in match["name"]
        value = match["value"] if plain and not line.in_define else None
        return [(match["name"], Assignment(line, match["targets"], value))]
    return [(name, Assignment(line, None, None)) for name in ASSIGNED_NAME.findall(line.text)]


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


def _applying(items: Iterable[Assignment], targets: Sequence[str]) -> list[Assignment]:
    """Return the assignments that no target text keeps away from the test."""
    return [item for item in items if item.targets is None or any(map(item.concerns, targets))]


def _call_parts(reference: str) -> list[str]:
    """Return the macro name, literal or not, and the argument texts of $(call F,a,b)."""
    match = CALL.fullmatch(reference)
    parts, depth = [""], 0
    for char in match[1] if match else "":
        depth += (char in "({") - (char in ")}")
        if char == "," and depth == 0:
            parts.append("")
        else:
            parts[-1] += char
    return [parts[0].strip(), *parts[1:]] if match else []


def _call(reference: str) -> list[str]:
    """Return the parts of a call whose macro name is literal, or nothing."""
    parts = _call_parts(reference)
    return parts if parts and re.fullmatch(LITERAL_NAME, parts[0]) else []


def _bind(value: str, call: Sequence[str], line: MakeLine) -> str:
    """Return a macro text with its arguments in place; one that is not given is empty."""
    parts, size, end = [], 0, 0
    for match in ARGUMENT.finditer(value) if call else ():
        index = int(match[1] or match[2] or match[3] or -1)
        given = call[index] if 0 <= index < len(call) else ""
        parts.append(value[end : match.start()] + ("$$" if match[0] == "$$" else given))
        end = match.end()
        size += len(parts[-1])
        if size > MAX_COMMAND:
            break
    if size + len(value) - end > MAX_COMMAND:
        raise ValueError(f"{line.where}: {OVER_LENGTH}")
    return "".join([*parts, value[end:]])


def _reads(text: str) -> list[str]:
    """Return the outermost references of a text; $$1 is shell text."""
    return [read for read in DOLLAR_OR_REFERENCE.findall(text) if read != "$$"]


def _names(reference: str) -> list[str]:
    """Return each word of a reference that can name a variable, without nested references."""
    changed = SUFFIX_CHANGE.fullmatch(reference)
    if changed:
        return [changed[1]]
    if FUNCTION.match(reference):
        return _call(reference)[:1]
    words = dict.fromkeys(re.findall(LITERAL_NAME, reference))
    return [word for word in words if NUMBER.fullmatch(word) is None]


def _computed_name(reference: str) -> list[str]:
    """Return the literals around the references in the name a reference reads, or nothing."""
    start, call = NAME_START.match(reference), _call_parts(reference)
    if start is None or (FUNCTION.match(reference) and not call):
        return []
    name = call[0] if call else reference[start.end() : -1]
    literals = NESTING_RE.split(name)
    for index, literal in enumerate(literals):
        # The text after : changes the ends of the words, as in $(X$(Y):a=b).
        if ":" in literal:
            literals[index:] = [literal.partition(":")[0]]
            break
    return literals if len(literals) > 1 else []


def _read_items(reference: str, known: Variables) -> list[tuple[list[Assignment], bool]]:
    """Return the assignments behind each name of a reference, and whether the harness sets it."""
    found = [(known.assigned(name), name in HARNESS_VARIABLES) for name in _names(reference)]
    literals = _computed_name(reference)
    # A computed name can fit an assignment and still be one that nothing sets.
    return [*found, (known.fitting(literals), False), ([], False)] if literals else found


def _values(items: Iterable[Assignment], reference: str, literal: LiteralCmd) -> list[str]:
    """Return each text the assignments give the command, with the arguments of a call."""
    call = _call_parts(reference)
    texts = (
        item.line.text if item.value is None else item.value
        for item in _applying(items, literal.targets)
    )
    return [_bind(text, call, literal.line) for text in texts]


def _risk(reference: str, literal: LiteralCmd, known: Variables) -> str:
    """Return RISKY, UNSET or nothing for what the values behind a reference can hold."""
    queue, unset = [reference], False
    for text in queue:
        if TARGET_NAME.fullmatch(text):
            continue
        if ARGUMENT.fullmatch(text) or DROP_TEXT.search(text):
            return RISKY
        # Without its first character the text shows the references nested in it.
        reads = _reads(text[1:])
        for items, harness in _read_items(text, known):
            values = _values(items, text, literal)
            if any(map(DROP_TEXT.search, values)):
                return RISKY
            unset = unset or not (values or harness)
            unset = unset or any("!=" in value for value in values)
            reads.extend(read for value in values for read in _reads(value))
        queue.extend(read for read in dict.fromkeys(reads) if read not in queue)
        if len(queue) > MAX_READS:
            raise ValueError(f"{literal.line.where}: over {MAX_READS} references to follow")
    return UNSET if unset else ""


def _unread(reference: str, literal: LiteralCmd, known: Variables) -> str:
    """Return the mark that keeps an unread reference visible in the expanded text."""
    # The name is plain text without $, quotes or blanks, so the shell split keeps it whole.
    name = "_".join(re.findall(LITERAL_NAME, reference))
    return f"{UNREAD_START}{_risk(reference, literal, known)}{name}{UNREAD_END}"


def _single_value(name: str, literal: LiteralCmd, known: Variables) -> str | None:
    """Return the one plain value of the variable for the command, or None."""
    applying = _applying(known.assigned(name), literal.targets)
    scoped = [item for item in applying if item.targets]
    # A target text with a variable in it may not name this test, so file-level values stay open.
    sure = any("$" not in item.targets for item in scoped)
    values = {item.value for item in (scoped if sure else applying)}
    return values.pop() if len(values) == 1 else None


def _replacement(reference: str, literal: LiteralCmd, known: Variables) -> str:
    """Return the text for one reference; harness paths and $$ stay, other forms are unread."""
    if reference == "$$":
        return reference
    match, call = VARIABLE.fullmatch(reference), _call(reference)
    name = match[1] or match[2] or match[3] if match else "".join(call[:1])
    if match and name in HARNESS_VARIABLES:
        return name
    value = _single_value(name, literal, known) if name else None
    return _unread(reference, literal, known) if value is None else _bind(value, call, literal.line)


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
        raise ValueError(f"{literal.line.where}: {OVER_LENGTH}")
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
