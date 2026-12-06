# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Network-free tests for upstream pull-request conflict detection."""

import contextlib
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


def _run_cli(*args):
    """Execute upstream_conflicts.py with an explicit environment and deadline."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("FFMPEG_FORGEJO_")}
    env["FFMPEG_FORGEJO_LOGIN"] = "lusoris"
    return subprocess.run(  # nosec B603 - fixed local script and test arguments.
        [sys.executable, str(ROOT / "scripts" / "upstream_conflicts.py"), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


class UpstreamConflictsTest(unittest.TestCase):
    """Exercise upstream conflict detection and workflow configuration offline."""

    def setUp(self):
        """Forbid network I/O and set a deterministic forge login."""
        login_env = unittest.mock.patch.dict(os.environ)
        login_env.start()
        self.addCleanup(login_env.stop)
        for name in ("HOST", "REPO", "BOT_REVIEWER", "LOGIN"):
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
        listing_path = "/pulls?state=open&poster=lusoris&limit=50&page=1"
        settings_path = "https://code.ffmpeg.org/api/v1/settings/api"
        red_rows = [_pull(25713, True), _pull(25664, False), _pull(25707, True)]
        green_rows = [_pull(25713, True), _pull(25664, True), _pull(25707, True)]
        for rows, expected_rc, expected_false in ((red_rows, 1, 1), (green_rows, 0, 0)):
            calls = []
            routes = {settings_path: {"max_response_items": 50}, listing_path: rows}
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
            self.assertEqual(calls, [settings_path, listing_path])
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

    def test_second_page_read(self):
        """Follow pagination to page 2 and report a mergeable-false pull found there."""
        routes = {
            "https://code.ffmpeg.org/api/v1/settings/api": {"max_response_items": 2},
            "/pulls?state=open&poster=lusoris&limit=2&page=1": [
                _pull(25713, True),
                _pull(25707, True),
            ],
            "/pulls?state=open&poster=lusoris&limit=2&page=2": [_pull(25664, False)],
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
        """Exit 2 when every page up to the 20-page cap is full."""
        routes = {"https://code.ffmpeg.org/api/v1/settings/api": {"max_response_items": 2}}
        for page in range(1, 21):
            routes[f"/pulls?state=open&poster=lusoris&limit=2&page={page}"] = [
                _pull(page * 2 - 1, True),
                _pull(page * 2, True),
            ]
        with unittest.mock.patch.object(fairy, "get", side_effect=routes.__getitem__):
            rc, stdout, stderr = _run_main()
        self.assertEqual(rc, 2)
        self.assertEqual(stdout, "")
        self.assertIn("incomplete", stderr)

    def test_fail_closed_other_poster_row(self):
        """Reject a pull row whose user.login does not match the configured login."""
        routes = {
            "https://code.ffmpeg.org/api/v1/settings/api": {"max_response_items": 50},
            "/pulls?state=open&poster=lusoris&limit=50&page=1": [
                _pull(25664, False, login="other")
            ],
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

    def test_request_deadline(self):
        """Pass timeout=30 to OPENER.open for settings discovery and pull listing reads."""
        listing_bytes = json.dumps([_pull(25664, False)]).encode("utf-8")
        with unittest.mock.patch.object(
            fairy.OPENER,
            "open",
            side_effect=[
                io.BytesIO(b'{"max_response_items": 50}'),
                io.BytesIO(listing_bytes),
            ],
        ) as opener_mock:
            rc, stdout, _ = _run_main()
        self.assertEqual(rc, 1)
        self.assertIn("25664\tmergeable=false", stdout)
        self.assertEqual(
            opener_mock.call_args_list,
            [
                unittest.mock.call("https://code.ffmpeg.org/api/v1/settings/api", timeout=30),
                unittest.mock.call(
                    "https://code.ffmpeg.org/api/v1/repos/FFmpeg/FFmpeg/"
                    "pulls?state=open&poster=lusoris&limit=50&page=1",
                    timeout=30,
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
        with unittest.mock.patch.object(fairy, "get", side_effect=http_error):
            err_rc, err_out, err_stderr = _run_main()
        self.assertEqual(err_rc, 2)
        self.assertEqual(err_out, "")
        self.assertTrue(err_stderr.startswith("upstream_conflicts: "))
        self.assertTrue(stream.closed)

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
        self.assertEqual(job["timeout-minutes"], 5)
        self.assertIn("vars.FFMPEG_FORGEJO_LOGIN", job["env"]["FFMPEG_FORGEJO_LOGIN"])
        self.assertTrue(
            any("scripts/upstream_conflicts.py" in step.get("run", "") for step in job["steps"])
        )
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
