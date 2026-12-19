#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""List own open FFmpeg forge pulls with merge conflicts or no open manifest row.

The live scan filters open pulls by poster=<login> and uses a 30 s timeout
for each HTTP GET. Each read must reach an empty page within 5 pages or the
scan exits 2. A full first page or multiple nonempty pages trigger a second read.
Any difference in pull number, mergeable, head.ref, URL or poster, or a
repeated pull, exits 2.

With --from-json FILE, set FFMPEG_FORGEJO_LOGIN. The script reads one regular
file of at most 16 MiB for the saved listing without network or keyring access.
With --unrecorded it also reads the manifest as a second file.

By default, print one tab-separated stdout line per non-mergeable pull:
<number>\\tmergeable=false\\t<head.ref>\\t<html_url>
and one stderr summary line:
open_pulls=N mergeable_false=M login=LOGIN read_from=T1 read_to=T2

With --unrecorded, report pulls without a matching row in state "open" in
upstream-contributions.json or --manifest FILE (regular file, at most 16 MiB).
Every row must have an integer number and a string state.
The stdout lines and stderr summary become:
<number>\\tunrecorded\\t<head.ref>\\t<html_url>
open_pulls=N unrecorded=M login=LOGIN read_from=T1 read_to=T2

Exit 0 for no findings, 1 for any findings and 2 for invalid settings, network
or HTTP errors, a refused URL, a malformed listing or an unreadable or invalid
input file. A repeated pull or a changed or incomplete listing causes exit 2
only in the live scan. The forge can transiently report
mergeable=false while checking a pull right after a push.
"""

import argparse
import http.client
import json
import os
import stat
import sys
import urllib.error
import urllib.parse
from pathlib import Path

try:
    import fairy_unanswered
    import forge_settings
    import series
except ModuleNotFoundError:
    from scripts import fairy_unanswered, forge_settings, series

MAX_PAGES = 5
# About three times a 5-page listing at the largest measured pull object.
MAX_STUB_BYTES = 16 * 1024 * 1024


def _validate_pull_shape(row):
    """Validate the required field types of one forge pull-request object."""
    if not isinstance(row, dict):
        raise ValueError("expected a dict for pull")
    number = row.get("number")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise ValueError(f"invalid pull number: {number!r}")
    if not isinstance(row.get("user"), dict):
        raise ValueError(f"pull {number} missing user object")
    if not isinstance(row.get("mergeable"), bool):
        raise ValueError(f"pull {number} mergeable must be a bool")
    head = row.get("head")
    if (
        not isinstance(row.get("html_url"), str)
        or not isinstance(head, dict)
        or not isinstance(head.get("ref"), str)
    ):
        raise ValueError(f"pull {number} missing html_url or head.ref")


def classify(pulls: object, login: str, *, recorded: set[int] | None = None) -> list[dict]:
    """Validate own pulls and sort conflicts or unrecorded pulls by number."""
    if not isinstance(pulls, list):
        raise ValueError("expected a list of pulls")
    findings = []
    for row in pulls:
        _validate_pull_shape(row)
        if row["user"].get("login") != login:
            raise ValueError(f"pull {row['number']} poster does not match {login!r}")
        report = row["mergeable"] is False if recorded is None else row["number"] not in recorded
        if report:
            findings.append(row)
    return sorted(findings, key=lambda item: item["number"])


def _read_regular_bytes(path, max_bytes):
    """Read at most max_bytes from a regular file opened non-blocking."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    fd_owned = True
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError(f"cannot read {path}: not a regular file")
        if info.st_size > max_bytes:
            raise RuntimeError(f"cannot read {path}: file exceeds {max_bytes} bytes")
        fd_owned = False
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read(max_bytes + 1)
    finally:
        if fd_owned:
            os.close(fd)
    if len(raw) > max_bytes:
        raise RuntimeError(f"cannot read {path}: file exceeds {max_bytes} bytes")
    return raw


def _reject_constant(token: str) -> None:
    """Reject non-JSON numeric constants accepted by the default decoder."""
    raise ValueError(f"invalid JSON constant {token}")


def _read_stub_file(path):
    """Decode a bounded saved listing or manifest and reject duplicate keys."""
    try:
        raw = _read_regular_bytes(path, MAX_STUB_BYTES)
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=series.refuse_duplicates,
            parse_constant=_reject_constant,
        )
    except (OSError, ValueError, RecursionError) as error:
        raise RuntimeError(f"cannot read {path}: {error}") from error


def _open_manifest_numbers(path: Path) -> set[int]:
    """Validate every manifest row and collect pull numbers from open rows."""
    manifest = _read_stub_file(path)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("contributions"), list):
        raise RuntimeError(f"{path}: contributions must be a list")
    numbers = set()
    for index, row in enumerate(manifest["contributions"]):
        number = row.get("number") if isinstance(row, dict) else None
        if isinstance(number, bool) or not isinstance(number, int):
            raise RuntimeError(f"{path}: contributions[{index}] must have an integer number")
        state = row.get("state")
        if not isinstance(state, str):
            raise RuntimeError(f"{path}: contributions[{index}] must have a string state")
        if state == "open":
            numbers.add(number)
    return numbers


def _pull_fingerprint(row):
    """Return the classification and output fields of one validated pull row."""
    return (
        row["number"],
        row["mergeable"],
        row["head"]["ref"],
        row["html_url"],
        row["user"].get("login"),
    )


def _read_pull_snapshot(path):
    """Read one bounded pull listing and return rows with their fingerprints."""
    try:
        pulls = fairy_unanswered.paginated(path, max_pages=MAX_PAGES, until_empty=True)
    except fairy_unanswered.IncompleteListing as error:
        raise RuntimeError(f"incomplete pull listing: {error}") from error
    numbers = set()
    fingerprints = []
    for row in pulls:
        _validate_pull_shape(row)
        number = row["number"]
        if number in numbers:
            raise RuntimeError(f"duplicate pull number in listing: {number}")
        numbers.add(number)
        fingerprints.append(_pull_fingerprint(row))
    return pulls, frozenset(fingerprints)


def _read_forge_pulls(login):
    """Read bounded open pull pages for login and re-read multi-page listings."""
    fairy_unanswered.PAGE_CACHE.clear()
    page_size = fairy_unanswered.discover_page_size()
    quoted = urllib.parse.quote(login, safe="")
    path = f"/pulls?state=open&poster={quoted}"
    pulls, first_fingerprints = _read_pull_snapshot(path)
    if pulls.nonempty_pages <= 1 and len(pulls) < page_size:
        return pulls
    second_pulls, second_fingerprints = _read_pull_snapshot(path)
    if second_fingerprints != first_fingerprints:
        raise RuntimeError("pull listing changed during the read; rerun upstream_conflicts")
    return second_pulls


def _parse_args(argv):
    """Parse command-line options for live or saved pull classification."""
    parser = argparse.ArgumentParser(
        prog="upstream_conflicts",
        description="List own open FFmpeg forge pulls with conflicts or no open manifest row.",
    )
    parser.add_argument(
        "--from-json",
        metavar="FILE",
        help="Classify a saved JSON pull listing without network access.",
    )
    parser.add_argument(
        "--unrecorded",
        action="store_true",
        help='List pulls without a manifest row in state "open" instead of merge conflicts.',
    )
    parser.add_argument(
        "--manifest",
        metavar="FILE",
        type=Path,
        default=series.ROOT / series.CONTRIBUTIONS,
        help="Read this contribution manifest with --unrecorded (default: %(default)s).",
    )
    return parser.parse_args(argv)


def _close_if_http_error(error):
    """Close the response body when an error is an urllib HTTPError."""
    if isinstance(error, urllib.error.HTTPError):
        error.close()


def _resolve_login(use_forge):
    """Validate and return the configured login, or None on settings failure."""
    try:
        if use_forge:
            user_login = forge_settings.login()
            fairy_unanswered.api_url()
            return user_login
        raw_login = os.environ.get("FFMPEG_FORGEJO_LOGIN")
        if raw_login is None:
            raise ValueError("FFMPEG_FORGEJO_LOGIN must be set with --from-json")
        return forge_settings.validate_login(raw_login)
    except (ValueError, RuntimeError) as error:
        print(f"upstream_conflicts: {error}", file=sys.stderr)
        return None
    except (OSError, http.client.HTTPException) as error:
        print(f"upstream_conflicts: {error}", file=sys.stderr)
        _close_if_http_error(error)
        return None


def _read_and_classify(
    args: argparse.Namespace, user_login: str
) -> tuple[int, list[dict], str, str]:
    """Read one listing and classify it for the selected check."""
    read_from = fairy_unanswered.utc_now()
    pulls = (
        _read_forge_pulls(user_login) if args.from_json is None else _read_stub_file(args.from_json)
    )
    read_to = fairy_unanswered.utc_now()
    recorded = _open_manifest_numbers(args.manifest) if args.unrecorded else None
    findings = classify(pulls, user_login, recorded=recorded)
    return len(pulls), findings, read_from, read_to


def main(argv):
    """Validate settings, read and classify open pulls, and report exit status."""
    args = _parse_args(argv)
    user_login = _resolve_login(args.from_json is None)
    if user_login is None:
        return 2
    try:
        total, findings, read_from, read_to = _read_and_classify(args, user_login)
    except fairy_unanswered.RefusedURL as error:
        print(f"upstream_conflicts: refused URL: {error}", file=sys.stderr)
        return 2
    except (KeyError, TypeError, ValueError) as error:
        print(f"upstream_conflicts: malformed API response: {error}", file=sys.stderr)
        return 2
    except RuntimeError as error:
        print(f"upstream_conflicts: {error}", file=sys.stderr)
        return 2
    except (OSError, http.client.HTTPException) as error:
        print(f"upstream_conflicts: {error}", file=sys.stderr)
        _close_if_http_error(error)
        return 2
    label = "unrecorded" if args.unrecorded else "mergeable=false"
    counter = "unrecorded" if args.unrecorded else "mergeable_false"
    if findings:
        print(
            "\n".join(
                f"{row['number']}\t{label}\t{row['head']['ref']}\t{row['html_url']}"
                for row in findings
            ),
            flush=True,
        )
    print(
        f"open_pulls={total} {counter}={len(findings)} login={user_login} "
        f"read_from={read_from} read_to={read_to}",
        file=sys.stderr,
    )
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
