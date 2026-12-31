# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Network-free tests for upstream pull-request conflict detection."""

import contextlib
import http.client
import io
import json
import os
import subprocess  # nosec B404 - fixed local script invocation in CLI tests.
import sys
import tempfile
import unittest
import unittest.mock
import urllib.error
from pathlib import Path

import yaml

from scripts import upstream_conflicts as conflicts

fairy = conflicts.fairy_unanswered
ROOT = Path(__file__).resolve().parent.parent


def _pull(number, mergeable, login="lusoris"):
    """Build one forge pull-request fixture row."""
    return {
        "number": number,
        "user": {"login": login},
        "mergeable": mergeable,
        "html_url": f"https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/{number}",
        "head": {
            "ref": f"branch-{number}",
            "sha": f"{number:040x}",
        },
        "base": {"ref": "master"},
    }


def _run_main(*argv):
    """Invoke conflicts.main while capturing standard output and standard error."""
    output = io.StringIO()
    errors = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
        rc = conflicts.main(list(argv))
    return rc, output.getvalue(), errors.getvalue()


def _write_json(directory, name, payload):
    """Write a JSON fixture payload to a named file and return its path."""
    path = Path(directory) / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _write_open_manifest(directory, number):
    """Record one pull as open in the fixture manifest."""
    row = {"number": number, "state": "open"}
    return _write_json(directory, "manifest.json", {"contributions": [row]})


def _run_cli(*args, timeout=30):
    """Execute upstream_conflicts.py with an explicit environment and deadline."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("FFMPEG_FORGEJO_")}
    env["FFMPEG_FORGEJO_LOGIN"] = "lusoris"
    return subprocess.run(  # nosec B603 - fixed local script and test arguments.
        [sys.executable, str(ROOT / "scripts" / "upstream_conflicts.py"), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _paged_get(sequences, counts, path):
    """Serve page-size-2 settings or the next queued listing page while counting reads."""
    if path == "https://code.ffmpeg.org/api/v1/settings/api":
        return {"max_response_items": 2}
    index = counts.get(path, 0)
    counts[path] = index + 1
    return sequences[path][index]


class UpstreamConflictsTest(unittest.TestCase):
    """Exercise upstream conflict detection and workflow configuration offline."""

    def setUp(self):
        """Forbid network I/O and set a deterministic forge login."""
        login_env = unittest.mock.patch.dict(os.environ)
        login_env.start()
        self.addCleanup(login_env.stop)
        for name in ("HOST", "REPO", "BOT_REVIEWER", "LOGIN", "PULL_PAGE"):
            os.environ.pop(f"FFMPEG_FORGEJO_{name}", None)
        os.environ["FFMPEG_FORGEJO_LOGIN"] = "lusoris"
        fairy.PAGE_CACHE.clear()
        network = unittest.mock.patch.object(
            fairy.urllib.request, "urlopen", side_effect=AssertionError("network forbidden")
        )
        network.start()
        self.addCleanup(network.stop)
        transport = unittest.mock.patch.object(
            fairy.urllib.request.AbstractHTTPHandler,
            "do_open",
            side_effect=AssertionError("network forbidden"),
        )
        transport.start()
        self.addCleanup(transport.stop)

    def test_unrecorded_until_row_added(self) -> None:
        """Report a missing pull once and clear the finding when its row is added."""
        with tempfile.TemporaryDirectory() as tmp:
            listing = _write_json(tmp, "pulls.json", [_pull(42, True)])
            manifest = _write_json(tmp, "manifest.json", {"contributions": []})
            args = ("--from-json", str(listing), "--unrecorded", "--manifest", str(manifest))
            missing = _run_cli(*args)
            self.assertEqual(missing.returncode, 1, missing.stderr)
            self.assertEqual(
                missing.stdout,
                "42\tunrecorded\tbranch-42\thttps://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/42\n",
            )
            self.assertRegex(
                missing.stderr,
                r"^open_pulls=1 unrecorded=1 login=lusoris read_from=\S+ read_to=\S+\n\Z",
            )
            _write_open_manifest(tmp, 42)
            recorded = _run_cli(*args)
            self.assertEqual((recorded.returncode, recorded.stdout), (0, ""), recorded.stderr)
            self.assertIn("open_pulls=1 unrecorded=0 login=lusoris ", recorded.stderr)

    def test_recorded_conflict_only_fails_default_check(self) -> None:
        """Keep merge conflicts independent of missing manifest rows in both modes."""
        with tempfile.TemporaryDirectory() as tmp:
            listing = _write_json(tmp, "pulls.json", [_pull(42, False)])
            manifest = _write_open_manifest(tmp, 42)
            args = ("--from-json", str(listing))
            rc, stdout, stderr = _run_main(*args, "--unrecorded", "--manifest", str(manifest))
            self.assertEqual((rc, stdout), (0, ""), stderr)
            self.assertIn("open_pulls=1 unrecorded=0 login=lusoris ", stderr)
            normal = _run_main(*args)
            ignored = _run_main(*args, "--manifest", str(Path(tmp) / "missing"))
            self.assertEqual(ignored[:2], normal[:2])
        self.assertEqual(normal[0], 1)
        self.assertEqual(
            normal[1],
            "42\tmergeable=false\tbranch-42\thttps://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/42\n",
        )
        self.assertIn("open_pulls=1 mergeable_false=1 login=lusoris ", normal[2])

    def test_unrecorded_sorted_across_manifest_states(self) -> None:
        """Report only pulls with merged or closed rows, sorted by pull number."""
        rows = [
            {"number": 3, "state": "open"},
            {"number": 11, "state": "merged"},
            {"number": 2, "state": "closed"},
        ]
        pulls = [_pull(11, True), _pull(3, True), _pull(2, False)]
        with tempfile.TemporaryDirectory() as tmp:
            listing = _write_json(tmp, "pulls.json", pulls)
            manifest = _write_json(tmp, "manifest.json", {"contributions": rows})
            rc, stdout, stderr = _run_main(
                "--unrecorded", "--from-json", str(listing), "--manifest", str(manifest)
            )
        self.assertEqual(rc, 1, stderr)
        self.assertEqual(
            stdout,
            "2\tunrecorded\tbranch-2\thttps://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/2\n"
            "11\tunrecorded\tbranch-11\thttps://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/11\n",
        )
        self.assertRegex(
            stderr, r"^open_pulls=3 unrecorded=2 login=lusoris read_from=\S+ read_to=\S+\n\Z"
        )

    def test_unrecorded_accepts_open_row_alongside_closed_row(self) -> None:
        """Accept an open row for the same number in either row order."""
        rows = [{"number": 42, "state": "closed"}, {"number": 42, "state": "open"}]
        with tempfile.TemporaryDirectory() as tmp:
            listing = _write_json(tmp, "pulls.json", [_pull(42, True)])
            for entries in (rows, rows[::-1]):
                with self.subTest(entries=entries):
                    manifest = _write_json(tmp, "manifest.json", {"contributions": entries})
                    rc, stdout, stderr = _run_main(
                        "--unrecorded", "--from-json", str(listing), "--manifest", str(manifest)
                    )
                    self.assertEqual((rc, stdout), (0, ""), stderr)
                    self.assertIn("open_pulls=1 unrecorded=0 login=lusoris ", stderr)

    def test_unrecorded_empty_live_listing(self) -> None:
        """Read the repository manifest and succeed when the forge lists no pulls."""
        with (
            unittest.mock.patch.object(conflicts, "_read_forge_pulls", return_value=[]) as read,
            unittest.mock.patch.object(
                conflicts, "_read_regular_bytes", return_value=b'{"contributions":[]}'
            ) as files,
        ):
            rc, stdout, stderr = _run_main("--unrecorded")
        read.assert_called_once_with("lusoris")
        files.assert_called_once_with(
            ROOT / "upstream-contributions.json", conflicts.MAX_STUB_BYTES
        )
        self.assertEqual((rc, stdout), (0, ""), stderr)
        self.assertIn("open_pulls=0 unrecorded=0 login=lusoris ", stderr)

    def test_unrecorded_rejects_invalid_manifests(self) -> None:
        """Fail before reporting pulls for unreadable, oversized or malformed manifests."""
        with (
            tempfile.TemporaryDirectory() as tmp,
            unittest.mock.patch.object(conflicts, "MAX_STUB_BYTES", 512),
        ):
            listing = _write_json(tmp, "pulls.json", [_pull(1, True)])
            manifest = Path(tmp) / "manifest.json"
            cases = {
                "missing": None,
                "oversized": '{"contributions":[]}'.ljust(conflicts.MAX_STUB_BYTES + 1),
                "non-json": "{",
                "non-json constant": '{"contributions":[],"extra":NaN}',
                "duplicate key": '{"contributions":[{"number":true,"number":1,"state":"open"}]}',
                "non-object root": "[]",
                "missing contributions": "{}",
                "non-list": '{"contributions":{}}',
                "non-object row": '{"contributions":[1]}',
                "missing number": '{"contributions":[{"state":"closed"}]}',
                "bool number": '{"contributions":[{"number":true,"state":"open"}]}',
                "string number": '{"contributions":[{"number":"1","state":"merged"}]}',
                "missing state": '{"contributions":[{"number":1}]}',
                "non-string state": '{"contributions":[{"number":2,"state":false}]}',
            }
            for name, contents in cases.items():
                with self.subTest(case=name):
                    if contents is not None:
                        manifest.write_text(contents, encoding="utf-8")
                    rc, stdout, stderr = _run_main(
                        "--unrecorded", "--from-json", str(listing), "--manifest", str(manifest)
                    )
                    self.assertEqual((rc, stdout), (2, ""), stderr)
                    self.assertTrue(stderr.startswith("upstream_conflicts: "), stderr)

    def test_planted_red_stub(self):
        """Report the single mergeable-false pull from a saved listing and exit 1."""
        with tempfile.TemporaryDirectory() as tmp:
            stub = _write_json(
                tmp,
                "red.json",
                [_pull(25713, True), _pull(25664, False), _pull(25707, True)],
            )
            rc, stdout, stderr = _run_main("--from-json", str(stub))
        self.assertEqual(rc, 1)
        self.assertEqual(
            stdout,
            "25664\tmergeable=false\tbranch-25664\t"
            "https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25664\n",
        )
        self.assertIn("open_pulls=3 mergeable_false=1 login=lusoris read_from=", stderr)
        self.assertIn(" read_to=", stderr)

    def test_planted_green_stub(self):
        """Return 0 with empty stdout when every saved pull has mergeable true."""
        with tempfile.TemporaryDirectory() as tmp:
            stub = _write_json(
                tmp,
                "green.json",
                [_pull(25713, True), _pull(25664, True), _pull(25707, True)],
            )
            rc, stdout, stderr = _run_main("--from-json", str(stub))
        self.assertEqual(rc, 0)
        self.assertEqual(stdout, "")
        self.assertIn("open_pulls=3 mergeable_false=0 login=lusoris read_from=", stderr)

    def test_forge_red_and_green(self):
        """Query open pulls filtered by poster=lusoris and return 1 or 0 accordingly."""
        listing_path = "/pulls?state=open&poster=lusoris&limit=10&page=1"
        empty_path = "/pulls?state=open&poster=lusoris&limit=10&page=2"
        settings_path = "https://code.ffmpeg.org/api/v1/settings/api"
        red_rows = [_pull(25713, True), _pull(25664, False), _pull(25707, True)]
        green_rows = [_pull(25713, True), _pull(25664, True), _pull(25707, True)]
        for rows, expected_rc, expected_false in ((red_rows, 1, 1), (green_rows, 0, 0)):
            calls = []
            routes = {settings_path: {"max_response_items": 50}, listing_path: rows, empty_path: []}
            with (
                self.subTest(expected_rc=expected_rc),
                unittest.mock.patch.object(
                    fairy,
                    "get",
                    side_effect=lambda path, table=routes, seen=calls: (
                        seen.append(path) or table[path]
                    ),
                ),
            ):
                rc, stdout, stderr = _run_main()
            self.assertEqual(rc, expected_rc)
            self.assertEqual(calls, [settings_path, listing_path, empty_path])
            self.assertIn("poster=lusoris", calls[1])
            if expected_rc == 1:
                self.assertEqual(
                    stdout,
                    "25664\tmergeable=false\tbranch-25664\t"
                    "https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25664\n",
                )
            else:
                self.assertEqual(stdout, "")
            self.assertIn(
                f"open_pulls=3 mergeable_false={expected_false} login=lusoris",
                stderr,
            )

    def test_unrecorded_after_short_page(self) -> None:
        """Report a missing row on page two and verify both short pages twice."""
        pages = [[_pull(1, True)], [_pull(2, True)], []]
        with (
            tempfile.TemporaryDirectory() as tmp,
            unittest.mock.patch.object(
                fairy, "get", side_effect=[{"max_response_items": 50}, *pages, *pages]
            ) as get,
        ):
            manifest = _write_open_manifest(tmp, 1)
            rc, stdout, stderr = _run_main("--unrecorded", "--manifest", str(manifest))
        self.assertEqual(rc, 1, stderr)
        self.assertEqual(
            stdout, "2\tunrecorded\tbranch-2\thttps://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/2\n"
        )
        self.assertIn("open_pulls=2 unrecorded=1", stderr)
        self.assertEqual(
            get.call_args_list[1:],
            [
                unittest.mock.call(f"/pulls?state=open&poster=lusoris&limit=10&page={page}")
                for page in (1, 2, 3, 1, 2, 3)
            ],
        )

    def test_conflict_after_short_page(self) -> None:
        """Report a conflict beyond a short first page in the default mode."""
        pages = [[_pull(1, True)], [_pull(2, False)], []]
        with unittest.mock.patch.object(
            fairy, "get", side_effect=[{"max_response_items": 50}, *pages, *pages]
        ) as get:
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 1, stderr)
        self.assertEqual(
            stdout, "2\tmergeable=false\tbranch-2\thttps://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/2\n"
        )
        self.assertIn("open_pulls=2 mergeable_false=1", stderr)
        self.assertEqual(get.call_count, 7)

    def test_short_pages_changed_on_reread(self) -> None:
        """Reject a changed second page even when all pulls fit in one requested page."""
        first = [[_pull(1, True)], [_pull(2, False)], []]
        second = [[_pull(1, True)], [_pull(2, True)], []]
        with unittest.mock.patch.object(
            fairy, "get", side_effect=[{"max_response_items": 50}, *first, *second]
        ):
            rc, stdout, stderr = _run_main()
        self.assertEqual((rc, stdout), (2, ""), stderr)
        self.assertIn("pull listing changed", stderr)

    def test_short_pages_exhaust_cap(self) -> None:
        """Refuse a listing without an empty page and print no partial findings."""
        limit = fairy.max_pull_pages(10)
        pages = [[_pull(number, False)] for number in range(1, limit + 1)]
        with unittest.mock.patch.object(
            fairy, "get", side_effect=[{"max_response_items": 50}, *pages]
        ) as get:
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 2, stderr)
        self.assertEqual(stdout, "")
        self.assertEqual(get.call_count, 1 + limit)
        self.assertTrue(stderr.startswith("upstream_conflicts: incomplete pull listing"))
        self.assertIn("/pulls?state=open&poster=lusoris", stderr)
        self.assertIn("21 pages", stderr)
        self.assertNotIn("warning", stderr)

    def test_empty_page_at_cap(self) -> None:
        """Accept an empty last allowed page after short pages."""
        limit = fairy.max_pull_pages(10)
        pages = [[_pull(number, True)] for number in range(1, limit)] + [[]]
        with unittest.mock.patch.object(
            fairy, "get", side_effect=[{"max_response_items": 50}, *pages, *pages]
        ) as get:
            rc, stdout, stderr = _run_main()
        self.assertEqual((rc, stdout), (0, ""), stderr)
        self.assertIn(f"open_pulls={limit - 1} mergeable_false=0", stderr)
        self.assertEqual(get.call_count, 1 + 2 * limit)

    def test_unread_page_stops_scan(self) -> None:
        """Exit 2 without findings when a page stays unread after its one retry."""
        page_1 = "/pulls?state=open&poster=lusoris&limit=10&page=1"
        page_2 = "/pulls?state=open&poster=lusoris&limit=10&page=2"
        rows = [_pull(number, False) for number in range(1, 11)]
        for error in (
            TimeoutError("timed out"),
            urllib.error.URLError("unreachable"),
            http.client.IncompleteRead(b""),
        ):
            with (
                self.subTest(error=type(error).__name__),
                unittest.mock.patch.object(
                    fairy, "get", side_effect=[{"max_response_items": 50}, rows, error, error]
                ) as get,
                unittest.mock.patch.object(fairy.time, "sleep") as sleep,
            ):
                rc, stdout, stderr = _run_main()
                self.assertEqual((rc, stdout), (2, ""), stderr)
                self.assertIn("warning: pull list page not read", stderr)
                self.assertNotIn("open_pulls=", stderr)
                self.assertEqual(
                    [call.args[0] for call in get.call_args_list[1:]], [page_1, page_2, page_2]
                )
                sleep.assert_called_once_with(10)

    def test_retry_that_succeeds(self) -> None:
        """Report every conflict when the second try of one page answers."""
        page_1 = [_pull(number, True) for number in range(1, 11)]
        page_2 = [_pull(11, False)]
        with (
            unittest.mock.patch.object(
                fairy,
                "get",
                side_effect=[
                    {"max_response_items": 50},
                    page_1,
                    TimeoutError("timed out"),
                    page_2,
                    [],
                    page_1,
                    page_2,
                    [],
                ],
            ) as get,
            unittest.mock.patch.object(fairy.time, "sleep") as sleep,
        ):
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 1, stderr)
        self.assertEqual(
            stdout,
            "11\tmergeable=false\tbranch-11\thttps://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/11\n",
        )
        self.assertIn("open_pulls=11 mergeable_false=1", stderr)
        self.assertEqual(get.call_count, 8)
        sleep.assert_called_once_with(10)

    def test_full_last_page(self) -> None:
        """Read the empty page behind a full last page and keep every pull."""
        page_1 = [_pull(number, True) for number in range(1, 11)]
        page_2 = [_pull(number, number != 20) for number in range(11, 21)]
        with unittest.mock.patch.object(
            fairy,
            "get",
            side_effect=[{"max_response_items": 50}, *([page_1, page_2, []] * 2)],
        ) as get:
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 1, stderr)
        self.assertTrue(stdout.startswith("20\tmergeable=false\t"), stdout)
        self.assertIn("open_pulls=20 mergeable_false=1", stderr)
        self.assertEqual(
            get.call_args_list[3],
            unittest.mock.call("/pulls?state=open&poster=lusoris&limit=10&page=3"),
        )

    def test_malformed_page_is_not_retried(self) -> None:
        """Exit 2 at once when a pull page is not a list."""
        with (
            unittest.mock.patch.object(
                fairy, "get", side_effect=[{"max_response_items": 50}, {"message": "error"}]
            ) as get,
            unittest.mock.patch.object(fairy.time, "sleep") as sleep,
        ):
            rc, stdout, stderr = _run_main()
        self.assertEqual((rc, stdout), (2, ""), stderr)
        self.assertIn("expected a list", stderr)
        self.assertEqual(get.call_count, 2)
        sleep.assert_not_called()

    def test_page_size_override(self) -> None:
        """Ask for the configured page size, capped by the forge limit."""
        for raw, forge_limit, wanted in (
            ("", 50, 10),
            ("50", 50, 50),
            ("1", 50, 1),
            ("30", 20, 20),
        ):
            with (
                self.subTest(raw=raw, forge_limit=forge_limit),
                unittest.mock.patch.dict(os.environ, {"FFMPEG_FORGEJO_PULL_PAGE": raw}),
                unittest.mock.patch.object(
                    fairy, "get", side_effect=[{"max_response_items": forge_limit}, []]
                ) as get,
            ):
                rc, _, stderr = _run_main()
                self.assertEqual(rc, 0, stderr)
                self.assertEqual(
                    get.call_args_list[1],
                    unittest.mock.call(f"/pulls?state=open&poster=lusoris&limit={wanted}&page=1"),
                )

    def test_invalid_page_size_reported_before_network(self) -> None:
        """Exit 2 and name the setting before any request."""
        for raw in ("0", "51", "08", "ten", "10\n"):
            with (
                self.subTest(raw=raw),
                unittest.mock.patch.dict(os.environ, {"FFMPEG_FORGEJO_PULL_PAGE": raw}),
                unittest.mock.patch.object(fairy, "get") as get,
                unittest.mock.patch.object(conflicts.forge_settings, "login") as login,
            ):
                rc, stdout, stderr = _run_main()
                self.assertEqual((rc, stdout), (2, ""))
                self.assertIn("invalid FFMPEG_FORGEJO_PULL_PAGE", stderr)
                get.assert_not_called()
                login.assert_not_called()

    def test_empty_first_page(self) -> None:
        """Finish an empty listing after the first page without a second read."""
        with unittest.mock.patch.object(
            fairy, "get", side_effect=[{"max_response_items": 50}, []]
        ) as get:
            rc, stdout, stderr = _run_main()
        self.assertEqual((rc, stdout), (0, ""), stderr)
        self.assertIn("open_pulls=0 mergeable_false=0", stderr)
        self.assertEqual(get.call_count, 2)

    def test_paginated_stops_on_short_page(self) -> None:
        """Stop generic pagination at the first short page."""
        rows = [_pull(1, True)]
        with unittest.mock.patch.object(
            fairy, "get", side_effect=[{"max_response_items": 50}, rows]
        ) as get:
            self.assertEqual(fairy.paginated("/pulls"), rows)
        self.assertEqual(get.call_count, 2)

    def test_second_page_read(self):
        """Follow pagination to page 2 and report a mergeable-false pull found there."""
        routes = {
            "https://code.ffmpeg.org/api/v1/settings/api": {"max_response_items": 2},
            "/pulls?state=open&poster=lusoris&limit=2&page=1": [
                _pull(25713, True),
                _pull(25707, True),
            ],
            "/pulls?state=open&poster=lusoris&limit=2&page=2": [_pull(25664, False)],
            "/pulls?state=open&poster=lusoris&limit=2&page=3": [],
        }
        with unittest.mock.patch.object(fairy, "get", side_effect=routes.__getitem__):
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 1)
        self.assertEqual(
            stdout,
            "25664\tmergeable=false\tbranch-25664\t"
            "https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25664\n",
        )
        self.assertIn("open_pulls=3 mergeable_false=1 login=lusoris", stderr)

    def test_incomplete_listing(self):
        """Exit 2 when every page up to the configured page cap is full."""
        routes = {"https://code.ffmpeg.org/api/v1/settings/api": {"max_response_items": 2}}
        for page in range(1, fairy.max_pull_pages(2) + 1):
            routes[f"/pulls?state=open&poster=lusoris&limit=2&page={page}"] = [
                _pull(page * 2 - 1, True),
                _pull(page * 2, True),
            ]
        with unittest.mock.patch.object(fairy, "get", side_effect=routes.__getitem__):
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 2)
        self.assertEqual(stdout, "")
        self.assertIn("incomplete", stderr)

    def test_offline_login_without_keyring_or_network(self):
        """Require FFMPEG_FORGEJO_LOGIN for --from-json without keyring or /user access."""
        with (
            tempfile.TemporaryDirectory() as tmp,
            unittest.mock.patch.object(
                conflicts.forge_settings,
                "_lookup_keyring_token",
                side_effect=AssertionError("keyring forbidden"),
            ) as keyring_mock,
            unittest.mock.patch.object(
                conflicts.forge_settings,
                "_fetch_user_login",
                side_effect=AssertionError("user fetch forbidden"),
            ) as user_mock,
        ):
            stub = _write_json(tmp, "red.json", [_pull(25664, False)])
            os.environ.pop("FFMPEG_FORGEJO_LOGIN", None)
            rc, stdout, stderr = _run_main("--from-json", str(stub))
            self.assertEqual(rc, 2)
            self.assertEqual(stdout, "")
            self.assertTrue(stderr.startswith("upstream_conflicts: "))
            self.assertIn("FFMPEG_FORGEJO_LOGIN", stderr)
            keyring_mock.assert_not_called()
            user_mock.assert_not_called()
            os.environ["FFMPEG_FORGEJO_LOGIN"] = "lusoris"
            set_rc, set_out, _ = _run_main("--from-json", str(stub))
            self.assertEqual(set_rc, 1)
            self.assertIn("25664\tmergeable=false", set_out)
            keyring_mock.assert_not_called()
            user_mock.assert_not_called()
        os.environ.pop("FFMPEG_FORGEJO_LOGIN", None)
        routes = {
            "https://code.ffmpeg.org/api/v1/settings/api": {"max_response_items": 50},
            "/pulls?state=open&poster=lusoris&limit=10&page=1": [_pull(25664, False)],
            "/pulls?state=open&poster=lusoris&limit=10&page=2": [],
        }
        with (
            unittest.mock.patch.object(
                conflicts.forge_settings, "_lookup_keyring_token", return_value="tok"
            ) as live_keyring,
            unittest.mock.patch.object(
                conflicts.forge_settings, "_fetch_user_login", return_value="lusoris"
            ) as live_user,
            unittest.mock.patch.object(fairy, "get", side_effect=routes.__getitem__),
        ):
            live_rc, live_out, _ = _run_main()
        self.assertEqual(live_rc, 1)
        self.assertIn("25664\tmergeable=false", live_out)
        live_keyring.assert_called_once()
        live_user.assert_called_once()

    def test_multi_page_changed_listing_exits_two(self):
        """Exit 2 when a second multi-page read observes a different set of pull numbers."""
        page_1 = "/pulls?state=open&poster=lusoris&limit=2&page=1"
        page_2 = "/pulls?state=open&poster=lusoris&limit=2&page=2"
        page_3 = "/pulls?state=open&poster=lusoris&limit=2&page=3"
        sequences = {
            page_1: [
                [_pull(25713, True), _pull(25707, True)],
                [_pull(25707, True), _pull(25664, False)],
            ],
            page_2: [[_pull(25664, False)], []],
            page_3: [[]],
        }
        counts = {}
        with unittest.mock.patch.object(
            fairy, "get", side_effect=lambda path: _paged_get(sequences, counts, path)
        ):
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 2)
        self.assertEqual(stdout, "")
        self.assertTrue(stderr.startswith("upstream_conflicts: "))
        self.assertIn("changed", stderr)
        self.assertIn("rerun", stderr)
        self.assertEqual(counts, {page_1: 2, page_2: 2, page_3: 1})

    def test_multi_page_duplicate_pull_exits_two(self):
        """Exit 2 and name the repeated pull when a number appears across pages."""
        page_1 = "/pulls?state=open&poster=lusoris&limit=2&page=1"
        page_2 = "/pulls?state=open&poster=lusoris&limit=2&page=2"
        page_3 = "/pulls?state=open&poster=lusoris&limit=2&page=3"
        sequences = {
            page_1: [[_pull(25713, True), _pull(25707, True)]],
            page_2: [[_pull(25707, True)]],
            page_3: [[]],
        }
        counts = {}
        with unittest.mock.patch.object(
            fairy, "get", side_effect=lambda path: _paged_get(sequences, counts, path)
        ):
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 2)
        self.assertEqual(stdout, "")
        self.assertTrue(stderr.startswith("upstream_conflicts: "))
        self.assertIn("duplicate", stderr)
        self.assertIn("25707", stderr)
        self.assertEqual(counts, {page_1: 1, page_2: 1, page_3: 1})

    def test_multi_page_identical_reads_classify(self):
        """Classify conflicts when two consecutive multi-page reads match."""
        page_1 = "/pulls?state=open&poster=lusoris&limit=2&page=1"
        page_2 = "/pulls?state=open&poster=lusoris&limit=2&page=2"
        sequences = {
            page_1: [
                [_pull(25713, True), _pull(25707, True)],
                [_pull(25713, True), _pull(25707, True)],
            ],
            page_2: [[_pull(25664, False)], [_pull(25664, False)]],
            "/pulls?state=open&poster=lusoris&limit=2&page=3": [[], []],
        }
        counts = {}
        with unittest.mock.patch.object(
            fairy, "get", side_effect=lambda path: _paged_get(sequences, counts, path)
        ):
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 1)
        self.assertEqual(
            stdout,
            "25664\tmergeable=false\tbranch-25664\t"
            "https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25664\n",
        )
        self.assertIn("open_pulls=3 mergeable_false=1 login=lusoris", stderr)

    def test_multi_page_changed_pull_field_exits_two(self):
        """Exit 2 when mergeable, head.ref or html_url changes between multi-page reads."""
        page_1 = "/pulls?state=open&poster=lusoris&limit=2&page=1"
        page_2 = "/pulls?state=open&poster=lusoris&limit=2&page=2"
        page_3 = "/pulls?state=open&poster=lusoris&limit=2&page=3"
        moved_ref = _pull(25707, True)
        moved_ref["head"]["ref"] = "branch-25707-v2"
        moved_url = dict(
            _pull(25707, True),
            html_url="https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25707-moved",
        )
        second_reads = (
            ("mergeable", [_pull(25713, True), _pull(25707, True)], [_pull(25664, True)]),
            ("head.ref", [_pull(25713, True), moved_ref], [_pull(25664, False)]),
            ("html_url", [_pull(25713, True), moved_url], [_pull(25664, False)]),
        )
        for field, second_page_1, second_page_2 in second_reads:
            with self.subTest(field=field):
                fairy.PAGE_CACHE.clear()
                sequences = {
                    page_1: [[_pull(25713, True), _pull(25707, True)], second_page_1],
                    page_2: [[_pull(25664, False)], second_page_2],
                    page_3: [[], []],
                }
                counts = {}
                with unittest.mock.patch.object(
                    fairy,
                    "get",
                    side_effect=lambda path, seq=sequences, cnt=counts: _paged_get(seq, cnt, path),
                ):
                    rc, stdout, stderr = _run_main()
                self.assertEqual(rc, 2)
                self.assertEqual(stdout, "")
                self.assertTrue(stderr.startswith("upstream_conflicts: "))
                self.assertIn("changed", stderr)
                self.assertIn("rerun", stderr)
                self.assertEqual(counts, {page_1: 2, page_2: 2, page_3: 2})

    def test_multi_page_unread_pull_fields_ignored(self):
        """Classify conflicts when only unread pull fields differ between multi-page reads."""
        page_1 = "/pulls?state=open&poster=lusoris&limit=2&page=1"
        page_2 = "/pulls?state=open&poster=lusoris&limit=2&page=2"
        page_3 = "/pulls?state=open&poster=lusoris&limit=2&page=3"
        updated = _pull(25664, False)
        updated["head"]["sha"] = f"{99999:040x}"
        updated["base"] = {"ref": "release/8.0"}
        updated["title"] = "avcodec: reword commit message"
        sequences = {
            page_1: [
                [_pull(25713, True), _pull(25707, True)],
                [_pull(25713, True), _pull(25707, True)],
            ],
            page_2: [[_pull(25664, False)], [updated]],
            page_3: [[], []],
        }
        counts = {}
        with unittest.mock.patch.object(
            fairy, "get", side_effect=lambda path: _paged_get(sequences, counts, path)
        ):
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 1)
        self.assertEqual(
            stdout,
            "25664\tmergeable=false\tbranch-25664\t"
            "https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25664\n",
        )
        self.assertIn("open_pulls=3 mergeable_false=1 login=lusoris", stderr)
        self.assertEqual(counts, {page_1: 2, page_2: 2, page_3: 2})

    def test_pull_fingerprint_tuple(self):
        """Return the five classification and output fields from _pull_fingerprint."""
        self.assertEqual(
            conflicts._pull_fingerprint(_pull(25664, False)),
            (
                25664,
                False,
                "branch-25664",
                "https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25664",
                "lusoris",
            ),
        )

    def test_single_full_page_boundary_rereads(self):
        """Request listing pages twice when the first read fills page 1 followed by empty page 2."""
        page_1 = "/pulls?state=open&poster=lusoris&limit=2&page=1"
        page_2 = "/pulls?state=open&poster=lusoris&limit=2&page=2"
        sequences = {
            page_1: [
                [_pull(25713, True), _pull(25707, True)],
                [_pull(25713, True), _pull(25707, True)],
            ],
            page_2: [[], []],
        }
        counts = {}
        with unittest.mock.patch.object(
            fairy, "get", side_effect=lambda path: _paged_get(sequences, counts, path)
        ):
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 0)
        self.assertEqual(stdout, "")
        self.assertIn("open_pulls=2 mergeable_false=0 login=lusoris", stderr)
        self.assertEqual(counts, {page_1: 2, page_2: 2})

    def test_fail_closed_other_poster_row(self):
        """Reject a pull row whose user.login does not match the configured login."""
        routes = {
            "https://code.ffmpeg.org/api/v1/settings/api": {"max_response_items": 50},
            "/pulls?state=open&poster=lusoris&limit=10&page=1": [
                _pull(25664, False, login="other")
            ],
            "/pulls?state=open&poster=lusoris&limit=10&page=2": [],
        }
        with unittest.mock.patch.object(fairy, "get", side_effect=routes.__getitem__):
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 2)
        self.assertEqual(stdout, "")
        self.assertIn("malformed", stderr)

    def test_fail_closed_malformed_rows(self):
        """Reject missing, null or string mergeable values, bool numbers, and dict payloads."""
        missing_mergeable = _pull(25664, False)
        del missing_mergeable["mergeable"]
        cases = (
            ("missing_mergeable", [missing_mergeable]),
            ("null_mergeable", [dict(_pull(25664, False), mergeable=None)]),
            ("string_mergeable", [dict(_pull(25664, False), mergeable="false")]),
            ("bool_number", [dict(_pull(25664, False), number=True)]),
            ("dict_listing", {"pulls": []}),
        )
        for label, payload in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                stub = _write_json(tmp, f"{label}.json", payload)
                rc, stdout, stderr = _run_main("--from-json", str(stub))
            self.assertEqual(rc, 2)
            self.assertEqual(stdout, "")
            self.assertIn("malformed", stderr)

    def test_stub_rejects_duplicate_number(self) -> None:
        """Reject a repeated number key before printing a saved conflict."""
        row = json.dumps(_pull(2, False))
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "pulls.json"
            stub.write_text('[{"number":1,' + row[1:] + "]", encoding="utf-8")
            rc, stdout, stderr = _run_main("--from-json", str(stub))
        self.assertEqual(rc, 2, stderr)
        self.assertEqual(stdout, "")
        self.assertTrue(stderr.startswith("upstream_conflicts: "))
        self.assertIn("key 'number' is written twice", stderr)

    def test_stub_rejects_non_json_constant(self) -> None:
        """Reject a non-JSON number even in an unused saved pull field."""
        with tempfile.TemporaryDirectory() as tmp:
            stub = _write_json(tmp, "pulls.json", [dict(_pull(2, False), extra=float("nan"))])
            rc, stdout, stderr = _run_main("--from-json", str(stub))
        self.assertEqual(rc, 2, stderr)
        self.assertEqual(stdout, "")
        self.assertIn("invalid JSON constant NaN", stderr)

    def test_stub_file_errors(self):
        """Return 2 for a missing --from-json path or a file containing invalid JSON."""
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            bad_json = Path(tmp) / "bad.json"
            bad_json.write_text("{not valid json\n", encoding="utf-8")
            for path in (missing, bad_json):
                with self.subTest(path=path.name):
                    rc, stdout, stderr = _run_main("--from-json", str(path))
                    self.assertEqual(rc, 2)
                    self.assertEqual(stdout, "")
                    self.assertTrue(stderr.startswith("upstream_conflicts: "))

    def test_invalid_login(self):
        """Fail with exit 2 before calling get when FFMPEG_FORGEJO_LOGIN is invalid."""
        with (
            unittest.mock.patch.dict(os.environ, {"FFMPEG_FORGEJO_LOGIN": "bad login"}),
            unittest.mock.patch.object(fairy, "get") as get_mock,
        ):
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 2)
        get_mock.assert_not_called()
        self.assertEqual(stdout, "")
        self.assertTrue(stderr.startswith("upstream_conflicts: "))

    def test_unrecorded_rejects_duplicate_number_key(self) -> None:
        """Reject a live pull whose second number would hide a missing manifest row."""
        listing = (
            b'[{"number":42,"number":41,"user":{"login":"lusoris"},"mergeable":true,'
            b'"head":{"ref":"branch-42"},'
            b'"html_url":"https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/42"}]'
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            unittest.mock.patch.object(
                fairy.OPENER,
                "open",
                side_effect=[
                    io.BytesIO(b'{"max_response_items":50}'),
                    io.BytesIO(listing),
                    io.BytesIO(b"[]"),
                ],
            ),
        ):
            manifest = _write_open_manifest(tmp, 41)
            rc, stdout, stderr = _run_main("--unrecorded", "--manifest", str(manifest))
        self.assertEqual(rc, 2, stderr)
        self.assertEqual(stdout, "")
        self.assertTrue(stderr.startswith("upstream_conflicts: malformed API response: "))
        self.assertIn("key 'number' is written twice", stderr)

    def test_request_deadline(self):
        """Pass timeout=60 to OPENER.open for settings discovery and pull listing reads."""
        listing_bytes = json.dumps([_pull(25664, False)]).encode("utf-8")
        with unittest.mock.patch.object(
            fairy.OPENER,
            "open",
            side_effect=[
                io.BytesIO(b'{"max_response_items": 50}'),
                io.BytesIO(listing_bytes),
                io.BytesIO(b"[]"),
            ],
        ) as opener_mock:
            rc, stdout, _ = _run_main()
        self.assertEqual(rc, 1)
        self.assertIn("25664\tmergeable=false", stdout)
        self.assertEqual(
            opener_mock.call_args_list,
            [
                unittest.mock.call("https://code.ffmpeg.org/api/v1/settings/api", timeout=60),
                unittest.mock.call(
                    "https://code.ffmpeg.org/api/v1/repos/FFmpeg/FFmpeg/"
                    "pulls?state=open&poster=lusoris&limit=10&page=1",
                    timeout=60,
                ),
                unittest.mock.call(
                    "https://code.ffmpeg.org/api/v1/repos/FFmpeg/FFmpeg/"
                    "pulls?state=open&poster=lusoris&limit=10&page=2",
                    timeout=60,
                ),
            ],
        )

    def test_cli_red_and_green_stubs(self):
        """Run the script via subprocess on red and green stub files with timeout 30."""
        with tempfile.TemporaryDirectory() as tmp:
            red = _write_json(
                tmp,
                "red.json",
                [_pull(25713, True), _pull(25664, False), _pull(25707, True)],
            )
            green = _write_json(
                tmp,
                "green.json",
                [_pull(25713, True), _pull(25664, True), _pull(25707, True)],
            )
            red_proc = _run_cli("--from-json", str(red))
            green_proc = _run_cli("--from-json", str(green))
        self.assertEqual(red_proc.returncode, 1)
        self.assertEqual(
            red_proc.stdout,
            "25664\tmergeable=false\tbranch-25664\t"
            "https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25664\n",
        )
        self.assertIn("open_pulls=3 mergeable_false=1 login=lusoris", red_proc.stderr)
        self.assertEqual(green_proc.returncode, 0)
        self.assertEqual(green_proc.stdout, "")
        self.assertIn("open_pulls=3 mergeable_false=0 login=lusoris", green_proc.stderr)

    def test_conflicts_sorted_and_http_errors_closed(self):
        """Sort conflicts ascending, report refused URLs, and close HTTPError streams."""
        with tempfile.TemporaryDirectory() as tmp:
            stub = _write_json(
                tmp,
                "two.json",
                [_pull(25713, False), _pull(25664, False)],
            )
            rc, stdout, _ = _run_main("--from-json", str(stub))
        self.assertEqual(rc, 1)
        numbers = [line.split("\t", 1)[0] for line in stdout.splitlines()]
        self.assertEqual(numbers, ["25664", "25713"])
        with unittest.mock.patch.object(
            fairy, "get", side_effect=fairy.RefusedURL("http://example.invalid")
        ):
            refused_rc, refused_out, refused_err = _run_main()
        self.assertEqual(refused_rc, 2)
        self.assertEqual(refused_out, "")
        self.assertIn("refused URL:", refused_err)
        stream = io.BytesIO(b"boom")
        http_error = urllib.error.HTTPError("https://code.ffmpeg.org", 502, "bad", {}, stream)
        with (
            unittest.mock.patch.object(fairy, "get", side_effect=http_error),
            unittest.mock.patch.object(fairy.time, "sleep"),
        ):
            err_rc, err_out, err_stderr = _run_main()
        self.assertEqual(err_rc, 2)
        self.assertEqual(err_out, "")
        self.assertTrue(err_stderr.startswith("upstream_conflicts: "))
        self.assertTrue(stream.closed)

    def test_stub_rejects_directory(self):
        """Exit 2 when --from-json points to a directory rather than a regular file."""
        with tempfile.TemporaryDirectory() as tmp:
            rc, stdout, stderr = _run_main("--from-json", tmp)
        self.assertEqual(rc, 2)
        self.assertEqual(stdout, "")
        self.assertTrue(stderr.startswith("upstream_conflicts: "))

    def test_stub_size_cap_and_boundary(self):
        """Classify a stub of exactly MAX_STUB_BYTES and reject a larger stub with exit 2."""
        payload_bytes = json.dumps([_pull(25664, False)]).encode("utf-8")
        cap = len(payload_bytes)
        with (
            tempfile.TemporaryDirectory() as tmp,
            unittest.mock.patch.object(conflicts, "MAX_STUB_BYTES", cap),
        ):
            exact = Path(tmp) / "exact.json"
            exact.write_bytes(payload_bytes)
            oversized = Path(tmp) / "oversized.json"
            oversized.write_bytes(payload_bytes + b"\n")
            exact_rc, exact_out, _ = _run_main("--from-json", str(exact))
            over_rc, over_out, over_err = _run_main("--from-json", str(oversized))
        self.assertEqual(exact_rc, 1)
        self.assertIn("25664\tmergeable=false", exact_out)
        self.assertEqual(over_rc, 2)
        self.assertEqual(over_out, "")
        self.assertTrue(over_err.startswith("upstream_conflicts: "))

    def test_stub_rejects_fifo_without_blocking(self):
        """Exit 2 promptly via the CLI when --from-json points to a writerless FIFO."""
        if not hasattr(os, "mkfifo"):
            self.skipTest("os.mkfifo is unavailable on this platform")
        with tempfile.TemporaryDirectory() as tmp:
            fifo = Path(tmp) / "pulls.fifo"
            os.mkfifo(fifo)
            try:
                proc = _run_cli("--from-json", str(fifo), timeout=5)
            except subprocess.TimeoutExpired as error:
                self.fail(f"CLI blocked opening FIFO without writer: {error}")
            else:
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(proc.stdout, "")
                self.assertTrue(proc.stderr.startswith("upstream_conflicts: "))

    def test_incomplete_read_exits_two(self):
        """Return 2 without a traceback when IncompleteRead is raised in get or login."""
        with (
            self.subTest(stage="listing"),
            unittest.mock.patch.object(
                fairy,
                "get",
                side_effect=[
                    {"max_response_items": 50},
                    http.client.IncompleteRead(b"["),
                    http.client.IncompleteRead(b"["),
                ],
            ) as get_mock,
            unittest.mock.patch.object(fairy.time, "sleep"),
        ):
            try:
                rc, stdout, stderr = _run_main()
            except http.client.HTTPException as error:
                self.fail(f"HTTPException escaped main on listing read: {error}")
            else:
                self.assertEqual(rc, 2)
                self.assertEqual(stdout, "")
                self.assertIn("\nupstream_conflicts: ", stderr)
                self.assertEqual(
                    get_mock.call_args_list[1],
                    unittest.mock.call("/pulls?state=open&poster=lusoris&limit=10&page=1"),
                )
        with (
            self.subTest(stage="login"),
            unittest.mock.patch.object(
                conflicts.forge_settings,
                "login",
                side_effect=http.client.IncompleteRead(b"{"),
            ),
        ):
            try:
                login_rc, login_out, login_err = _run_main()
            except http.client.HTTPException as error:
                self.fail(f"HTTPException escaped main on login: {error}")
            else:
                self.assertEqual(login_rc, 2)
                self.assertEqual(login_out, "")
                self.assertTrue(login_err.startswith("upstream_conflicts: "))

    def test_workflow_timeout_covers_worst_case_scan(self):
        """Cover setup, settings and two reads of 50 pulls with every page retried at the limit."""
        if not (ROOT / ".github").is_dir():
            self.skipTest("workflow directory absent in isolated archive fixture")
        workflow_path = ROOT / ".github" / "workflows" / "upstream-conflicts.yml"
        workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        timeout_seconds = workflow["jobs"]["conflicts"]["timeout-minutes"] * 60
        pages = 2 * (50 // int(conflicts.forge_settings.DEFAULT_PULL_PAGE) + 1)
        limit = fairy.REQUEST_TIMEOUT_S
        worst_case_seconds = limit + pages * (2 * limit + fairy.PULL_RETRY_PAUSE_S) + 180
        self.assertGreaterEqual(timeout_seconds, worst_case_seconds)

    def test_workflow_shape(self):
        """Verify schedule, dispatch, permissions, timeout, login env, step, and no secrets."""
        if not (ROOT / ".github").is_dir():
            self.skipTest("workflow directory absent in isolated archive fixture")
        workflow_path = ROOT / ".github" / "workflows" / "upstream-conflicts.yml"
        text = workflow_path.read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        self.assertEqual(workflow["on"]["schedule"], [{"cron": "17 */6 * * *"}])
        self.assertIn("workflow_dispatch", workflow["on"])
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        job = workflow["jobs"]["conflicts"]
        self.assertEqual(job["timeout-minutes"], 30)
        self.assertIn("vars.FFMPEG_FORGEJO_LOGIN", job["env"]["FFMPEG_FORGEJO_LOGIN"])
        check_steps = [
            step
            for step in job["steps"]
            if step.get("name") == "Check own open pull requests for merge conflicts"
        ]
        self.assertEqual(len(check_steps), 1)
        self.assertEqual(check_steps[0].get("run"), "python3 scripts/upstream_conflicts.py")
        self.assertNotIn("secrets.", text)
        self.assertNotIn("GITHUB_TOKEN", text)

    def test_scripts_on_sys_path_import_order(self):
        """Pass forge checks when scripts precedes the repository root on sys.path."""
        env = {
            key: value for key, value in os.environ.items() if not key.startswith("FFMPEG_FORGEJO_")
        }
        env["FFMPEG_FORGEJO_LOGIN"] = "lusoris"
        target = "tests.test_upstream_conflicts.UpstreamConflictsTest"
        script = "\n".join(
            (
                "import sys, unittest",
                f"sys.path[:0] = [{str(ROOT / 'scripts')!r}, {str(ROOT)!r}]",
                "import fairy_unanswered",
                "from scripts import upstream_conflicts",
                "if upstream_conflicts.fairy_unanswered is not fairy_unanswered:",
                "    raise SystemExit('expected top-level fairy_unanswered binding')",
                "suite = unittest.defaultTestLoader.loadTestsFromNames([",
                f"    '{target}.test_forge_red_and_green',",
                f"    '{target}.test_request_deadline',",
                f"    '{target}.test_conflicts_sorted_and_http_errors_closed',",
                "])",
                "result = unittest.TextTestRunner(verbosity=2).run(suite)",
                "raise SystemExit(0 if result.wasSuccessful() and result.testsRun == 3 else 1)",
            )
        )
        proc = subprocess.run(  # nosec B603 - fixed local Python import-order test.
            [sys.executable, "-B", "-c", script],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
