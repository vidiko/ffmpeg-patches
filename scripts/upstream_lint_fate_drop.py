# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Flag drop-mode FATE references that cannot tell a drop from an early end of stream.

A drop-mode test sets discard or drop to 1, true, yes or on in its command. If no changed
reference of such a test keeps a frame after a dropped one (first pts above 0, or a pts gap),
a filter that ends the stream at its first drop passes the same tests. A reference over
MAX_RECORD_LINES lines is an error (rc 2 in the step), never judged on a cut prefix.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from itertools import pairwise

MAX_RECORD_LINES = 100000
# An option starts after a separator or quote and ends at one; drop=1 inside a file name does not.
DROP_OPTION = re.compile(
    r"(?<![^\s:='\"])(?<!-i )(?:discard|drop)="
    r"(?:(['\"])(?:1|true|yes|on)\1|(?:1|true|yes|on))(?=$|[\s:,;\[\]'\"\\])"
)
PROBE_RECORD = re.compile(r"(?:^|\|)pts=(-?\d+)(?=\||$)")
FRAMECRC_RECORD = re.compile(r"^0,\s*-?\d+,\s*(-?\d+),")
ADVICE = (
    "no drop-mode reference keeps a frame after a dropped one, so a filter that ends the "
    "stream at its first drop passes; add a test whose input has a frame to drop before "
    "frames to keep (such as tpad=start=1) and reference the kept frames"
)


def drop_mode(commands: Sequence[str]) -> bool:
    """Return True when any command variant sets a discard or drop option on."""
    return any(DROP_OPTION.search(command) for command in commands)


def record_pts(reference: str) -> list[int]:
    """Return the pts of ffprobe pts= records and framecrc stream 0 records, in order."""
    lines = reference.splitlines()
    if len(lines) > MAX_RECORD_LINES:
        raise ValueError(
            f"reference has {len(lines)} lines, over the {MAX_RECORD_LINES}-line bound"
        )
    values: list[int] = []
    for line in lines:
        match = PROBE_RECORD.search(line) or FRAMECRC_RECORD.match(line)
        if match:
            values.append(int(match.group(1)))
    return values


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
    records = [record_pts(references[name]) for name in names]
    if not names or any(keeps_after_drop(pts) for pts in records):
        return []
    return [", ".join(f"fate-{name}" for name in names) + f": {ADVICE}"]
