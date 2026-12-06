#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""List own open FFmpeg forge pull requests whose mergeable flag is false.

Reads open pull requests filtered by poster=<login> with a 30 s request
deadline per HTTP GET, or classifies a saved JSON list via --from-json FILE.
Prints one tab-separated stdout line per non-mergeable pull:
<number>\\tmergeable=false\\t<head.ref>\\t<html_url>
and one stderr summary line:
open_pulls=N mergeable_false=M login=LOGIN read_from=T1 read_to=T2

Exit status: 0 when no pull is mergeable=false, 1 when at least one pull is
mergeable=false, and 2 on invalid settings, network or HTTP errors, a refused
URL, a malformed or possibly incomplete listing, or an unreadable stub file.
The forge can transiently report mergeable=false while still checking a pull
right after a push; a rerun clears that state.
"""

import argparse
import json
import sys
import urllib.error
import urllib.parse
from pathlib import Path

try:
    import fairy_unanswered
    import forge_settings
except ModuleNotFoundError:
    from scripts import fairy_unanswered, forge_settings

MAX_PAGES = 20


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


def _read_stub_file(path):
    """Read and decode a JSON pull listing from a local stub file."""
    try:
        with Path(path).open(encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"cannot read {path}: {error}") from error


def _read_forge_pulls(login):
    """Read bounded open pull pages for login and fail if the cap is reached."""
    fairy_unanswered.PAGE_CACHE.clear()
    page_size = fairy_unanswered.discover_page_size()
    quoted = urllib.parse.quote(login, safe="")
    pulls = fairy_unanswered.paginated(
        f"/pulls?state=open&poster={quoted}",
        max_pages=MAX_PAGES,
        older="pulls",
    )
    if len(pulls) >= MAX_PAGES * page_size:
        raise RuntimeError(
            f"incomplete pull listing: reached {MAX_PAGES} full pages ({len(pulls)} pulls)"
        )
    return pulls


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
    """Close the response body when an OSError is an urllib HTTPError."""
    if isinstance(error, urllib.error.HTTPError):
        error.close()


def _resolve_login(use_forge):
    """Validate and return the configured login, or None on settings failure."""
    try:
        user_login = forge_settings.login()
        if use_forge:
            fairy_unanswered.api_url()
        return user_login
    except (ValueError, RuntimeError) as error:
        print(f"upstream_conflicts: {error}", file=sys.stderr)
        return None
    except OSError as error:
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
    except OSError as error:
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
