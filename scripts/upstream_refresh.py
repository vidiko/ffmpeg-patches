#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Fill overlaps reported by the upstream check and write a reviewable patch.

    upstream_refresh.py [--root DIR] run --check-output FILE --patch-out FILE
        Fill the own pulls named in the saved check output and write a patch
        when that fill changes upstream-contributions.json.

Exit status: 1 when the refresh completes, with or without a patch, 2 on read,
input, fill or patch-write errors, and 3 when fill published the manifest and
the patch was written, but fill left its lock cleanup incomplete. Fill reads
the same window as the scan (the manifest checked date minus 7 days). The run
that found the overlaps stays red, and the patch is published only when fill
changes the manifest.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import io
import json
import os
import sys
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

if not __package__:
    import series
    import upstream_drift
    import upstream_links
    import upstream_links_manifest
    import upstream_links_parse
else:
    from scripts import (
        series,
        upstream_drift,
        upstream_links,
        upstream_links_manifest,
        upstream_links_parse,
    )

MAX_CHECK_OUTPUT_BYTES = 1024 * 1024
# Bound the manifest snapshots used to build the patch in memory.
MAX_MANIFEST_BYTES = 16 * 1024 * 1024


class _ArgumentParser(argparse.ArgumentParser):
    """Report CLI input errors through the refresh diagnostic."""

    def error(self, message: str) -> None:
        """Raise an input error with the parser's diagnostic."""
        raise ValueError(message)


def _read_bounded(path: Path, limit: int, label: str) -> bytes:
    """Read a file as bytes and reject content beyond the given limit."""
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path}: {label} exceeds {limit} bytes")
    return data


def _positive_ascii_digits(field: str) -> bool:
    """Check whether the field represents a positive ASCII decimal integer."""
    return field.isascii() and field.isdigit() and bool(field.lstrip("0"))


def _reported_pull(line: str) -> int | None:
    """Return the own pull number from a decided relation line."""
    fields = line.split()
    if len(fields) != 5 or fields[-1] == "undecided":
        return None
    own, other = fields[:2]
    if len(own) <= 9 and _positive_ascii_digits(own) and _positive_ascii_digits(other):
        return int(own)
    return None


def _build_patch(before: bytes, after: bytes) -> bytes:
    """Build a Git-applicable manifest diff preserving line endings and EOF."""
    name = series.CONTRIBUTIONS.encode("ascii")
    diff = list(
        difflib.diff_bytes(
            difflib.unified_diff,
            list(io.BytesIO(before)),
            list(io.BytesIO(after)),
            fromfile=b"a/" + name,
            tofile=b"b/" + name,
        )
    )
    return b"".join(
        [
            line if line.endswith(b"\n") else line + b"\n\\ No newline at end of file\n"
            for line in diff
        ]
    )


def _publish_patch(path: Path, data: bytes) -> None:
    """Replace the destination with a complete patch and clean up on failure."""
    staged_path = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as staged:
            staged_path = Path(staged.name)
            staged.write(data)
        os.replace(staged_path, path)
    except BaseException:
        if staged_path is not None:
            staged_path.unlink(missing_ok=True)
        raise


def _selected_pulls(check_output: Path) -> list[int]:
    """Read saved check output and return bounded sorted decided own pull numbers."""
    saved = _read_bounded(check_output, MAX_CHECK_OUTPUT_BYTES, "check output")
    lines = saved.decode("utf-8").splitlines()
    return sorted({pull for line in lines if (pull := _reported_pull(line)) is not None})[
        : upstream_drift.MAX_SERIES_ENTRIES
    ]


def _fill_max_age_days(before: bytes, run_day: date) -> int:
    """Derive the bounded fill age covering the manifest's overlap scan window."""
    raw = json.loads(before.decode("utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("checked"), str):
        raise ValueError("contribution manifest is missing a string checked date")
    checked = raw["checked"]
    try:
        window = upstream_links.check_window(checked, None)
    except upstream_links_parse.DriftError as exc:
        raise ValueError(exc) from exc
    days = max(upstream_links_manifest.MIN_FILL_MAX_AGE_DAYS, (run_day - window.date()).days)
    limit = upstream_links_manifest.MAX_FILL_MAX_AGE_DAYS
    if days > limit:
        raise ValueError(
            f"checked date {checked} puts the scan window beyond the {limit}-day fill limit"
        )
    return days


def _refresh(
    args: argparse.Namespace,
    fetch: upstream_links.Fetch,
    today: date | None,
    sleep: upstream_links.Sleep | None,
) -> int:
    """Fill the selected pulls and publish a patch for changed manifest bytes."""
    args.patch_out.unlink(missing_ok=True)
    pulls = _selected_pulls(args.check_output)
    if not pulls:
        print("No reported overlaps can be filled.")
        return 1
    manifest = args.root / series.CONTRIBUTIONS
    before = _read_bounded(manifest, MAX_MANIFEST_BYTES, "contribution manifest")
    run_day = upstream_links_parse._run_day(today)
    max_age_days = _fill_max_age_days(before, run_day)
    fill_args = ["--root", str(args.root), "fill", "--max-age-days", str(max_age_days)]
    for pull in pulls:
        fill_args.extend(("--pull", str(pull)))
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        status = upstream_links.main(fill_args, fetch=fetch, today=run_day, sleep=sleep)
    leftovers = upstream_links_manifest.PUBLISHED_WITH_LEFTOVERS
    if status not in (0, leftovers):
        raise ValueError(f"fill exited with status {status}")
    after = _read_bounded(manifest, MAX_MANIFEST_BYTES, "contribution manifest")
    if before == after:
        if status == leftovers:
            raise ValueError(
                f"fill exited with status {status} without changing the contribution manifest"
            )
        print("Fill left the contribution manifest unchanged.")
        return 1
    patch = _build_patch(before, after)
    print("Filled own pulls:", *pulls)
    print(output.getvalue(), end="")
    print(f"Patch: {args.patch_out}", flush=True)
    _publish_patch(args.patch_out, patch)
    if status == leftovers:
        print(
            "upstream_refresh: fill published the manifest "
            f"but left cleanup incomplete (status {status})",
            file=sys.stderr,
        )
        return leftovers
    return 1


def _build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser for the run subcommand."""
    parser = _ArgumentParser(prog="upstream_refresh", description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    run = parser.add_subparsers(dest="command", required=True).add_parser("run")
    run.add_argument("--check-output", type=Path, required=True)
    run.add_argument("--patch-out", type=Path, required=True)
    return parser


def main(
    argv: list[str],
    fetch: upstream_links.Fetch = upstream_links.fetch_forge,
    today: date | None = None,
    *,
    sleep: upstream_links.Sleep | None = None,
) -> int:
    """Run the overlap refresh and report read, input, fill or patch-write errors."""
    try:
        args = _build_parser().parse_args(argv)
        return _refresh(args, fetch, today, sleep)
    except SystemExit as exc:
        return 2 if exc.code else 0
    except (OSError, ValueError) as exc:
        print(f"upstream_refresh: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
