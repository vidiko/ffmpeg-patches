# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Flag empty FATE references whose test command can exit 0 after an error.

An empty reference compares no output, so only the exit status decides the test. The command is
read literally from one top-level `fate-x: CMD = text` line; no make variable is ever expanded.
Any other line read as one that can set CMD or a harness variable for the test is a finding.
Known limits: a target name that make joins from a $(call) or from pieces inside a word is not
followed, and variables other than CMD and the harness ones are not looked at.
A command that is expected to fail may fail for any reason, a misspelled program included.
A variable target also concerns the test when an assignment holds a literal `fate-` name piece
that the test name starts with. A name built from references, as in FATE_X-$(CONFIG_Y) or
C$(E)MD, is read with a wildcard per reference; a target that nests references always concerns.
The text is an allow-list: a test program run by path with plain arguments, or one command
followed by a last top-level `; test $$? -eq N` (N not 0) or `; test $$? -ne 0`, which expects a
failure; that command starts with a function tests/fate-run.sh defines or a program path, so no
`!`, grouping or shell builtin such as exec or exit.
Its `$` references are harness placeholders only. It holds no single quote, because
tests/Makefile passes the command to the shell in single quotes, and no backslash before
; or #, because make removes that one before the shell reads the text.
Every other form is a finding, ffprobe and bare ffmpeg to the null muxer included.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from functools import lru_cache

# FATE harness paths and suffixes; tests/Makefile sets FFMPEG.
HARNESS_VARIABLES = frozenset({"TARGET_PATH", "TARGET_SAMPLES", "EXESUF", "PROGSSUF", "FFMPEG"})
# Capture a flat name in the lookahead, then consume its exact reference spelling.
MAKE_DOLLAR = re.compile(
    r"\$\$|\$(?:(?=[({]?((?<=\()[^()]*(?=\))|(?<=\{)[^{}]*(?=\})|(?<=\$)[^$({]))"
    r"(?:\(\1\)|\{\1\}|\1)|[({])"
)
MAKE_PLACEHOLDER = r"(?:\$\([A-Za-z0-9_]+\)|\$\{[A-Za-z0-9_]+\})"
# A path segment that is .. once every reference in it is empty.
PARENT_SEGMENT = r"\.".join([rf"{MAKE_PLACEHOLDER}*"] * 3)
TEST_PROGRAM = re.compile(
    rf"(?!\S*/{PARENT_SEGMENT}(?:/|$))"
    r"(?:\$(?:\(TARGET_PATH\)|\{TARGET_PATH\})/)?"
    rf"(?:lib[a-z0-9_]+|tools|tests)/(?:[A-Za-z0-9_./-]|{MAKE_PLACEHOLDER})+"
)
PLAIN_ARGUMENT = re.compile(rf"(?:[A-Za-z0-9_./=:+,@%-]|{MAKE_PLACEHOLDER})+")
COMMAND_WORD = re.compile(rf"(?:[A-Za-z0-9_./-]|{MAKE_PLACEHOLDER})+")
MAKE_QUOTED = re.compile(r"\\[;#]")
FUNCTION_DEFINITION = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)[ \t]*\(\)", re.MULTILINE)
EXIT_STATUS_TEST = re.compile(r"\s*test \$\$\? -(?P<op>eq|ne) (?P<code>\d+)\s*")
SCAN_START = ("", False)
MAKEFILE = "tests/Makefile"
MODIFIER_WORDS = frozenset({"override", "export", "private", "unexport"})
RESERVED_WORDS = MODIFIER_WORDS | {"define", "undefine"}
# Any make assignment operator: =, :=, ::=, :::=, +=, ?=, !=.
ASSIGN = r"[ \t]*(?::{0,3}|[+?!])="
MODIFIERS = r"(?:(?:override|export|private|unexport)[ \t]+)*"
LITERAL_NAME = r"[A-Za-z0-9_.+-]+"
# A reference is $(...), ${...} or $x; a target word is literal text and references.
REFERENCE = r"\$(?:\([^()]*\)|\{[^{}]*\}|[^$(){}])"
REFERENCE_RE = re.compile(REFERENCE)
HOLE = re.compile(f"{REFERENCE}|%")
# A reference may nest others: one alternative per bracket form, five levels deep.
_ROUND, _CURLY = r"[^()]*", r"[^{}]*"
for _ in range(5):
    _ROUND, _CURLY = rf"(?:[^()]|\({_ROUND}\))*", rf"(?:[^{{}}]|\{{{_CURLY}\}})*"
NESTING = rf"\$(?:\({_ROUND}\)|\{{{_CURLY}\}}|[^$(){{}}])"
NESTING_RE = re.compile(NESTING)
# A literal name piece starts with fate- and ends before % , ) } $, or at a - or _ before a blank.
# Known limit: a name split inside a word, as in $(addprefix fate,-t), is no piece.
NAME_PIECE = re.compile(
    r"(?<![A-Za-z0-9_.+%-])(fate-[A-Za-z0-9_.+-]*)(?:(?=[%,)}$])|(?<=[-_])(?=\s|$))"
)
# Text right after `$(subst ` is the text subst removes; it never builds a name.
SUBST_REMOVED = re.compile(r"\$[({]subst[ \t]+\Z")
TARGET_WORD = re.compile(rf"(?:{REFERENCE}|[^\s$(){{}},:;=])+")
COMMENT = re.compile(r"(?<!\\)#")
LITERAL_CMD = re.compile(
    rf"({LITERAL_NAME}(?:[ \t]+{LITERAL_NAME})*)[ \t]*:[ \t]*CMD[ \t]*=[ \t]*(.*)"
)
CMD_ASSIGN = re.compile(rf"(?<![A-Za-z0-9_])CMD{ASSIGN}")
CMD_WORD = re.compile(r"(?<![A-Za-z0-9_])CMD(?![A-Za-z0-9_])")
_HARNESS_NAMES = "|".join(sorted(HARNESS_VARIABLES))
HARNESS_ASSIGN = re.compile(rf"(?<![A-Za-z0-9_])({_HARNESS_NAMES}){ASSIGN}")
HARNESS_WORD = re.compile(rf"(?<![A-Za-z0-9_])({_HARNESS_NAMES})(?![A-Za-z0-9_])")
DEFINE = re.compile(rf"{MODIFIERS}define\b")
# The variable name before an assignment operator or after define, references included.
NAME_WORD = rf"(?:{NESTING}|[A-Za-z0-9_.-])+"
ASSIGNED_NAME = re.compile(rf"(?<!\$)({NAME_WORD}){ASSIGN}")  # $$2 is shell text
DEFINED_NAME = re.compile(rf"{MODIFIERS}define[ \t]+({NAME_WORD})")
HARNESS_VALUE = re.compile(rf"(?:[A-Za-z0-9_./-]|{MAKE_PLACEHOLDER})*")
# define opens a block only before a blank or the end of a line, and not as a variable name.
OPENS_DEFINE = re.compile(rf"{MODIFIERS}define(?=[ \t]|$)(?!{ASSIGN})")
# Inside a define body make reads only these two words, before a blank or the end of a line.
BODY_DEFINE = re.compile(r"define(?=[ \t]|$)")
ENDEF = re.compile(r"endef(?=[ \t]|$)")
MODIFIER_ONLY = re.compile(MODIFIERS)
MODIFIER_TAIL = re.compile(r"(?:(?:^|\s)(?:override|export|private|unexport))*\s*$")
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


def fate_functions(source: str) -> frozenset[str]:
    """Return the names of the shell functions a tests/fate-run.sh text defines at line start."""
    return frozenset(FUNCTION_DEFINITION.findall(source))


def _allowed_head(word: str, functions: AbstractSet[str]) -> bool:
    """Return True for a function fate-run.sh defines or a program path, never a shell builtin."""
    return word in functions or ("/" in word and COMMAND_WORD.fullmatch(word) is not None)


def _expects_failure(command: str, functions: AbstractSet[str]) -> bool:
    """Return True for one allowed command then a last `; test $$?` that exit status 0 fails."""
    separators = _separators(command)
    if separators is None or [char for _, char in separators] != [";"]:
        return False
    cut = separators[-1][0]
    head = command[:cut].split()
    match = EXIT_STATUS_TEST.fullmatch(command, cut + 1)
    if not head or not _allowed_head(head[0], functions) or match is None:
        return False
    code = int(match["code"])
    return code != 0 if match["op"] == "eq" else code == 0


def _foreign(command: str) -> str | None:
    """Return the first make reference that is no harness placeholder, or None."""
    for match in MAKE_DOLLAR.finditer(command):
        if match[0] != "$$" and match[1] not in HARNESS_VARIABLES:
            return match[0]
    return None


def accepted(command: str, functions: AbstractSet[str]) -> bool:
    """Return True when an empty reference cannot hide an error of this command.

    A single quote would end the quoted argument that tests/Makefile puts the command in, and
    make removes a backslash before ; or #, so the shell would read other text than this one.
    """
    if "'" in command or MAKE_QUOTED.search(command) or _foreign(command) is not None:
        return False
    return _test_program_run(command.split()) or _expects_failure(command, functions)


def _label(command: str) -> str:
    """Name a command by its first token, or by its first two tokens after run."""
    tokens = command.split()
    if not tokens:
        return "an empty command"
    return " ".join(tokens[:2]) if tokens[0] == "run" else tokens[0]


@dataclass(frozen=True)
class MakeLine:
    """One logical makefile line, its first physical line number, define headers and tab state."""

    file: str
    number: int
    text: str
    defines: tuple[str, ...]
    tab: bool

    @property
    def in_define(self) -> bool:
        """Return True for a define header, a line of its body and an inner endef."""
        return bool(self.defines)

    @property
    def where(self) -> str:
        """Return the file:line label that messages use."""
        return f"{self.file}:{self.number}"


@dataclass(frozen=True)
class LiteralCmd:
    """A line `fate-x: CMD = text` with literal targets, outside define."""

    line: MakeLine
    targets: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class CmdLine:
    """A non-literal line that can set CMD, with the text before each CMD assignment."""

    line: MakeLine
    prefixes: tuple[str, ...]


@dataclass(frozen=True)
class Reading:
    """Every logical line, the literal CMD lines, the other CMD lines and the harness refusals."""

    lines: list[MakeLine]
    literals: list[LiteralCmd]
    setters: list[CmdLine]
    harness: list[tuple[MakeLine, str]]


def _logical_lines(text: str) -> list[tuple[int, str, bool]]:
    """Join backslash continuations; return each first line number, text and leading-tab state."""
    joined: list[tuple[int, str, bool]] = []
    start, tab, parts = 0, False, []
    for number, raw in enumerate(text.split("\n"), 1):
        piece = raw.removesuffix("\r")
        if not parts:
            start, tab = number, piece.startswith("\t")
        if (len(piece) - len(piece.rstrip("\\"))) % 2:
            parts.append(piece[:-1].strip())
            continue
        parts.append(piece.strip())
        joined.append((start, " ".join(parts), tab))
        parts = []
    if parts:
        joined.append((start, " ".join(parts), tab))
    return joined


def _as_make(headers: tuple[str, ...], text: str, tab: bool, tab_opens: bool) -> tuple[str, ...]:
    """Return the open headers after a line; in a body only an unindented bare word counts."""
    if tab and (headers or not tab_opens):
        return headers
    if not headers:
        return (text,) if OPENS_DEFINE.match(text) else ()
    if ENDEF.match(text):
        return headers[:-1]
    return (*headers, text) if BODY_DEFINE.match(text) else headers


def _by_word(headers: tuple[str, ...], text: str) -> tuple[str, ...]:
    """Return the open headers after a line when every define and endef word counts."""
    if headers and re.match(r"endef\b", text):
        return headers[:-1]
    return (*headers, text) if DEFINE.match(text) else headers


def _without_comment(line: str) -> str:
    """Return the line up to its #, which a literal CMD line keeps after a ; as in make."""
    cut = COMMENT.split(line, 1)[0].strip()
    return line.strip() if ";" in cut and LITERAL_CMD.fullmatch(cut) else cut


def _scan(files: Mapping[str, str]) -> list[MakeLine]:
    """Return every logical line of every file with the headers of the define blocks round it.

    Whether a line with a leading tab opens a block depends on the rule before it, so the
    blocks are read with such openings, without them and by word, and every header is kept.
    """
    lines = []
    for name in sorted(files):
        tabs: tuple[str, ...] = ()
        plain: tuple[str, ...] = ()
        loose: tuple[str, ...] = ()
        for number, joined, tab in _logical_lines(files[name]):
            before = (*tabs, *plain, *loose)
            cut = _without_comment(joined)
            text = joined.strip() if before else cut  # a define body keeps its # text
            tabs = _as_make(tabs, text if tabs else cut, tab, tab_opens=True)
            plain = _as_make(plain, text if plain else cut, tab, tab_opens=False)
            loose = _by_word(loose, cut)
            inside = tuple(dict.fromkeys((*before, *tabs, *plain, *loose)))
            lines.append(MakeLine(name, number, text, inside, tab))
    return lines


def _literal(line: MakeLine) -> LiteralCmd | None:
    """Read `target... : CMD = text` with literal targets and no modifier or tab, else None."""
    match = None if line.in_define or line.tab else LITERAL_CMD.fullmatch(line.text)
    if match is None:
        return None
    targets = tuple(match[1].split())
    if RESERVED_WORDS.intersection(targets):
        return None
    return LiteralCmd(line, targets, match[2])


def _names(text: str, target: str) -> bool:
    """Return True when the text holds the target as a whole word."""
    return (
        re.search(rf"(?<![A-Za-z0-9_.+%-]){re.escape(target)}(?![A-Za-z0-9_.+%-])", text)
        is not None
    )


def _piece_names(text: str, target: str) -> bool:
    """Return True when the text holds a literal name piece that the target starts with."""
    pieces = (
        m[1] for m in NAME_PIECE.finditer(text) if not SUBST_REMOVED.search(text[: m.start()])
    )
    return any(target.startswith(piece) for piece in pieces)


def _reference_name(reference: str) -> str | None:
    """Return the variable a plain reference reads, None for a function call or other form."""
    inner = reference[2:-1] if reference[1] in "({" else reference[1:]
    return inner if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", inner) else None


def _fits(literals: Sequence[str], name: str) -> bool:
    """Return True when the name is the literals in order with any text between them.

    Each literal takes its first place, so the time is bounded; a regex could backtrack for hours.
    """
    first, *middle = literals
    if not middle:
        return name == first
    last = middle.pop()
    end = len(name) - len(last)
    if not (name.startswith(first) and name.endswith(last)):
        return False
    place = len(first)
    for literal in middle:
        found = name.find(literal, place, end)
        if found < 0:
            return False
        place = found + len(literal)
    return place <= end


@lru_cache(maxsize=1 << 16)
def _computed_names(text: str) -> tuple[tuple[int, tuple[str, ...]], ...]:
    """Return the start and the literal parts of each assigned name that holds a reference."""
    matches = [*ASSIGNED_NAME.finditer(text), *DEFINED_NAME.finditer(text)]
    return tuple(
        (match.start(1), tuple(NESTING_RE.split(match[1]))) for match in matches if "$" in match[1]
    )


def _computed_starts(text: str, name: str) -> list[int]:
    """Return where the text assigns a computed name that can be the given name."""
    if "$" not in text:
        return []
    return [start for start, literals in _computed_names(text) if _fits(literals, name)]


def _defines(header: str, name: str) -> bool:
    """Return True when a define header names the variable, literally or with wildcards."""
    match = DEFINED_NAME.match(header)
    return match is not None and _fits(NESTING_RE.split(match[1]), name)


def _variable_names(lines: Sequence[MakeLine], reference: str, target: str) -> bool:
    """Return True when an assignment of the variable, or of one it reads, names the target."""
    name = _reference_name(reference)
    if name is None:
        return True
    queue = [name]
    for current in queue:
        assign = re.compile(rf"(?<![A-Za-z0-9_.-]){re.escape(current)}{ASSIGN}")
        for line in lines:
            if (
                not assign.search(line.text)
                and not _computed_starts(line.text, current)
                and not any(_defines(header, current) for header in line.defines)
            ):
                continue
            if _names(line.text, target) or _piece_names(line.text, target):
                return True
            reads = map(_reference_name, REFERENCE_RE.findall(line.text))
            queue.extend(dict.fromkeys(item for item in reads if item and item not in queue))
    return False


def _word_concerns(word: str, target: str, lines: Sequence[MakeLine]) -> bool:
    """Return True when a make target word, read with wildcards, can be the target."""
    holes = HOLE.findall(word)
    if not holes:
        return word == target
    literals = HOLE.split(word)
    if any(literals):
        return _fits(literals, target)
    return "%" in holes or any(_variable_names(lines, hole, target) for hole in holes)


def _prefix_concerns(prefix: str, target: str, lines: Sequence[MakeLine]) -> bool:
    """Return True when the text before a CMD assignment can scope it to the target."""
    tail = MODIFIER_TAIL.search(prefix)
    head = prefix[: tail.start()] if tail else prefix
    if ":" not in head:
        return "override" in prefix.split()
    if any("$" in reference[1:] for reference in NESTING_RE.findall(head)):
        return True
    return any(_word_concerns(word, target, lines) for word in TARGET_WORD.findall(head))


def _cmd_prefixes(text: str) -> list[str]:
    """Return the text before each CMD assignment, or before CMD on a define line."""
    prefixes = [text[: match.start()] for match in CMD_ASSIGN.finditer(text)]
    prefixes.extend(text[:start] for start in _computed_starts(text, "CMD"))
    word = CMD_WORD.search(text)
    if not prefixes and word and DEFINE.match(text):
        prefixes.append(text[: word.start()])
    return prefixes


def _concerns(setter: CmdLine, target: str, lines: Sequence[MakeLine]) -> bool:
    """Return True when a line that can set CMD may do so for the target."""
    return _names(setter.line.text, target) or any(
        _prefix_concerns(prefix, target, lines) for prefix in setter.prefixes
    )


def _file_level_harness(line: MakeLine, match: re.Match[str]) -> bool:
    """Return True for a plain file-level harness assignment that tests/Makefile may hold."""
    value = line.text[match.end() :].strip()
    return (
        line.file == MAKEFILE
        and not line.in_define
        and MODIFIER_ONLY.fullmatch(line.text[: match.start()]) is not None
        and not match[0].endswith("!=")
        and HARNESS_VALUE.fullmatch(value) is not None
        and _foreign(value) is None
    )


def _harness_refusals(
    lines: Sequence[MakeLine], literal_lines: AbstractSet[MakeLine]
) -> list[tuple[MakeLine, str]]:
    """List each harness assignment the reader refuses; tests/Makefile may set them file-level."""
    refused = []
    for line in filter(lambda item: item not in literal_lines, lines):
        for match in HARNESS_ASSIGN.finditer(line.text):
            if not _file_level_harness(line, match):
                refused.append((line, match[1]))
        refused.extend(
            (line, name) for name in sorted(HARNESS_VARIABLES) if _computed_starts(line.text, name)
        )
        word = HARNESS_WORD.search(line.text)
        if word and DEFINE.match(line.text):
            refused.append((line, word[1]))
    return refused


def _setters(lines: Sequence[MakeLine], literal_lines: AbstractSet[MakeLine]) -> list[CmdLine]:
    """Keep each non-literal line that can set CMD, with its prefixes computed once."""
    found = []
    for line in filter(lambda item: item not in literal_lines, lines):
        prefixes = _cmd_prefixes(line.text)
        if prefixes:
            found.append(CmdLine(line, tuple(prefixes)))
    return found


def read_files(files: Mapping[str, str]) -> Reading:
    """Read the makefile texts once into lines, CMD lines and refused harness lines."""
    lines = _scan(files)
    literals = [literal for literal in map(_literal, lines) if literal is not None]
    literal_lines = {item.line for item in literals}
    harness = _harness_refusals(lines, literal_lines)
    return Reading(lines, literals, _setters(lines, literal_lines), harness)


def _wanted(target: str) -> str:
    """Name the one form this check reads."""
    return f'write one literal line "{target}: CMD = run tests/..."'


def _other_reason(target: str, others: Sequence[MakeLine]) -> str | None:
    """Explain the first other line that can set CMD for the target."""
    if not others:
        return None
    return f"{others[0].where} sets CMD in a form this check does not read; {_wanted(target)}"


def _literal_reason(target: str, own: Sequence[LiteralCmd]) -> str | None:
    """Explain a target with several literal CMD lines or a line with several targets."""
    if len(own) > 1:
        sites = ", ".join(item.line.where for item in own)
        return f"CMD is set on {len(own)} literal lines ({sites}); {_wanted(target)}"
    if len(own[0].targets) > 1:
        return f"{own[0].line.where} sets CMD for several targets at once; {_wanted(target)}"
    return None


def _harness_reason(refused: Sequence[tuple[MakeLine, str]]) -> str | None:
    """Explain the first refused harness assignment."""
    if not refused:
        return None
    line, name = refused[0]
    return f"{line.where} assigns harness variable {name}; only tests/Makefile may, with plain text"


def _command_reason(literal: LiteralCmd, functions: AbstractSet[str]) -> str | None:
    """Explain a literal command that the allow-list does not accept."""
    if accepted(literal.text, functions):
        return None
    where, foreign = literal.line.where, _foreign(literal.text)
    if foreign:
        return f"{where} reads {foreign}, which this check never expands; write the literal text"
    return f"`{_label(literal.text)}` ({where}) can exit 0 after an error; {ADVICE}"


def _finding(target: str, reading: Reading, functions: AbstractSet[str]) -> str | None:
    """Return the finding for one empty reference, or None when its command is accepted."""
    own = [item for item in reading.literals if target in item.targets]
    others = [item.line for item in reading.setters if _concerns(item, target, reading.lines)]
    if not own and not others:
        return f"{target}: empty reference and no CMD in tests/fate"
    reason = _other_reason(target, others)
    if reason is None and own:
        reason = _literal_reason(target, own)
    if reason is None:
        reason = _harness_reason(reading.harness)
    if reason is None and own:
        reason = _command_reason(own[0], functions)
    return f"{target}: empty reference, but {reason}" if reason else None


def findings(
    empty_refs: Sequence[str], files: Mapping[str, str], functions: AbstractSet[str]
) -> list[str]:
    """Return one finding per empty reference whose CMD is not one accepted literal line."""
    reading = read_files(files)
    found = [_finding(f"fate-{name}", reading, functions) for name in sorted(set(empty_refs))]
    return [item for item in found if item]
