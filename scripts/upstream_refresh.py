#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Fill overlaps reported by the upstream check and write a reviewable patch.

    upstream_refresh.py [--root DIR] run --check-output FILE --patch-out FILE
        Fill the own pulls named in the saved check output and write a patch
        when that fill changes upstream-contributions.json.

Exit status: 1 when the refresh completes, with or without a patch, and 2 on
read, input or fill errors. The overlap scan stays red until the patch lands.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import io
import sys
import tempfile
from datetime import date
from pathlib import Path

if not __package__:
    import series
    import upstream_drift
    import upstream_links
else:
    from scripts import series, upstream_drift, upstream_links

MAX_CHECK_OUTPUT_BYTES = 1024 * 1024
# Match the manual overlap refreshes.
FILL_MAX_AGE_DAYS = 14


class _ArgumentParser(argparse.ArgumentParser):
    """Report CLI input errors through the refresh diagnostic."""

    def error(self, message: str) -> None:
        """Raise an input error with the parser's diagnostic."""
        raise ValueError(message)


def _read_check_output(path: Path) -> str:
    """Read and decode at most one MiB of saved check output."""
    with path.open("rb") as stream:
        data = stream.read(MAX_CHECK_OUTPUT_BYTES + 1)
    if len(data) > MAX_CHECK_OUTPUT_BYTES:
        raise ValueError(f"{path}: check output exceeds {MAX_CHECK_OUTPUT_BYTES} bytes")
    return data.decode("utf-8")


def _reported_pull(line: str) -> int | None:
    """Return the own pull number from a decided relation line."""
    fields = line.split()
    if len(fields) != 5 or fields[-1] == "undecided":
        return None
    own, other = fields[:2]
    if own.isdecimal() and other.isdecimal() and int(other) > 0:
        return int(own) or None
    return None


def _write_patch(path: Path, before: bytes, after: bytes) -> None:
    """Write a Git-applicable manifest diff preserving line endings and EOF."""
    name = series.CONTRIBUTIONS.encode("ascii")
    diff = difflib.diff_bytes(
        difflib.unified_diff,
        list(io.BytesIO(before)),
        list(io.BytesIO(after)),
        fromfile=b"a/" + name,
        tofile=b"b/" + name,
    )
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        staged = Path(directory) / "manifest.patch"
        with staged.open("wb") as patch:
            for line in diff:
                patch.write(line)
                if not line.endswith(b"\n"):
                    patch.write(b"\n\\ No newline at end of file\n")
        staged.replace(path)


def _refresh(
    args: argparse.Namespace,
    fetch: upstream_links.Fetch,
    today: date | None,
    sleep: upstream_links.Sleep | None,
) -> int:
    """Fill the selected pulls and publish a patch for changed manifest bytes."""
    lines = _read_check_output(args.check_output).splitlines()
    pulls = sorted({pull for line in lines if (pull := _reported_pull(line)) is not None})[
        : upstream_drift.MAX_SERIES_ENTRIES
    ]
    if not pulls:
        print("No reported overlaps can be filled.")
        return 1
    manifest = args.root / series.CONTRIBUTIONS
    before = manifest.read_bytes()
    fill_args = ["--root", str(args.root), "fill", "--max-age-days", str(FILL_MAX_AGE_DAYS)]
    for pull in pulls:
        fill_args.extend(("--pull", str(pull)))
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        status = upstream_links.main(fill_args, fetch=fetch, today=today, sleep=sleep)
    if status != 0:
        raise ValueError(f"fill exited with status {status}")
    after = manifest.read_bytes()
    if before == after:
        print("Fill left the contribution manifest unchanged.")
        return 1
    _write_patch(args.patch_out, before, after)
    print("Filled own pulls:", *pulls)
    print(output.getvalue(), end="")
    print(f"Patch: {args.patch_out}")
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
    """Run the overlap refresh and report input, read or fill errors."""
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
