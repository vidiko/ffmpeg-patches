#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""List own open FFmpeg forge pull requests whose mergeable flag is false.

The live scan reads at most 5 pages of open pull requests filtered by
poster=<login> with a 30 s deadline per HTTP GET; a listing longer than one
page is read twice, the two reads are compared on pull number, mergeable,
head.ref, URL and poster, and any difference or a repeated pull exits 2. With
--from-json FILE, FFMPEG_FORGEJO_LOGIN must be set; the script reads one
regular file of at most 16 MiB and makes no network or keyring access. Prints
one tab-separated stdout line per non-mergeable pull:
<number>\\tmergeable=false\\t<head.ref>\\t<html_url>
and one stderr summary line:
open_pulls=N mergeable_false=M login=LOGIN read_from=T1 read_to=T2

Exit status: 0 when no pull is mergeable=false, 1 when at least one pull is
mergeable=false, and 2 on invalid settings, network or HTTP errors, a refused
URL, a malformed, duplicate, changed or incomplete listing, or an unreadable
stub file. The forge can transiently report mergeable=false while still
checking a pull right after a push; a rerun clears that state.
"""

import argparse
import http.client
import json
import os
import stat
import sys
import urllib.error
import urllib.parse

try:
    import fairy_unanswered
    import forge_settings
except ModuleNotFoundError:
    from scripts import fairy_unanswered, forge_settings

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


def classify(pulls, login):
    """Return mergeable-false pull rows for login sorted ascending by number."""
    if not isinstance(pulls, list):
        raise ValueError("expected a list of pulls")
    conflicts = []
    for row in pulls:
        _validate_pull_shape(row)
        if row["user"].get("login") != login:
            raise ValueError(f"pull {row['number']} poster does not match {login!r}")
        if row["mergeable"] is False:
            conflicts.append(row)
    return sorted(conflicts, key=lambda item: item["number"])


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


def _read_stub_file(path):
    """Read and decode a bounded JSON pull listing from a regular stub file."""
    try:
        raw = _read_regular_bytes(path, MAX_STUB_BYTES)
        return json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"cannot read {path}: {error}") from error


def _pull_fingerprint(row):
    """Return the classification and output fields of one validated pull row."""
    return (
        row["number"],
        row["mergeable"],
        row["head"]["ref"],
        row["html_url"],
        row["user"].get("login"),
    )


def _read_pull_snapshot(path, page_size):
    """Read one bounded pull listing and return rows with their fingerprints."""
    pulls = fairy_unanswered.paginated(path, max_pages=MAX_PAGES, older="pulls")
    if len(pulls) >= MAX_PAGES * page_size:
        raise RuntimeError(
            f"incomplete pull listing: reached {MAX_PAGES} full pages ({len(pulls)} pulls)"
        )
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
    pulls, first_fingerprints = _read_pull_snapshot(path, page_size)
    if len(pulls) < page_size:
        return pulls
    second_pulls, second_fingerprints = _read_pull_snapshot(path, page_size)
    if second_fingerprints != first_fingerprints:
        raise RuntimeError("pull listing changed during the read; rerun upstream_conflicts")
    return second_pulls


def _parse_args(argv):
    """Parse command-line options for live or saved pull classification."""
    parser = argparse.ArgumentParser(
        prog="upstream_conflicts",
        description="List own open FFmpeg forge pull requests with mergeable=false.",
    )
    parser.add_argument(
        "--from-json",
        metavar="FILE",
        help="Classify a saved JSON pull listing without network access.",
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


def _read_and_classify(from_json, user_login):
    """Read pulls from the forge or a stub file and classify conflicts."""
    read_from = fairy_unanswered.utc_now()
    pulls = _read_forge_pulls(user_login) if from_json is None else _read_stub_file(from_json)
    read_to = fairy_unanswered.utc_now()
    conflicts = classify(pulls, user_login)
    return pulls, conflicts, read_from, read_to


def main(argv):
    """Validate settings, read and classify open pulls, and report exit status."""
    args = _parse_args(argv)
    user_login = _resolve_login(args.from_json is None)
    if user_login is None:
        return 2
    try:
        pulls, conflicts, read_from, read_to = _read_and_classify(args.from_json, user_login)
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
    if conflicts:
        print(
            "\n".join(
                f"{row['number']}\tmergeable=false\t{row['head']['ref']}\t{row['html_url']}"
                for row in conflicts
            ),
            flush=True,
        )
    print(
        f"open_pulls={len(pulls)} mergeable_false={len(conflicts)} login={user_login} "
        f"read_from={read_from} read_to={read_to}",
        file=sys.stderr,
    )
    return 1 if conflicts else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
