# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Flag drop-mode FATE references that cannot tell a drop from an early end of stream.

A drop-mode test sets the option discard or drop on in its command. If no changed reference of
such a test keeps a frame after a dropped one (first pts above 0, or a pts gap in one stream),
a filter that ends the stream at its first drop passes the same tests.

The command is split into shell words and each word is read as an FFmpeg option string. The
word after -i is a file name, except after -f lavfi, where it is a filter graph; the word after
-metadata is free text. These are errors (rc 2 in the step), never read as "no drop mode": a
make variable without one plain value, when it is the value of a drop option, when a value it can
have names a drop option, or when it stands in a filter graph and is not set below tests/; a
command that is no complete shell text; a reference over MAX_RECORD_LINES lines.
Known limits: only `fate-x: CMD = text` lines that name the target literally are read; the step
names a reference it did not judge because its test has none (CMD :=, a pattern target, $(TESTS):
CMD, or a reference that only the REF of another test names). An unset variable in an argument of
a tests/fate-run.sh function such as video_filter is not an error, nor is one after a valueless
probe option with a stream suffix, such as -bitexact:v. In a reference only stream 0 of
framecrc output and ffprobe records with pts= (compact and default writers) are read; a kept frame
shown in another form is not seen, so the finding can be wrong. An on value written as an
expression, such as +1, and a drop option given by position without its name are not read as on.
Steps of uneven length, as a rounded time base gives, count as a gap.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable, Iterator, Mapping, Sequence
from itertools import pairwise

from scripts.upstream_lint_fate_vars import RISKY, UNREAD_END, UNREAD_START, UNSET

MAX_RECORD_LINES = 100000
DROP_NAMES = frozenset({"discard", "drop"})
# The names av_opt_set() reads as true for a boolean option, and the number 1.
ON_VALUES = frozenset({"1", "true", "y", "yes", "enable", "enabled", "on"})
# Options of ffprobe that take no value (real_options in fftools/ffprobe.c, fftools/opt_common.h).
# parse_option() in fftools/cmdutils.c also reads each as -no<name>, see _valueless().
PROBE_FLAGS = frozenset(
    {
        "-unit",
        "-prefix",
        "-byte_binary_prefix",
        "-sexagesimal",
        "-pretty",
        "-show_data",
        "-show_error",
        "-show_format",
        "-show_frames",
        "-show_packets",
        "-show_programs",
        "-show_stream_groups",
        "-show_streams",
        "-show_chapters",
        "-count_frames",
        "-count_packets",
        "-show_program_version",
        "-show_library_versions",
        "-show_versions",
        "-show_pixel_formats",
        "-show_private_data",
        "-private",
        "-analyze_frames",
        "-bitexact",
        "-find_stream_info",
        "-hide_banner",
        "-report",
    }
)
GRAPH_OPTION = re.compile(r"-(?:vf|af|lavfi|filter(?:_complex)?|bsf|[va]bsf)(?::.*)?")
# av_get_token() text: an escaped character, a quoted run or one plain character.
TOKEN = re.compile(r"\\(.)|'([^']*)(?:'|$)|(.)", re.DOTALL)
UNREAD = re.compile(f"{UNREAD_START}([{RISKY}{UNSET}]?)([^{UNREAD_END}]*){UNREAD_END}")
PROBE_RECORD = re.compile(r"(?:^|\|)pts=(-?\d+)(?=\||$)")
PROBE_STREAM = re.compile(r"(?:^|\|)stream_index=(\d+)(?=\||$)")
PROBE_MEDIA = re.compile(r"(?:^|\|)(?:media|codec)_type=(\w+)(?=\||$)")
FRAMECRC_RECORD = re.compile(r"^0,\s*-?\d+,\s*(-?\d+),")
ADVICE = (
    "no drop-mode reference keeps a frame after a dropped one, so a filter that ends the "
    "stream at its first drop passes; add a test whose input has a frame to drop before "
    "frames to keep (such as tpad=start=1) and reference the kept frames"
)


def _words(command: str) -> list[str]:
    """Split a command into shell words; an option string in one word gives its own words."""
    try:
        words = shlex.split(command)
    except ValueError as error:
        raise ValueError(f"cannot split the command into words ({error}): {command}") from error
    parts: list[str] = []
    for word in words:
        # tests/fate-run.sh passes "-map 0 -c copy" on unquoted, so the shell splits it at blanks.
        parts.extend(word.split() if re.match(r"\s*-\S*\s", word) else [word])
    return parts


def _valueless(option: str) -> bool:
    """Return True for an ffprobe option without a value, also in its -no form."""
    return option in PROBE_FLAGS or (option.startswith("-no") and f"-{option[3:]}" in PROBE_FLAGS)


def _judged_words(command: str) -> Iterator[tuple[str, bool]]:
    """Yield each word that can hold filter options, and whether it must be a filter graph."""
    lavfi, previous = False, ""
    for word in _words(command):
        if previous == "-f":
            lavfi = word == "lavfi"
        elif previous == "-i":
            if lavfi:
                yield word, True
            lavfi = False
        elif not previous.startswith("-metadata"):
            # ffprobe takes the graph itself after -f lavfi, without -i.
            probed = lavfi and (not previous.startswith("-") or _valueless(previous))
            yield word, probed or GRAPH_OPTION.fullmatch(previous) is not None
        previous = word


def _split(text: str, stops: str) -> Iterator[str]:
    """Split at unquoted stop characters and remove one level of quotes and escapes."""
    part = ""
    for escaped, quoted, plain in TOKEN.findall(text):
        if plain and plain in stops:
            yield part
            part = ""
        else:
            part += escaped or quoted or plain
    yield part


def _options(word: str) -> Iterator[tuple[str, str]]:
    """Yield each option name and value; `filter=name=value` starts the options of a filter.

    As in FFmpeg, a graph is split into filters first and the unquoted text of each filter into
    options, so a `:` in a value needs two levels of quoting.
    """
    for item in _split(word, ",;[]"):
        for index, option in enumerate(_split(item, ":")):
            name, _, value = option.partition("=")
            if index == 0 and "=" in value:
                name, _, value = value.partition("=")
            yield name.strip(), value.strip()


def _unread(word: str, graph: bool) -> str | None:
    """Return the first unread variable that can hide a drop option of the word, or None."""
    values = [value for name, value in _options(word) if name in DROP_NAMES]
    marks = [mark for value in values for mark in UNREAD.findall(value)]
    marks.extend(mark for mark in UNREAD.findall(word) if mark[0] == RISKY or graph and mark[0])
    return marks[0][1] if marks else None


def _drops(word: str, graph: bool) -> bool:
    """Return True when the word sets a drop option on; an unread variable is an error."""
    unread = _unread(word, graph)
    if unread is not None:
        text = UNREAD.sub(r"$(\2)", word)
        raise ValueError(
            f"cannot tell whether {text} sets drop mode: the make variable {unread} has no "
            "single plain value below tests/; write the option literally"
        )
    return any(name in DROP_NAMES and value.lower() in ON_VALUES for name, value in _options(word))


def drop_mode(commands: Sequence[str]) -> bool:
    """Return True when any command variant sets a discard or drop option on."""
    # A list, so that an unread variable is an error even beside a drop option that is on.
    return any([_drops(word, graph) for item in commands for word, graph in _judged_words(item)])


def _probe_records(lines: Iterable[str]) -> Iterator[tuple[tuple[str, str], bool, int]]:
    """Yield the stream, whether stream_index names it, and the pts of each ffprobe record.

    The default writer prints the media type, the index and the pts on lines of their own, in this
    order, so a value holds until the next media type or section line.
    """
    held = {"media": "", "stream": ""}
    for line in lines:
        index, media, pts = (p.search(line) for p in (PROBE_STREAM, PROBE_MEDIA, PROBE_RECORD))
        own = {"media": media[1] if media else "", "stream": index[1] if index else ""}
        if line.startswith("[") or (media and "|" not in line):
            held = own
        elif index and "|" not in line:
            held["stream"] = own["stream"]
        if pts:
            kind = line.split("|", 1)[0] if "|" in line else ""
            found = own if "|" in line else held
            name = f"{kind if '=' not in kind else ''}#{found['stream']}"
            yield (name, found["media"]), bool(found["stream"]), int(pts[1])


def _probe_streams(lines: Sequence[str]) -> list[list[int]]:
    """Return the pts per ffprobe stream; records that can mix streams are no evidence.

    Records without stream_index count as one stream only when none of the others has an index,
    all name the same media type and each pts is above the one before it.
    """
    named: dict[tuple[str, str], list[int]] = {}
    unnamed: dict[tuple[str, str], list[int]] = {}
    for key, known, pts in _probe_records(lines):
        (named if known else unnamed).setdefault(key, []).append(pts)
    if named or len(unnamed) != 1:
        return [sorted(set(pts)) for pts in named.values()]
    single = next(iter(unnamed.values()))
    return [single] if all(earlier < later for earlier, later in pairwise(single)) else []


def record_streams(reference: str) -> list[list[int]]:
    """Return the pts of each ffprobe stream and of framecrc stream 0."""
    lines = reference.splitlines()
    if len(lines) > MAX_RECORD_LINES:
        raise ValueError(
            f"reference has {len(lines)} lines, over the {MAX_RECORD_LINES}-line bound"
        )
    frames = [int(match[1]) for match in map(FRAMECRC_RECORD.match, lines) if match]
    return [*_probe_streams(lines), *([sorted(set(frames))] if frames else [])]


def keeps_after_drop(pts: Sequence[int]) -> bool:
    """Return True when records start above pts 0 or skip a step between two records."""
    if not pts:
        return False
    if pts[0] > 0:
        return True
    steps = [later - earlier for earlier, later in pairwise(pts)]
    smallest = min((step for step in steps if step > 0), default=0)
    return smallest > 0 and any(step > smallest for step in steps)


def drop_tests(names: Iterable[str], commands: Mapping[str, Sequence[str]]) -> list[str]:
    """Return the sorted unique test names whose fate-<name> commands are drop-mode."""
    return sorted({name for name in names if drop_mode(commands.get(f"fate-{name}", ()))})


def findings(references: Mapping[str, str], commands: Mapping[str, Sequence[str]]) -> list[str]:
    """Return one finding when changed drop-mode references never keep a frame after a drop."""
    names = drop_tests(references, commands)
    # Every reference is read, and so bounded, before one of them can pass.
    streams = [pts for name in names for pts in record_streams(references[name])]
    if not names or any(map(keeps_after_drop, streams)):
        return []
    return [", ".join(f"fate-{name}" for name in names) + f": {ADVICE}"]
