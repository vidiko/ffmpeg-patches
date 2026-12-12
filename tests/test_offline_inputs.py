# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Require saved-input options to work without forge, keyring, or network access."""

import ast
import contextlib
import io
import os
import tempfile
import unittest
import unittest.mock
from collections import Counter
from importlib import import_module
from pathlib import Path

from scripts import forge_settings

ROOT = Path(__file__).resolve().parent.parent
LOGIN = "FFMPEG_FORGEJO_LOGIN"
BLOCKED_CALLS = (
    "scripts.forge_settings.login",
    "scripts.forge_settings._lookup_keyring_token",
    "scripts.forge_settings._fetch_user_login",
    "urllib.request.urlopen",
    "socket.create_connection",
)


def _offline_option(node):
    """Read every literal alias to find an option whose name or help promises offline use."""
    if not isinstance(node, ast.Call) or getattr(node.func, "attr", None) != "add_argument":
        return None
    aliases = [
        arg.value
        for arg in node.args
        if isinstance(arg, ast.Constant)
        and isinstance(arg.value, str)
        and arg.value.startswith("-")
    ]
    if not aliases:
        return None
    for alias in aliases:
        if alias.startswith(("--from-", "--offline")):
            return alias
    if any(
        keyword.arg == "help"
        and isinstance(keyword.value, ast.Constant)
        and isinstance(keyword.value.value, str)
        and "without network" in keyword.value.value.casefold()
        for keyword in node.keywords
    ):
        return next((alias for alias in aliases if alias.startswith("--")), aliases[0])
    return None


def offline_options(root):
    """Find offline argparse options by parsing bounded script source files."""
    max_bytes = 1024 * 1024
    options = []
    for path in (root / "scripts").glob("*.py"):
        with path.open("rb") as source:
            data = source.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise AssertionError(f"{path} exceeds the 1 MiB source limit")
        for node in ast.walk(ast.parse(data, filename=str(path))):
            option = _offline_option(node)
            if option is not None:
                options.append((path.stem, option))
    return sorted(options)


def _pull_listing(directory):
    """Write three saved open pulls, including one merge conflict, and return argv."""
    fixtures = import_module("tests.test_upstream_conflicts")
    pulls = [fixtures._pull(1, True), fixtures._pull(2, False), fixtures._pull(3, True)]
    listing = fixtures._write_json(directory, "pulls.json", pulls)
    return ["--from-json", str(listing)]


CASES = {("upstream_conflicts", "--from-json"): _pull_listing}


class OfflineInputTest(unittest.TestCase):
    """Exercise the saved-input entry points against blocked forge access."""

    def _assert_registered(self, discovered):
        """Require every discovered option to have a case and report stale entries."""
        registered = sorted(CASES)
        missing = sorted((Counter(discovered) - Counter(registered)).elements())
        stale = sorted((Counter(registered) - Counter(discovered)).elements())
        self.assertEqual(
            discovered,
            registered,
            f"Missing pairs {missing}. Stale pairs {stale}. "
            "Add a CASES entry for each missing option.",
        )

    def _assert_success(self, status, stderr):
        """Accept only the exit statuses for a successfully processed saved input."""
        self.assertIn(status, (0, 1), stderr)

    def _run_case(self, stem, build_argv, login_env):
        """Run one saved-input case with forge and network access blocked."""
        stderr = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(unittest.mock.patch.dict(os.environ))
            for name in tuple(os.environ):
                if name.startswith("FFMPEG_FORGEJO_"):
                    del os.environ[name]
            os.environ.update(login_env)
            calls = [
                stack.enter_context(
                    unittest.mock.patch(
                        target, side_effect=AssertionError(f"offline case called {target}")
                    )
                )
                for target in BLOCKED_CALLS
            ]
            directory = stack.enter_context(tempfile.TemporaryDirectory())
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            script = import_module(f"scripts.{stem}")
            status = script.main(build_argv(directory))
            for call in calls:
                call.assert_not_called()
        return status, stderr.getvalue()

    def test_every_offline_option_has_a_case(self):
        """Require a registered case for every discovered offline option."""
        discovered = offline_options(ROOT)
        # This mode reads Git remote configuration and checks GitHub.
        live_option = ("push_guard", "--from-config")
        self.assertIn(live_option, discovered, "Remove the exclusion for the missing live option")
        discovered.remove(live_option)
        self._assert_registered(discovered)

    def test_offline_cases_reach_no_forge(self):
        """Process each saved input without reaching any forge or network mocks."""
        for (stem, option), build_argv in CASES.items():
            with self.subTest(stem=stem, option=option):
                status, stderr = self._run_case(stem, build_argv, {LOGIN: "lusoris"})
                self._assert_success(status, stderr)

    def test_offline_case_without_login_touches_no_keyring(self):
        """Report missing login settings without looking them up in the keyring."""
        for (stem, option), build_argv in CASES.items():
            with self.subTest(stem=stem, option=option):
                status, stderr = self._run_case(stem, build_argv, {})
                self.assertEqual(status, 2, stderr)
                self.assertIn(LOGIN, stderr)

    def test_discovery_matches_option_names_and_help(self):
        """Discover offline options across aliases and ignore unrelated arguments."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts"
            scripts.mkdir()
            (scripts / "by_name.py").write_text(
                'parser.add_argument("--from-json")\nparser.add_argument("--root")\n',
                encoding="utf-8",
            )
            (scripts / "by_help.py").write_text(
                'parser.add_argument("--saved", help="Read Without Network access")\n',
                encoding="utf-8",
            )
            (scripts / "by_alias.py").write_text(
                'parser.add_argument("-j", "--from-json", help="Read a saved listing")\n'
                'parser.add_argument("-s", "--saved", '
                'help="Use a saved file without network access")\n'
                'parser.add_argument("-r", "--root")\n'
                'parser.add_argument("-f", help="Read a file without network access")\n'
                'parser.add_argument("path")\n'
                'parser.add_argument("other_path", help="Read a path without network access")\n',
                encoding="utf-8",
            )
            self.assertEqual(
                offline_options(root),
                [
                    ("by_alias", "--from-json"),
                    ("by_alias", "--saved"),
                    ("by_alias", "-f"),
                    ("by_help", "--saved"),
                    ("by_name", "--from-json"),
                ],
            )

    def test_discovery_rejects_oversize_source(self):
        """Fail discovery when a script exceeds the source size bound."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts"
            scripts.mkdir()
            (scripts / "oversize.py").write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaisesRegex(
                AssertionError, r"oversize\.py exceeds the 1 MiB source limit"
            ):
                offline_options(root)

    def test_registration_rejects_equal_count_with_different_pairs(self):
        """Report a missing option and a stale entry even when case counts agree."""
        stale, *remaining = sorted(CASES)
        discovered = sorted([*remaining, ("zz_planted_offline", "--offline-listing")])
        with self.assertRaisesRegex(
            AssertionError, r"Missing pairs .*zz_planted_offline"
        ) as failure:
            self._assert_registered(discovered)
        self.assertIn(f"Stale pairs {[stale]}", str(failure.exception))

    def test_keyring_guard_rejects_a_direct_lookup(self):
        """Fail on a direct keyring lookup that bypasses the forge login helper."""

        def direct_lookup(_argv):
            """Simulate a saved-input command calling the keyring directly."""
            forge_settings._lookup_keyring_token("offline-test")
            return 0

        with (
            unittest.mock.patch.object(forge_settings, "_lookup_keyring_token") as safe_fallback,
            unittest.mock.patch(
                f"{__name__}.import_module", return_value=unittest.mock.Mock(main=direct_lookup)
            ),
            self.assertRaisesRegex(
                AssertionError, r"offline case called .*\._lookup_keyring_token"
            ),
        ):
            self._run_case("keyring_fixture", unittest.mock.Mock(return_value=[]), {})
        safe_fallback.assert_not_called()

    def test_success_check_rejects_settings_failure(self):
        """Surface stderr when a configured saved-input command exits with a settings error."""
        with self.assertRaisesRegex(AssertionError, "settings failure fixture"):
            self._assert_success(2, "settings failure fixture")
