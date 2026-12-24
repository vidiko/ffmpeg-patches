# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Exercise Git's trailer parser and bounded introduced-commit sign-off checks."""

from __future__ import annotations

import io
import os
import re
import shlex
import subprocess  # nosec B404 - fixed local Git/Python argv in isolated fixture repositories.
import sys
import tempfile
import threading
import unittest
import unittest.mock
from collections.abc import Sequence
from pathlib import Path

from scripts import signoff
from tests.helpers import capture_main
from tests.revert_proof_helpers import configure_ssh_signing

ROOT = Path(__file__).resolve().parents[1]
IDENTITY = "Signoff Fixture <signoff@example.invalid>"
TRAILER = f"Signed-off-by: {IDENTITY}"
ZERO = "0" * 40
SCISSORS = "# ------------------------ >8 ------------------------"
SCISSORS_BELOW = f"subject\n\nbody text\n{SCISSORS}\n\n{TRAILER}\n"
SCISSORS_ABOVE = f"subject\n\nbody text\n\n{TRAILER}\n\n{SCISSORS}\n\nordinary closing paragraph\n"
TRAILING_COMMENT = f"subject\n\nbody text\n\n{TRAILER}\n\n# trailing comment\n"
LETTER_PREFIX = f"subject\n\nbody text\n\n{TRAILER}\n"
PARSE_ERROR = "cannot parse Git commit trailer records"
ORDER_ERROR = "Git returned unexpected commit order"


def skip_if_lazy_fetch_ignored(probe: subprocess.CompletedProcess[bytes]) -> None:
    """Skip when the cat-file probe found the object, so this Git ignores GIT_NO_LAZY_FETCH."""
    if probe.returncode == 0:
        raise unittest.SkipTest("this Git fetched the object although GIT_NO_LAZY_FETCH=1")


class GitFixture(unittest.TestCase):
    """Provide disposable repositories with fixture-owned identity and isolated configuration."""

    def setUp(self) -> None:
        """Strip every inherited Git variable before configuring a temporary repository."""
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        isolation = unittest.mock.patch.dict(os.environ, self.env, clear=True)
        isolation.start()
        self.addCleanup(isolation.stop)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Signoff Fixture")
        self.git("config", "user.email", "signoff@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.hooksPath", str(self.root / "empty-hooks"))

    def git(self, *args: str, text: str = "") -> str:
        """Run bounded local Git commands only against the isolated fixture."""
        return subprocess.run(  # nosec B603 B607 - local fixture argv, no shell, timeout set.
            ["git", *args],
            input=text,
            cwd=self.root,
            env=self.env,
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        ).stdout.strip()

    def commit(self, subject: str = "fixture", signed: bool = True) -> str:
        """Create an empty commit with an optional sign-off using the fixture identity."""
        self.git("commit", "--allow-empty", "-qm", subject, *(["--signoff"] if signed else []))
        return self.git("rev-parse", "HEAD")

    def merge(self, signed: bool) -> str:
        """Plant a two-parent merge with signed parents and an optional merge sign-off."""
        self.commit("base")
        self.git("checkout", "-qb", "topic")
        self.commit("topic")
        self.git("checkout", "-q", "main")
        self.commit("main")
        self.git(
            "merge", "--no-ff", "-m", "merge fixture", "topic", *(["--signoff"] if signed else [])
        )
        return self.git("rev-parse", "HEAD")


class MessageTest(GitFixture):
    """Compare real Git trailer parsing with the configured fixture identity."""

    def test_one_correct_trailer_and_comments(self) -> None:
        """Accept an ordinary trailer with trailing commit-message comment lines."""
        for message in (f"Subject\n\n{TRAILER}\n", f"Subject\n\n{TRAILER}\n# comment\n"):
            with self.subTest(message=message):
                values = signoff.message_values(message, str(self.root))
                self.assertEqual(values, [IDENTITY])
                self.assertIsNone(signoff.judge(values, signoff.identity(str(self.root))))

    def test_invalid_message_cases(self) -> None:
        """Refuse missing, duplicate, foreign, body-only and comment-only sign-offs."""
        cases = (
            ("", "no Signed-off-by"),
            ("Subject\n", "no Signed-off-by"),
            (f"Subject\n\n{TRAILER}\n{TRAILER}\n", "more than one"),
            ("Subject\n\nSigned-off-by: Other <other@example.invalid>\n", "other identity"),
            (f"Subject\n\n{TRAILER}\n\nA non-trailer paragraph.\n", "no Signed-off-by"),
            (f"Subject\n\n# {TRAILER}\n", "no Signed-off-by"),
        )
        for message, expected in cases:
            with self.subTest(message=message):
                reason = signoff.judge(signoff.message_values(message, str(self.root)), IDENTITY)
                self.assertIsNotNone(reason)
                self.assertIn(expected, reason)

    def test_folded_value(self) -> None:
        """Unfold a continuation line before comparing the complete identity."""
        message = "Subject\n\nSigned-off-by: Signoff Fixture\n <signoff@example.invalid>\n"
        self.assertEqual(signoff.message_values(message, str(self.root)), [IDENTITY])

    def test_identity_unset_or_empty(self) -> None:
        """Refuse to decide without both configured identity fields."""
        for key in ("user.name", "user.email"):
            with self.subTest(key=key):
                self.git("config", key, "")
                with self.assertRaisesRegex(ValueError, "identity unset or empty"):
                    signoff.identity(str(self.root))
                self.git("config", "--unset", key)
                with self.assertRaisesRegex(ValueError, "identity unset or empty"):
                    signoff.identity(str(self.root))
                self.git("config", "user.name", "Signoff Fixture")
                self.git("config", "user.email", "signoff@example.invalid")

    def test_cli_pass_refusal_and_unreadable_file(self) -> None:
        """Exercise the actual script with valid, missing, empty and absent message files."""
        message = self.root / "message with spaces.txt"
        for text, expected in ((f"Subject\n\n{TRAILER}\n", 0), ("merge fixture\n", 1), ("", 1)):
            with self.subTest(expected=expected, text=text):
                message.write_text(text, encoding="utf-8")
                result = self.cli(message)
                self.assertEqual(result.returncode, expected, result.stderr)
                if expected:
                    self.assertIn("no Signed-off-by", result.stderr)
                    self.assertIn(
                        "retry the refused git commit command with the sign-off option",
                        result.stderr,
                    )
                    self.assertIn("in-progress merge", result.stderr)
                    self.assertNotIn("merge with the sign-off option", result.stderr)
                    self.assertNotIn("git merge", result.stderr)
        message.unlink()
        self.assertEqual(self.cli(message).returncode, 2)

    def cli(self, message: Path) -> subprocess.CompletedProcess[str]:
        """Invoke the script from a fixture repository with its own Git configuration."""
        return subprocess.run(  # nosec B603 - fixed Python argv, fixture path, no shell.
            [
                sys.executable,
                "-B",
                str(ROOT / "scripts/signoff.py"),
                "--message-file",
                str(message),
            ],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )

    def test_cli_identity_missing(self) -> None:
        """Return cannot-decide for a valid message when the Git identity is missing."""
        message = self.root / "message"
        message.write_text(f"Subject\n\n{TRAILER}\n", encoding="utf-8")
        self.git("config", "--unset", "user.name")
        result = self.cli(message)
        self.assertEqual(result.returncode, 2)
        self.assertIn("identity unset or empty", result.stderr)

    def test_git_missing_timeout_and_failure(self) -> None:
        """Convert missing Git, timeout and failed parser calls to cannot-decide."""
        message = self.root / "message"
        message.write_text("fixture\n", encoding="utf-8")
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("git", 10), UnicodeError()):
            with (
                self.subTest(error=type(error).__name__),
                unittest.mock.patch.object(signoff.subprocess, "run", side_effect=error),
            ):
                status, _, err = capture_main(signoff.main, "--message-file", str(message))
                self.assertEqual(status, 2)
                self.assertIn("cannot decide", err)
        with unittest.mock.patch.object(signoff.subprocess, "run") as run:
            run.return_value.returncode = 128
            with self.assertRaisesRegex(ValueError, "exited 128"):
                signoff.message_values("fixture")

    def test_repair_text_per_reason(self) -> None:
        """Give each refusal its own repair text on the message-file entrypoint."""
        message = self.root / "message"
        other = "Signed-off-by: Other <other@example.invalid>"
        cases = (
            (
                "Subject\n",
                "retry the refused git commit command with the sign-off option",
                "exactly one",
            ),
            (f"Subject\n\n{TRAILER}\n{TRAILER}\n", "exactly one", "amend with"),
            (f"Subject\n\n{other}\n", "exactly one", "amend with"),
        )
        for text, present, absent in cases:
            with self.subTest(text=text):
                message.write_text(text, encoding="utf-8")
                result = self.cli(message)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(present, result.stderr)
                self.assertNotIn(absent, result.stderr)
                self.assertNotIn("git merge", result.stderr)

    def test_repair_text_maps_reasons(self) -> None:
        """Map each judge reason, also behind a commit prefix, to one repair text."""
        missing = signoff.judge([], IDENTITY)
        many = signoff.judge([IDENTITY, IDENTITY], IDENTITY)
        other = signoff.judge(["Other <other@example.invalid>"], IDENTITY)
        self.assertIn("amend with the sign-off option", signoff.repair_text(missing))
        self.assertIn("amend with the sign-off option", signoff.repair_text(f"commit x: {missing}"))
        for reason in (many, other, f"commit x: {many}"):
            with self.subTest(reason=reason):
                self.assertIn("exactly one Signed-off-by", signoff.repair_text(reason))

    def test_repair_text_non_tip_parent_variants(self) -> None:
        """Verify repair_text selects the correct rebase advice by parent count."""
        sha = "d" * 40
        missing = signoff.judge([], IDENTITY)
        reason = f"commit {sha}: {missing}"
        root_text = signoff.repair_text(
            reason, rewrite_target="branch main", head_sha="other", parents=()
        )
        self.assertIn("git rebase -i --root", root_text)
        self.assertIn(sha, root_text)
        self.assertIn("branch main", root_text)
        self.assertNotIn("--amend", root_text)
        merge_text = signoff.repair_text(
            reason,
            rewrite_target="branch main",
            head_sha="other",
            parents=("e" * 40, "f" * 40),
        )
        self.assertIn(f"git rebase -i --rebase-merges {'e' * 40}", merge_text)
        self.assertIn("merge -c", merge_text)
        self.assertNotIn("--amend", merge_text)
        single_text = signoff.repair_text(
            reason, rewrite_target="branch main", head_sha="other", parents=("e" * 40,)
        )
        self.assertIn("interactive rebase from its parent", single_text)
        tip_root = signoff.repair_text(
            reason, rewrite_target="branch main", head_sha=sha, parents=()
        )
        tip_default = signoff.repair_text(reason, rewrite_target="branch main", head_sha=sha)
        self.assertEqual(tip_root, tip_default)
        tip_merge = signoff.repair_text(
            reason,
            rewrite_target="branch main",
            head_sha=sha,
            parents=("e" * 40, "f" * 40),
        )
        self.assertEqual(tip_merge, tip_default)

    def test_repair_text_unknown_parents_gives_no_example(self) -> None:
        """Omit the rebase example when the parent count of a non-tip commit is unknown."""
        sha = "d" * 40
        reason = f"commit {sha}: {signoff.REASON_MISSING}"
        text = signoff.repair_text(reason, rewrite_target="branch main", head_sha="other")
        self.assertIn(f"commit {sha} is not the checked-out tip", text)
        self.assertIn("rewrite it in the history of branch main", text)
        self.assertIn("exactly one Signed-off-by trailer", text)
        for example in ("rebase", "--root", "merge -c", "parent", "--amend"):
            self.assertNotIn(example, text)

    def test_commit_parents(self) -> None:
        """Verify commit_parents returns correct parent tuples for root, linear, and merge."""
        root = self.commit("root")
        self.assertEqual(signoff.commit_parents(root, cwd=str(self.root)), ())
        second = self.commit("second")
        self.assertEqual(signoff.commit_parents(second, cwd=str(self.root)), (root,))
        merge = self.merge(True)
        parents = signoff.commit_parents(merge, cwd=str(self.root))
        self.assertEqual(len(parents), 2)
        self.assertEqual(parents[0], self.git("rev-parse", f"{merge}^1"))
        self.assertEqual(parents[1], self.git("rev-parse", f"{merge}^2"))
        with self.assertRaises(ValueError):
            signoff.commit_parents("0" * 40, cwd=str(self.root))

    def test_commit_parents_ignores_show_signature(self) -> None:
        """Verify commit_parents ignores log.showSignature and returns only parent SHAs."""
        configure_ssh_signing(self.root, self.root)
        self.git("config", "commit.gpgsign", "true")
        self.git("config", "log.showSignature", "true")
        merge = self.merge(True)
        parents = signoff.commit_parents(merge, cwd=str(self.root))
        self.assertEqual(
            parents,
            (self.git("rev-parse", f"{merge}^1"), self.git("rev-parse", f"{merge}^2")),
        )

    def test_committer_identity_is_the_expected_identity(self) -> None:
        """Accept the committer-email trailer and refuse the user-email trailer."""
        self.git("config", "committer.email", "committer@example.invalid")
        message = self.root / "message"
        committer = "Signoff Fixture <committer@example.invalid>"
        for trailer, expected in ((committer, 0), (IDENTITY, 1)):
            with self.subTest(trailer=trailer):
                message.write_text(f"Subject\n\nSigned-off-by: {trailer}\n", encoding="utf-8")
                self.assertEqual(self.cli(message).returncode, expected)
        self.assertEqual(signoff.identity(str(self.root)), committer)

    def test_environment_committer_wins_and_email_alone_is_unset(self) -> None:
        """Follow GIT_COMMITTER_EMAIL and refuse the EMAIL variable without configuration."""
        with unittest.mock.patch.dict(os.environ, {"GIT_COMMITTER_EMAIL": "env@example.invalid"}):
            self.assertEqual(
                signoff.identity(str(self.root)), "Signoff Fixture <env@example.invalid>"
            )
        self.git("config", "--unset", "user.name")
        self.git("config", "--unset", "user.email")
        with (
            unittest.mock.patch.dict(os.environ, {"EMAIL": "auto@example.invalid"}),
            self.assertRaisesRegex(ValueError, "identity unset or empty"),
        ):
            signoff.identity(str(self.root))

    def test_literal_divider_line_in_plain_message(self) -> None:
        """Count the sign-off that follows a literal divider line in a plain message."""
        message = f"Subject\n\nBody\n---\nmore text\n\n{TRAILER}\n"
        values = signoff.message_values(message, str(self.root))
        self.assertEqual(values, [IDENTITY])
        self.assertIsNone(signoff.judge(values, IDENTITY))

    def test_verbose_commit_message_counts_only_real_trailer(self) -> None:
        """Ignore the diff and the foreign sign-off below the scissors line."""
        scissors = "# ------------------------ >8 ------------------------"
        diff = "diff --git a/f b/f\n--- a/f\n+++ b/f\n---\nSigned-off-by: F <f@example.invalid>\n"
        message = f"Subject\n\n{TRAILER}\n{scissors}\n{diff}"
        self.assertEqual(signoff.message_values(message, str(self.root)), [IDENTITY])

    def test_trailer_separator_config_does_not_change_the_policy(self) -> None:
        """Accept a colon sign-off and refuse a percent sign-off whatever separators are set."""
        self.git("config", "trailer.separators", "%:")
        message = self.root / "message"
        percent = f"Subject\n\nSigned-off-by% {IDENTITY}\n"
        for text, expected in ((f"Subject\n\n{TRAILER}\n", 0), (percent, 1)):
            with self.subTest(text=text):
                message.write_text(text, encoding="utf-8")
                result = self.cli(message)
                self.assertEqual(result.returncode, expected, result.stderr)
        self.assertEqual(signoff.message_values(percent, str(self.root)), [])

    def test_trailer_key_alias_is_not_counted(self) -> None:
        """Ignore trailer.<token>.key aliases from repo, environment and global config."""
        aliased = f"Subject\n\nApproved-by: {IDENTITY}\n"
        self.git("config", "trailer.Approved-by.key", "Signed-off-by")
        self.assertEqual(signoff.message_values(aliased, str(self.root)), [])
        literal = f"Subject\n\nOne\nTwo\nThree\n{TRAILER}\n"
        folded = "Subject\n\nSigned-off-by: Signoff Fixture\n <signoff@example.invalid>\n"
        self.assertEqual(signoff.message_values(literal, str(self.root)), [IDENTITY])
        self.assertEqual(signoff.message_values(folded, str(self.root)), [IDENTITY])
        self.git("config", "--unset", "trailer.Approved-by.key")
        param = "'trailer.Approved-by.key=Signed-off-by'"
        with unittest.mock.patch.dict(os.environ, {"GIT_CONFIG_PARAMETERS": param}):
            self.assertEqual(signoff.message_values(aliased, str(self.root)), [])
        count_env = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "trailer.Approved-by.key",
            "GIT_CONFIG_VALUE_0": "Signed-off-by",
        }
        with unittest.mock.patch.dict(os.environ, count_env):
            self.assertEqual(signoff.message_values(aliased, str(self.root)), [])
        global_cfg = self.root / "global.gitconfig"
        global_cfg.write_text('[trailer "Approved-by"]\n\tkey = Signed-off-by\n', encoding="utf-8")
        with unittest.mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(global_cfg)}):
            self.assertEqual(signoff.message_values(aliased, str(self.root)), [])

    def test_main_commit_msg_repair_texts_never_advise_amend(self) -> None:
        """Print commit-msg retry and edit instructions without advising --amend."""
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        message = self.root / "COMMIT_MSG"
        message.write_text("Subject without signoff\n", encoding="utf-8")
        status, _, err = capture_main(signoff.main, "--message-file", str(message))
        self.assertEqual(status, 1, err)
        self.assertIn(
            "retry the refused git commit command with the sign-off option (git commit --signoff); "
            "an in-progress merge also concludes with git commit --signoff",
            err,
        )
        self.assertNotIn("--amend", err)
        message.write_text(f"Subject\n\n{TRAILER}\n{TRAILER}\n", encoding="utf-8")
        status, _, err = capture_main(signoff.main, "--message-file", str(message))
        self.assertEqual(status, 1, err)
        self.assertIn(
            "edit the message so exactly one Signed-off-by trailer with the expected identity "
            "remains, then retry the refused git commit command",
            err,
        )
        self.assertNotIn("--amend", err)

    def _install_commit_msg_hook(self) -> None:
        """Install scripts/signoff.py as the fixture's commit-msg hook."""
        hook_dir = self.root / "hooks"
        hook_dir.mkdir(exist_ok=True)
        hook = hook_dir / "commit-msg"
        hook.write_text(
            "#!/bin/sh\n"
            f"exec {shlex.quote(sys.executable)} -B "
            f"{shlex.quote(str(ROOT / 'scripts' / 'signoff.py'))} "
            f'--message-file "$1"\n',
            encoding="utf-8",
        )
        hook.chmod(0o755)
        self.git("config", "core.hooksPath", str(hook_dir))

    def test_main_without_editor_reads_scissors_lines_as_text(self) -> None:
        """Judge a no-editor message as Git stores it; with an editor, cut at the scissors line."""
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        message = self.root / "COMMIT_MSG"
        for name, text, no_editor, editor in (
            ("below", SCISSORS_BELOW, 0, 1),
            ("above", SCISSORS_ABOVE, 1, 0),
        ):
            message.write_text(text, encoding="utf-8")
            with self.subTest(name=name, editor=False):
                with unittest.mock.patch.dict(os.environ, {"GIT_EDITOR": ":"}):
                    status, _, err = capture_main(signoff.main, "--message-file", str(message))
                self.assertEqual(status, no_editor, err)
            with self.subTest(name=name, editor=True):
                status, _, err = capture_main(signoff.main, "--message-file", str(message))
                self.assertEqual(status, editor, err)

    def test_file_commit_hook_agrees_with_stored_message_per_cleanup_mode(self) -> None:
        """A git commit -F the hook accepts stores a message the push-side reading accepts."""
        self._install_commit_msg_hook()
        base = self.commit("base")
        for mode in ("default", "whitespace", "verbatim", "scissors", "strip"):
            cleanup = [] if mode == "default" else [f"--cleanup={mode}"]
            for name, text, accepted in (
                ("below", SCISSORS_BELOW, True),
                ("above", SCISSORS_ABOVE, False),
            ):
                with self.subTest(mode=mode, name=name):
                    self.git("reset", "-q", "--hard", base)
                    path = self.root / f"msg-{name}.txt"
                    path.write_text(text, encoding="utf-8")
                    result = subprocess.run(  # nosec B603 B607 - fixed local git in isolated fixture.
                        ["git", "commit", "--allow-empty", "-q", "-F", str(path), *cleanup],
                        env=self.env,
                        cwd=self.root,
                        capture_output=True,
                        encoding="utf-8",
                        check=False,
                        timeout=30,
                    )
                    head = self.git("rev-parse", "HEAD")
                    if not accepted:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(head, base)
                        continue
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIsNone(signoff.check_commits(head, base, str(self.root)))

    def _run_file_commit(
        self,
        text: str,
        cleanup: str | None = None,
        config: tuple[str, ...] = (),
    ) -> subprocess.CompletedProcess[str]:
        """Run git commit -F through the commit-msg hook with optional --cleanup and -c settings."""
        self._install_commit_msg_hook()
        path = self.root / "msg-file.txt"
        path.write_text(text, encoding="utf-8")
        settings = [item for entry in config for item in ("-c", entry)]
        option = [] if cleanup is None else [f"--cleanup={cleanup}"]
        return subprocess.run(  # nosec B603 B607 - fixed local git in isolated fixture.
            ["git", *settings, "commit", "--allow-empty", "-q", "-F", str(path), *option],
            env=self.env,
            cwd=self.root,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )

    def test_file_commit_hook_applies_configured_strip_cleanup(self) -> None:
        """With commit.cleanup=strip the hook judges the message after Git drops comment lines."""
        base = self.commit("base")
        self.git("config", "commit.cleanup", "strip")
        result = self._run_file_commit(TRAILING_COMMENT)
        self.assertEqual(result.returncode, 0, result.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertNotIn("# trailing comment", self.git("log", "-1", "--format=%B"))
        self.assertIsNone(signoff.check_commits(head, base, str(self.root)))
        stripped = self.git("-c", "core.commentChar=S", "stripspace", "-s", text=LETTER_PREFIX)
        self.assertNotIn(TRAILER, stripped)
        self.git("config", "core.commentChar", "S")
        result = self._run_file_commit(LETTER_PREFIX)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(signoff.REASON_MISSING, result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)

    def test_file_commit_hook_with_unseen_cleanup_option_needs_every_mode(self) -> None:
        """A --cleanup option the hook cannot see passes only when every mode keeps the sign-off."""
        base = self.commit("base")
        self.git("config", "core.commentChar", "S")
        for cleanup in (None, "strip", "whitespace"):
            with self.subTest(cleanup=cleanup, text="letter prefix"):
                result = self._run_file_commit(LETTER_PREFIX, cleanup)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.git("rev-parse", "HEAD"), base)
        self.git("config", "--unset", "core.commentChar")
        for cleanup in (None, "strip"):
            with self.subTest(cleanup=cleanup, text="trailing comment"):
                result = self._run_file_commit(TRAILING_COMMENT, cleanup)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.git("rev-parse", "HEAD"), base)
        result = self._run_file_commit(TRAILING_COMMENT, "strip", ("commit.cleanup=strip",))
        self.assertEqual(result.returncode, 0, result.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertIsNone(signoff.check_commits(head, base, str(self.root)))

    def test_push_check_refuses_cleanup_option_overriding_configured_cleanup(self) -> None:
        """--cleanup=verbatim over commit.cleanup=strip passes commit-msg; pre-push refuses it."""
        base = self.commit("base")
        result = self._run_file_commit(TRAILING_COMMENT, "verbatim", ("commit.cleanup=strip",))
        self.assertEqual(result.returncode, 0, result.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertIn("# trailing comment", self.git("log", "-1", "--format=%B"))
        self.assertEqual(
            signoff.check_commits(head, base, str(self.root)),
            f"commit {head}: {signoff.REASON_MISSING}",
        )

    def test_file_commit_with_auto_comment_prefix_is_judged(self) -> None:
        """Without an editor, commentChar=auto strips no line, so the hook judges the kept text."""
        base = self.commit("base")
        self.git("config", "core.commentChar", "auto")
        for cleanup in (None, "strip"):
            with self.subTest(cleanup=cleanup):
                self.git("reset", "-q", "--hard", base)
                result = self._run_file_commit(LETTER_PREFIX, cleanup)
                self.assertEqual(result.returncode, 0, result.stderr)
                head = self.git("rev-parse", "HEAD")
                self.assertIsNone(signoff.check_commits(head, base, str(self.root)))
        self.git("reset", "-q", "--hard", base)
        result = self._run_file_commit(TRAILING_COMMENT, config=("commit.cleanup=strip",))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), base)

    def test_configured_cleanup_reads_the_last_value_and_refuses_others(self) -> None:
        """configured_cleanup returns the last commit.cleanup value; values Git rejects raise."""
        self.assertIsNone(signoff.configured_cleanup(str(self.root)))
        self.git("config", "commit.cleanup", "strip")
        self.git("config", "--add", "commit.cleanup", "scissors")
        self.assertEqual(signoff.configured_cleanup(str(self.root)), "scissors")
        for value in ("Strip", "", "all"):
            with self.subTest(value=value):
                self.git("config", "--replace-all", "commit.cleanup", value)
                with self.assertRaises(ValueError):
                    signoff.configured_cleanup(str(self.root))

    def test_cut_at_scissors_matches_git_locate_end(self) -> None:
        """The cut keeps text up to the newline before the prefixed scissors line, as Git does."""
        line = f"; {signoff.CUT_LINE}"
        for text, want in (
            (f"{line}rest\n", ""),
            (f"keep\n{line}rest\n", "keep\n"),
            (f"keep\n# {signoff.CUT_LINE}rest\n", f"keep\n# {signoff.CUT_LINE}rest\n"),
            (f"keep\n{line[:-1]}", f"keep\n{line[:-1]}"),
        ):
            with self.subTest(text=text):
                self.assertEqual(signoff._cut_at_scissors(text, ";"), want)

    def test_editor_commit_hook_applies_configured_cleanup(self) -> None:
        """With an editor, kept modes keep Git's comment lines; scissors cuts at its own line."""
        base = self.commit("base")
        head_text = "Subject\n\n" + TRAILER + "\n"
        for mode in ("whitespace", "verbatim"):
            with self.subTest(mode=mode):
                self.git("reset", "-q", "--hard", base)
                result = self._run_editor_commit("commit.cleanup", mode, head_text)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.git("rev-parse", "HEAD"), base)
                self.git("config", "core.hooksPath", str(self.root / "empty-hooks"))
                result = self._run_editor_commit("commit.cleanup", mode, head_text, hook=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                head = self.git("rev-parse", "HEAD")
                self.assertIsNotNone(signoff.check_commits(head, base, str(self.root)))
        for prefix in ("#", ";"):
            with self.subTest(mode="scissors", prefix=prefix):
                self.git("reset", "-q", "--hard", base)
                self.git("config", "core.commentChar", prefix)
                result = self._run_editor_commit("commit.cleanup", "scissors", head_text)
                self.assertEqual(result.returncode, 0, result.stderr)
                head = self.git("rev-parse", "HEAD")
                self.assertEqual(self.git("log", "-1", "--format=%B"), head_text.strip())
                self.assertIsNone(signoff.check_commits(head, base, str(self.root)))

    def test_editor_commit_refuses_signoff_below_a_literal_scissors_line(self) -> None:
        """The hook refuses a sign-off below a literal cut that Git would keep."""
        base = self.commit("base")
        for mode in ("strip", "default"):
            with self.subTest(mode=mode):
                self.git("reset", "-q", "--hard", base)
                result = self._run_editor_commit("commit.cleanup", mode, SCISSORS_BELOW)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.git("rev-parse", "HEAD"), base)
                self.git("config", "core.hooksPath", str(self.root / "empty-hooks"))
                result = self._run_editor_commit("commit.cleanup", mode, SCISSORS_BELOW, hook=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                head = self.git("rev-parse", "HEAD")
                self.assertIsNone(signoff.check_commits(head, base, str(self.root)))

    def test_push_check_refuses_signoff_above_a_literal_scissors_line(self) -> None:
        """The push check refuses a sign-off followed by text Git kept below a literal cut."""
        base = self.commit("base")
        result = self._run_editor_commit("commit.cleanup", "strip", SCISSORS_ABOVE)
        self.assertEqual(result.returncode, 0, result.stderr)
        head = self.git("rev-parse", "HEAD")
        stored = self.git("log", "-1", "--format=%B")
        self.assertNotIn(SCISSORS, stored)
        self.assertIn("ordinary closing paragraph", stored)
        self.assertEqual(
            signoff.check_commits(head, base, str(self.root)),
            f"commit {head}: {signoff.REASON_MISSING}",
        )

    def _run_editor_commit(
        self,
        config_key: str,
        prefix: str,
        head_text: str,
        hook: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        """Run git commit with a scripted editor and, unless hook is False, the commit-msg hook."""
        if hook:
            self._install_commit_msg_hook()
        self.git("config", config_key, prefix)
        editor_script = self.root / "editor.py"
        editor_script.write_text(
            "import sys\n"
            "from pathlib import Path\n"
            "head = Path(sys.argv[0]).with_name('editor-head.txt')\n"
            "head_text = head.read_text(encoding='utf-8')\n"
            "p = sys.argv[1]\n"
            "orig = Path(p).read_text(encoding='utf-8')\n"
            "Path(p).write_text(head_text + orig, encoding='utf-8')\n",
            encoding="utf-8",
        )
        (self.root / "editor-head.txt").write_text(head_text, encoding="utf-8")
        editor_cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(editor_script))}"
        env = {**self.env, "GIT_EDITOR": editor_cmd}
        return subprocess.run(  # nosec B603 B607 - fixed local git in isolated fixture.
            ["git", "commit", "--allow-empty"],
            env=env,
            cwd=self.root,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )

    def test_editor_commit_honours_non_default_comment_prefix(self) -> None:
        """A commit-msg hook accepts a valid sign-off when the comment prefix is non-default."""
        head = "Subject\n\n" + TRAILER + "\n"
        for key, prefix in [("core.commentChar", ";"), ("core.commentString", "//")]:
            with self.subTest(key=key):
                result = self._run_editor_commit(key, prefix, head)
                self.assertEqual(result.returncode, 0, result.stderr)
                log = self.git("log", "-1", "--format=%B")
                self.assertIn(TRAILER, log)
                for line in log.splitlines():
                    self.assertFalse(
                        line.startswith(prefix),
                        f"unexpected {prefix!r} line: {line!r}",
                    )

    def test_editor_commit_without_signoff_still_refused_with_prefix(self) -> None:
        """A commit-msg hook refuses a message lacking sign-off under a non-default prefix."""
        self.commit("initial")
        before = self.git("rev-parse", "HEAD")
        head = "Subject\n\n"
        result = self._run_editor_commit("core.commentChar", ";", head)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no Signed-off-by trailer", result.stderr)
        after = self.git("rev-parse", "HEAD")
        self.assertEqual(before, after)

    def test_message_values_comment_prefix_unit(self) -> None:
        """message_values honours an explicit comment prefix and keeps aliases isolated."""
        msg = "Subject\n\n" + TRAILER + "\n\n; Please enter the commit message\n; On branch main\n"
        self.assertEqual(
            signoff.message_values(msg, str(self.root), comment_prefix=";"),
            [IDENTITY],
        )
        self.assertEqual(signoff.message_values(msg, str(self.root)), [])
        self.git("config", "trailer.Approved-by.key", "Signed-off-by")
        aliased = "Subject\n\nApproved-by: " + IDENTITY + "\n\n; comment\n"
        self.assertEqual(
            signoff.message_values(aliased, str(self.root), comment_prefix=";"),
            [],
        )

    def test_effective_comment_prefix_last_set_wins(self) -> None:
        """effective_comment_prefix returns the last-set value or None when unset."""
        self.assertIsNone(signoff.effective_comment_prefix(str(self.root)))
        self.git("config", "core.commentChar", ";")
        self.assertEqual(signoff.effective_comment_prefix(str(self.root)), ";")
        self.git("config", "core.commentString", "//")
        want = "//" if self._comment_string_read() else ";"
        self.assertEqual(signoff.effective_comment_prefix(str(self.root)), want)

    def _comment_string_read(self) -> bool:
        """Return True when the installed Git reads core.commentString (2.45 and later)."""
        return signoff.git_version(str(self.root)) >= signoff.COMMENT_STRING_VERSION

    def test_git_version_reads_release_lines(self) -> None:
        """Read major and minor from release, vendor and rc lines; refuse anything else."""
        for output, want in (
            ("git version 2.44.1\n", (2, 44)),
            ("git version 2.45.0.windows.1\n", (2, 45)),
            ("git version 2.39.5 (Apple Git-154)\n", (2, 39)),
            ("git version 3.0.0-rc1\n", (3, 0)),
        ):
            with (
                self.subTest(output=output),
                unittest.mock.patch.object(signoff, "git", return_value=output),
            ):
                self.assertEqual(signoff.git_version(), want)
        for output in ("", "version 2.45\n", "git version two\n"):
            with (
                self.subTest(output=output),
                unittest.mock.patch.object(signoff, "git", return_value=output),
                self.assertRaises(ValueError),
            ):
                signoff.git_version()
        self.assertGreaterEqual(signoff.git_version(str(self.root)), (2, 0))

    def test_comment_string_ignored_before_git_2_45(self) -> None:
        """Keep core.commentChar on Git 2.44; a later core.commentString wins from 2.45 on."""
        self.git("config", "core.commentChar", ";")
        self.git("config", "core.commentString", "//")
        for version, want in (((2, 44), ";"), ((2, 45), "//"), ((3, 0), "//")):
            with (
                self.subTest(version=version),
                unittest.mock.patch.object(signoff, "git_version", return_value=version),
            ):
                self.assertEqual(signoff.effective_comment_prefix(str(self.root)), want)
        self.git("config", "--unset", "core.commentChar")
        with unittest.mock.patch.object(signoff, "git_version", return_value=(2, 44)):
            self.assertIsNone(signoff.effective_comment_prefix(str(self.root)))
        with unittest.mock.patch.object(signoff, "git_version", side_effect=AssertionError):
            self.git("config", "--unset", "core.commentString")
            self.git("config", "core.commentChar", ";")
            self.assertEqual(signoff.effective_comment_prefix(str(self.root)), ";")

    def test_effective_comment_prefix_auto_raises(self) -> None:
        """effective_comment_prefix raises ValueError when the effective value is auto."""
        for key, val in [
            ("core.commentChar", "auto"),
            ("core.commentString", "auto"),
            ("core.commentChar", "AUTO"),
        ]:
            with self.subTest(key=key, val=val):
                self.git("config", "--add", key, val)
                with self.assertRaises(ValueError) as ctx:
                    signoff.effective_comment_prefix(str(self.root))
                self.assertIn("auto", str(ctx.exception))

    def test_effective_comment_prefix_auto_then_explicit(self) -> None:
        """effective_comment_prefix returns the explicit value when set after auto."""
        self.git("config", "core.commentChar", "auto")
        self.git("config", "core.commentString", "//")
        if self._comment_string_read():
            self.assertEqual(signoff.effective_comment_prefix(str(self.root)), "//")
            return
        with self.assertRaises(ValueError):
            signoff.effective_comment_prefix(str(self.root))

    def test_editor_commit_auto_prefix_refused(self) -> None:
        """A commit-msg hook refuses with cannot-decide when commentChar is auto."""
        self.commit("initial")
        before = self.git("rev-parse", "HEAD")
        head = "# Please enter the commit message\n\n" + TRAILER + "\n"
        result = self._run_editor_commit("core.commentChar", "auto", head)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot decide", result.stderr)
        self.assertIn("auto", result.stderr)
        after = self.git("rev-parse", "HEAD")
        self.assertEqual(before, after)


class CommitRangeTest(GitFixture):
    """Check ordinary and merge commits through real bounded Git history reads."""

    def test_scissors_message_with_helper_prefix(self) -> None:
        """Scissors line above sign-off is preserved when using a control-char prefix."""
        msg = (
            "Subject\n\n# ------------------------ >8 ------------------------\nkeep\n\n"
            + TRAILER
            + "\n"
        )
        prefix = signoff._pick_comment_prefix(msg)
        self.assertEqual(
            signoff.message_values(msg, str(self.root), comment_prefix=prefix), [IDENTITY]
        )
        self.assertEqual(signoff.message_values(msg, str(self.root)), [])

    def test_pick_comment_prefix_boundary(self) -> None:
        """Helper skips a candidate that starts a line and raises when all are used."""
        msg = "\x01 note\n\n" + TRAILER + "\n"
        prefix = signoff._pick_comment_prefix(msg)
        self.assertEqual(prefix, "\x02")
        self.assertEqual(
            signoff.message_values(msg, str(self.root), comment_prefix=prefix), [IDENTITY]
        )
        all_used = "".join(f"{c} w{i}\n" for i, c in enumerate(signoff._COMMENT_PREFIX_CANDIDATES))
        with self.assertRaises(ValueError):
            signoff._pick_comment_prefix(all_used)

    def test_check_commits_scissors_stored_commit(self) -> None:
        """check_commits accepts a stored commit whose message contains a scissors line."""
        self.git("config", "core.commentChar", ";")
        msg = (
            "Subject\n\n# ------------------------ >8 ------------------------\nkeep\n\n"
            + TRAILER
            + "\n"
        )
        path = self.root / "msg.txt"
        path.write_text(msg, encoding="utf-8")
        self.git("commit", "--allow-empty", "--cleanup=strip", "-F", str(path))
        sha = self.git("rev-parse", "HEAD")
        self.assertIsNone(signoff.check_commits(sha, ZERO, str(self.root)))

    def test_checked_out_ref_branch_and_detached(self) -> None:
        """checked_out_ref returns the branch ref or None when detached."""
        self.commit()
        self.assertEqual(signoff.checked_out_ref(str(self.root)), "refs/heads/main")
        self.git("checkout", "-q", "--detach")
        self.assertIsNone(signoff.checked_out_ref(str(self.root)))

    def test_signed_ordinary_commit(self) -> None:
        """Accept one correctly signed-off ordinary commit on a new branch."""
        sha = self.commit()
        self.assertIsNone(signoff.check_commits(sha, ZERO, str(self.root)))

    def test_merge_signoff_required(self) -> None:
        """Reject the planted unsigned-off merge even when both parents comply."""
        sha = self.merge(False)
        self.assertEqual(len(self.git("show", "-s", "--format=%P", sha).split()), 2)
        self.assertEqual(
            signoff.check_commits(sha, ZERO, str(self.root)),
            f"commit {sha}: no Signed-off-by trailer",
        )
        self.git("commit", "--amend", "--no-edit", "--signoff")
        self.assertIsNone(
            signoff.check_commits(self.git("rev-parse", "HEAD"), ZERO, str(self.root))
        )

    def test_merge_with_signoff_option(self) -> None:
        """Accept a two-parent merge created with the sign-off option."""
        self.assertIsNone(signoff.check_commits(self.merge(True), ZERO, str(self.root)))

    def test_commit_duplicate_and_foreign_trailers(self) -> None:
        """Preserve duplicate and foreign trailer values in the single Git log read."""
        for suffix, reason in (
            (f"{TRAILER}\n{TRAILER}", "more than one"),
            ("Signed-off-by: Other <other@example.invalid>", "other identity"),
        ):
            with self.subTest(reason=reason):
                sha = self.commit(f"fixture\n\n{suffix}", signed=False)
                self.assertIn(reason, signoff.check_commits(sha, ZERO, str(self.root)))

    def test_commit_folded_value(self) -> None:
        """Unfold commit trailers consistently with the message-file parser."""
        sha = self.commit(
            "Subject\n\nSigned-off-by: Signoff Fixture\n <signoff@example.invalid>", signed=False
        )
        self.assertIsNone(signoff.check_commits(sha, ZERO, str(self.root)))

    def test_remote_tracking_ref_never_limits_history_but_tips_do(self) -> None:
        """Count history behind tracking refs as introduced; only advertised tips exclude it."""
        self.git("remote", "add", "origin", "https://example.invalid/origin.git")
        old = self.commit("published without signoff", signed=False)
        self.git("update-ref", "refs/remotes/origin/main", old)
        self.assertEqual(signoff.introduced_commits(old, ZERO, str(self.root)), [old])
        refused = signoff.check_commits(old, ZERO, str(self.root))
        self.assertIsNotNone(refused)
        self.assertIn(old, refused)
        self.assertEqual(
            signoff.introduced_commits(old, ZERO, str(self.root), tip_sets=[(old,)]), []
        )
        self.assertIsNone(signoff.check_commits(old, ZERO, str(self.root), tip_sets=[(old,)]))
        sha = self.commit("new signed work")
        self.assertEqual(
            signoff.introduced_commits(sha, ZERO, str(self.root), tip_sets=[(old,)]), [sha]
        )

    def test_remote_head_is_excluded_when_locally_known(self) -> None:
        """Exclude an advertised remote head even without any remote-tracking reference."""
        old = self.commit("published", signed=False)
        sha = self.commit("introduced")
        self.assertEqual(signoff.introduced_commits(sha, old, str(self.root)), [sha])
        self.assertIsNone(signoff.check_commits(sha, old, str(self.root)))

    def test_unknown_remote_head_does_not_fetch(self) -> None:
        """Check available local history when the remote's advertised object is absent."""
        sha = self.commit()
        self.assertEqual(signoff.introduced_commits(sha, "f" * 40, str(self.root)), [sha])

    def test_exact_cap_and_one_above(self) -> None:
        """Accept exactly MAX_COMMITS real commits and refuse one above the fixed cap."""
        tree = self.git("mktree")
        parent = []
        for index in range(signoff.MAX_COMMITS + 1):
            sha = self.git("commit-tree", tree, *parent, text=f"commit {index}\n\n{TRAILER}\n")
            parent = ["-p", sha]
            if index == signoff.MAX_COMMITS - 1:
                self.assertEqual(
                    len(signoff.introduced_commits(sha, ZERO, str(self.root))), signoff.MAX_COMMITS
                )
                self.assertIsNone(signoff.check_commits(sha, ZERO, str(self.root)))
        with self.assertRaisesRegex(ValueError, "more than 1000 introduced commits"):
            signoff.check_commits(sha, ZERO, str(self.root))

    def test_one_log_call_per_nonempty_update(self) -> None:
        """Read all selected commits in one log call and skip log reads for an empty range."""
        sha = self.commit()
        self.commit("second")
        with unittest.mock.patch.object(signoff, "_start_log", wraps=signoff._start_log) as log:
            self.assertIsNone(
                signoff.check_commits(self.git("rev-parse", "HEAD"), ZERO, str(self.root))
            )
        self.assertEqual(log.call_count, 1)
        with unittest.mock.patch.object(signoff, "_start_log", wraps=signoff._start_log) as log:
            self.assertIsNone(signoff.check_commits(sha, ZERO, str(self.root), tip_sets=[(sha,)]))
        self.assertEqual(log.call_count, 0)

    def test_partial_clone_tip_does_not_trigger_lazy_fetch(self) -> None:
        """Verify that a partial clone tip absent locally does not trigger a lazy fetch."""
        source = self.root / "source.git"
        self.git("init", "-q", "--bare", str(source))
        self.git("-C", str(source), "config", "uploadpack.allowFilter", "true")
        self.commit("base")
        self.git("push", "-q", str(source), "HEAD:refs/heads/main")
        clone = self.root / "clone"
        self.git(
            "-c",
            "protocol.file.allow=always",
            "clone",
            "-q",
            "--filter=blob:none",
            f"file://{source}",
            str(clone),
        )
        self.git("-C", str(clone), "config", "user.name", "Signoff Fixture")
        self.git("-C", str(clone), "config", "user.email", "signoff@example.invalid")
        self.git("-C", str(clone), "config", "protocol.file.allow", "always")
        self.git("-C", str(clone), "commit", "--allow-empty", "-qm", "local work", "--signoff")
        local = self.git("-C", str(clone), "rev-parse", "HEAD")
        remote_only = self.commit("remote only")
        self.git("push", "-q", str(source), "HEAD:refs/heads/other")
        probe_env = {**self.env, "GIT_NO_LAZY_FETCH": "1"}
        probe = subprocess.run(  # nosec B603 B607 - local fixture argv, no shell, timeout set.
            ["git", "-C", str(clone), "cat-file", "-e", remote_only],
            env=probe_env,
            capture_output=True,
            timeout=30,
            check=False,
        )
        skip_if_lazy_fetch_ignored(probe)
        trace_file = self.root / "trace.txt"
        with unittest.mock.patch.dict(os.environ, {"GIT_TRACE": str(trace_file)}):
            result = signoff.introduced_commits(local, ZERO, str(clone), tip_sets=[(remote_only,)])
        self.assertIn(local, result)
        trace_text = ""
        if trace_file.exists():
            trace_text = trace_file.read_text(encoding="utf-8")
        self.assertFalse(any("fetch" in line for line in trace_text.splitlines()))
        probe2 = subprocess.run(  # nosec B603 B607 - local fixture argv, no shell, timeout set.
            ["git", "-C", str(clone), "cat-file", "-e", remote_only],
            env=probe_env,
            capture_output=True,
            timeout=30,
            check=False,
        )
        self.assertNotEqual(probe2.returncode, 0)

    def test_lazy_fetch_skip_helper_cases(self) -> None:
        """The skip helper raises SkipTest naming the variable only when the object is present."""
        found = subprocess.CompletedProcess([], 0, b"", b"")
        with self.assertRaisesRegex(unittest.SkipTest, "GIT_NO_LAZY_FETCH"):
            skip_if_lazy_fetch_ignored(found)
        missing = subprocess.CompletedProcess([], 1, b"", b"")
        try:
            skip_if_lazy_fetch_ignored(missing)
        except unittest.SkipTest:
            self.fail("helper skipped although the object was absent")

    def test_rev_list_introduced_passes_no_lazy_fetch_env(self) -> None:
        """Verify that _rev_list_introduced passes GIT_NO_LAZY_FETCH in both git calls."""
        sha = "a" * 40
        with (
            unittest.mock.patch.object(signoff, "_run_git", side_effect=[sha, ""]) as mock_run,
            unittest.mock.patch.dict(os.environ, {"KEEP_ME": "1"}),
        ):
            signoff.introduced_commits(sha, ZERO, str(self.root))
        self.assertEqual(mock_run.call_count, 2)
        for call in mock_run.call_args_list:
            env = call.kwargs.get("env") or {}
            self.assertEqual(env.get("GIT_NO_LAZY_FETCH"), "1")
            self.assertEqual(env.get("KEEP_ME"), "1")

    def test_pushed_sha_must_be_a_local_commit(self) -> None:
        """Refuse a pushed sha that is not a local commit instead of reporting no history."""
        with self.subTest(tip_sets=()), self.assertRaisesRegex(ValueError, "is not a local commit"):
            signoff.introduced_commits("e" * 40, ZERO, str(self.root))
        fresh = self.commit()
        with (
            self.subTest(tip_sets=[(fresh,)]),
            self.assertRaisesRegex(ValueError, "is not a local commit"),
        ):
            signoff.introduced_commits("e" * 40, ZERO, str(self.root), tip_sets=[(fresh,)])

    def test_tip_missing_locally_is_ignored(self) -> None:
        """Ignore an advertised tip that is not a local object; nothing is fetched."""
        sha = self.commit()
        self.assertEqual(
            signoff.introduced_commits(sha, ZERO, str(self.root), tip_sets=[("f" * 40,)]),
            [sha],
        )

    def test_malformed_log_fails_closed(self) -> None:
        """Refuse incomplete or unexpected commit records instead of trusting partial output."""
        sha = self.commit()
        cases = (
            ("", PARSE_ERROR),
            (f"{sha}\0{IDENTITY}", PARSE_ERROR),
            (f"{'f' * 40}\0{IDENTITY}\0", ORDER_ERROR),
            (f"{sha}\0subject\n\n{TRAILER}\n\0extra", PARSE_ERROR),
        )
        for raw, error in cases:
            with (
                self.subTest(raw=raw),
                unittest.mock.patch.object(
                    signoff, "git", side_effect=[f"{IDENTITY} 1700000000 +0000\n"]
                ),
                unittest.mock.patch.object(
                    signoff, "_start_log", return_value=FakeLogProcess(raw.encode("utf-8"))
                ) as start_log,
            ):
                with self.assertRaisesRegex(ValueError, f"^{re.escape(error)}$"):
                    signoff.check_commits(sha, ZERO, str(self.root))
                start_log.assert_called_once_with([sha], str(self.root))

    def test_replacement_object_does_not_hide_unsigned_commit(self) -> None:
        """Refuse an unsigned commit even when a local replacement names a signed copy."""
        tree = self.git("mktree")
        unsigned = self.git("commit-tree", tree, text="unsigned\n")
        signed = self.git("commit-tree", tree, text=f"unsigned\n\n{TRAILER}\n")
        self.git("replace", unsigned, signed)
        self.assertEqual(
            signoff.check_commits(unsigned, ZERO, str(self.root)),
            f"commit {unsigned}: no Signed-off-by trailer",
        )

    def test_commit_committer_identity_is_the_expected_identity(self) -> None:
        """Accept a commit signed with the committer email and refuse the user-email one."""
        self.git("config", "committer.email", "committer@example.invalid")
        accepted = self.commit("fixture")
        self.assertIn("committer@example.invalid", self.git("show", "-s", "--format=%B", accepted))
        self.assertIsNone(signoff.check_commits(accepted, ZERO, str(self.root)))
        refused = self.commit(f"fixture\n\n{TRAILER}", signed=False)
        self.assertIn("other identity", signoff.check_commits(refused, ZERO, str(self.root)))

    def test_commit_with_literal_divider_counts_its_trailer(self) -> None:
        """Count the commit sign-off after a literal divider line in the log read."""
        sha = self.commit(f"fixture\n\nbody\n---\nmore\n\n{TRAILER}", signed=False)
        self.assertIsNone(signoff.check_commits(sha, ZERO, str(self.root)))

    def test_commit_trailer_separator_config_does_not_change_the_policy(self) -> None:
        """Accept a signed commit and refuse a percent sign-off commit under trailer.separators."""
        self.git("config", "trailer.separators", "%:")
        self.assertIsNone(signoff.check_commits(self.commit("fixture"), ZERO, str(self.root)))
        percent = self.commit(f"fixture\n\nSigned-off-by% {IDENTITY}", signed=False)
        reason = signoff.check_commits(percent, ZERO, str(self.root))
        self.assertIsNotNone(reason)
        self.assertIn("no Signed-off-by", reason)

    def test_empty_signoff_trailer_is_counted(self) -> None:
        """Refuse an empty sign-off before or after a valid one and accept a single valid one."""
        tree = self.git("mktree")
        for text, valid in (
            (f"Signed-off-by:\n{TRAILER}", False),
            (f"{TRAILER}\nSigned-off-by:", False),
            (TRAILER, True),
        ):
            with self.subTest(text=text):
                sha = self.git("commit-tree", tree, text=f"fixture\n\n{text}\n")
                reason = signoff.check_commits(sha, ZERO, str(self.root))
                if valid:
                    self.assertIsNone(reason)
                else:
                    self.assertIn("more than one", reason or "")

    def test_malformed_log_after_identity_fails_closed(self) -> None:
        """Refuse malformed log records once the committer identity read succeeded."""
        sha = self.commit()
        ident = f"{IDENTITY} 1700000000 +0000\n"
        signed_msg = f"subject\n\n{TRAILER}\n"
        cases = (
            ("", PARSE_ERROR),
            (f"{sha}\0{TRAILER}", PARSE_ERROR),
            (f"{'f' * 40}\0{TRAILER}\0", ORDER_ERROR),
            (f"{sha}\0{signed_msg}\0extra", PARSE_ERROR),
        )
        for raw, error in cases:
            with (
                self.subTest(raw=raw),
                unittest.mock.patch.object(signoff, "git", side_effect=[ident]),
                unittest.mock.patch.object(
                    signoff, "_start_log", return_value=FakeLogProcess(raw.encode("utf-8"))
                ) as start_log,
            ):
                with self.assertRaisesRegex(ValueError, f"^{re.escape(error)}$"):
                    signoff.check_commits(sha, ZERO, str(self.root))
                start_log.assert_called_once_with([sha], str(self.root))

    def test_commit_trailer_key_alias_is_not_counted(self) -> None:
        """Refuse an Approved-by commit aliased to Signed-off-by in repo or env config."""
        aliased = self.commit(f"Subject\n\nApproved-by: {IDENTITY}", signed=False)
        self.git("config", "trailer.Approved-by.key", "Signed-off-by")
        self.assertEqual(
            signoff.check_commits(aliased, ZERO, str(self.root)),
            f"commit {aliased}: no Signed-off-by trailer",
        )
        signed = self.commit("signed with alias configured", signed=True)
        self.assertIsNone(signoff.check_commits(signed, aliased, str(self.root)))
        self.git("config", "--unset", "trailer.Approved-by.key")
        param = "'trailer.Approved-by.key=Signed-off-by'"
        with unittest.mock.patch.dict(os.environ, {"GIT_CONFIG_PARAMETERS": param}):
            self.assertEqual(
                signoff.check_commits(aliased, ZERO, str(self.root)),
                f"commit {aliased}: no Signed-off-by trailer",
            )

    def test_log_output_encoding_requests_utf8(self) -> None:
        """Decode non-ASCII sign-off identities as UTF-8 despite i18n.logOutputEncoding."""
        self.git("config", "user.name", "José Fixture")
        self.git("config", "i18n.logOutputEncoding", "ISO-8859-1")
        sha = self.commit("utf8 signoff", signed=True)
        try:
            reason = signoff.check_commits(sha, ZERO, str(self.root))
        except ValueError as exc:
            self.fail(f"UTF-8 commit failed under logOutputEncoding: {exc}")
        else:
            self.assertIsNone(reason)

    def test_oversized_log_record_stops_reading_and_kills_git(self) -> None:
        """Stop reading and kill Git when a single field exceeds the byte limit."""
        sha = self.commit()
        raw = sha.encode() + b"\0" + b"x" * (4 * 1024 * 1024) + b"\0"
        fake = FakeLogProcess(raw)
        with (
            unittest.mock.patch.object(signoff, "MAX_MESSAGE_CHARS", 64),
            unittest.mock.patch.object(signoff, "MAX_FIELD_BYTES", 256),
            unittest.mock.patch.object(signoff, "_start_log", return_value=fake),
            self.assertRaisesRegex(ValueError, "message exceeds 64 characters"),
        ):
            signoff.check_commits(sha, ZERO, str(self.root))
        self.assertTrue(fake.stdout.closed)
        self.assertIsNotNone(fake.stdout.position_before_close)
        self.assertLess(fake.stdout.position_before_close, len(raw))
        self.assertTrue(fake.killed)
        self.assertEqual(fake.waits, [signoff.GIT_TIMEOUT])

    def test_log_refusal_reaps_real_git(self) -> None:
        """Kill and reap the real Git process when a commit is refused."""
        unsigned = self.commit("first", signed=False)
        self.commit("second")
        processes: list[subprocess.Popen[bytes]] = []
        original = signoff._start_log

        def spy(commits: Sequence[str], cwd: str | None) -> subprocess.Popen[bytes]:
            """Call the real _start_log and record the process."""
            proc = original(commits, cwd)
            processes.append(proc)
            return proc

        with unittest.mock.patch.object(signoff, "_start_log", side_effect=spy):
            result = signoff.check_commits(self.git("rev-parse", "HEAD"), ZERO, str(self.root))
        self.assertEqual(result, f"commit {unsigned}: no Signed-off-by trailer")
        self.assertEqual(len(processes), 1)
        self.assertIsNotNone(processes[0].returncode)
        self.assertTrue(processes[0].stdout.closed)

    def test_log_nonzero_exit_fails_closed(self) -> None:
        """Raise when the log process exits with a nonzero status."""
        sha = self.commit()
        msg = f"subject\n\n{TRAILER}\n"
        fake = FakeLogProcess(f"{sha}\0{msg}\0".encode(), returncode=128)
        with (
            unittest.mock.patch.object(signoff, "_start_log", return_value=fake),
            self.assertRaisesRegex(ValueError, "git log exited 128"),
        ):
            signoff.check_commits(sha, ZERO, str(self.root))

    def test_deadline_kill_ends_log_read_and_reaps_git(self) -> None:
        """Kill and reap Git when the deadline passes mid-read; refuse with the deadline text."""
        sha = "a" * 40
        fake = BlockingLogProcess()
        with (
            unittest.mock.patch.object(signoff, "introduced_commits", return_value=[sha]),
            unittest.mock.patch.object(signoff, "identity", return_value=IDENTITY),
            unittest.mock.patch.object(signoff, "call_timeout", return_value=0.05),
            unittest.mock.patch.object(signoff, "_start_log", return_value=fake),
            self.assertRaisesRegex(
                ValueError, "sign-off check deadline passed while reading git log"
            ),
        ):
            signoff.check_commits(sha, ZERO, str(self.root))
        self.assertTrue(fake.killed)
        self.assertEqual(fake.waits, [signoff.GIT_TIMEOUT])
        self.assertTrue(fake.stdout.closed)

    def test_timeout_kill_reaps_git_and_raises_value_error(self) -> None:
        """A timed-out wait is reaped with a second wait before raising ValueError."""
        fake = FakeLogProcess(b"", timeout_waits=1)
        with self.assertRaisesRegex(ValueError, "git log did not exit"):
            signoff._finish_log(fake, True)
        self.assertTrue(fake.killed)
        self.assertEqual(fake.waits, [signoff.GIT_TIMEOUT, signoff.GIT_TIMEOUT])
        self.assertTrue(fake.stdout.closed)

    def test_double_timeout_still_raises_value_error(self) -> None:
        """Two consecutive timed-out waits still raise ValueError, not TimeoutExpired."""
        fake = FakeLogProcess(b"", timeout_waits=2)
        with self.assertRaisesRegex(ValueError, "git log did not exit"):
            signoff._finish_log(fake, True)
        self.assertTrue(fake.killed)
        self.assertEqual(fake.waits, [signoff.GIT_TIMEOUT, signoff.GIT_TIMEOUT])
        self.assertTrue(fake.stdout.closed)

    def test_log_records_order_and_count(self) -> None:
        """Verify _log_records pairs fields, checks order, and enforces count."""
        a = "a" * 40
        b = "b" * 40
        good = f"{a}\0msg-a\0{b}\0msg-b\0".encode()
        records = list(signoff._log_records(io.BytesIO(good), [a, b]))
        self.assertEqual(records, [(a, "msg-a"), (b, "msg-b")])
        swapped = f"{b}\0msg-b\0{a}\0msg-a\0".encode()
        with self.assertRaisesRegex(ValueError, "unexpected commit order"):
            list(signoff._log_records(io.BytesIO(swapped), [a, b]))
        short = f"{a}\0msg-a\0".encode()
        with self.assertRaisesRegex(ValueError, "cannot parse"):
            list(signoff._log_records(io.BytesIO(short), [a, b]))

    def test_trailing_output_refused_as_trailing_at_once(self) -> None:
        """Refuse output after the last expected record as trailing output, at any length."""
        a = "a" * 40
        with unittest.mock.patch.object(signoff, "MAX_FIELD_BYTES", 256):
            with self.subTest("trailing longer than field limit"):
                data = f"{a}\0msg-a\0" + "x" * 257
                stream = io.BytesIO(data.encode())
                with self.assertRaisesRegex(ValueError, "cannot parse Git commit trailer records"):
                    list(signoff._log_records(stream, [a]))
            with self.subTest("trailing single byte"):
                data = f"{a}\0msg-a\0x"
                stream = io.BytesIO(data.encode())
                with self.assertRaisesRegex(ValueError, "cannot parse Git commit trailer records"):
                    list(signoff._log_records(stream, [a]))
            with self.subTest("trailing complete extra field"):
                data = f"{a}\0msg-a\0extra\0"
                stream = io.BytesIO(data.encode())
                with self.assertRaisesRegex(ValueError, "cannot parse Git commit trailer records"):
                    list(signoff._log_records(stream, [a]))

    def test_refusal_returns_before_later_records(self) -> None:
        """Return the first refusal before reading the records that follow it."""
        self.commit("first")
        self.commit("second")
        head = self.git("rev-parse", "HEAD")
        fakes: list[FakeLogProcess] = []
        shas: list[str] = []
        raws: list[bytes] = []

        def build_fake(commits: Sequence[str], cwd: str | None) -> subprocess.Popen[bytes]:
            """Build a FakeLogProcess from the commits list."""
            shas.append(commits[0])
            raw = commits[0].encode() + b"\0" + b"unsigned msg\n\0" + b"x" * (4 * 1024 * 1024)
            raws.append(raw)
            fake = FakeLogProcess(raw)
            fakes.append(fake)
            return fake

        with (
            unittest.mock.patch.object(signoff, "MAX_FIELD_BYTES", 256),
            unittest.mock.patch.object(signoff, "_start_log", side_effect=build_fake),
        ):
            result = signoff.check_commits(head, ZERO, str(self.root))
        self.assertEqual(result, f"commit {shas[0]}: no Signed-off-by trailer")
        self.assertTrue(fakes[0].killed)
        self.assertEqual(fakes[0].waits, [signoff.GIT_TIMEOUT])
        self.assertTrue(fakes[0].stdout.closed)
        self.assertIsNotNone(fakes[0].stdout.position_before_close)
        self.assertLess(fakes[0].stdout.position_before_close, len(raws[0]))


class MessagePathStdinTest(GitFixture):
    """Exercise the hook message-path channel that reads one path line from stdin."""

    def _run_signoff_stdin(
        self, path_line: str, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run signoff with --message-path-stdin and the given path line on stdin."""
        return subprocess.run(  # nosec B603 - fixed Python argv, fixture paths, no shell.
            [sys.executable, "-B", str(ROOT / "scripts/signoff.py"), "--message-path-stdin"],
            input=path_line,
            cwd=cwd or self.root,
            env=self.env,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )

    def test_message_path_stdin_signed_and_unsigned(self) -> None:
        """Accept a signed message file path and refuse an unsigned one through stdin."""
        relative = self.git("rev-parse", "--git-path", "COMMIT_EDITMSG")
        message = self.root / relative
        message.write_text(f"Subject\n\n{TRAILER}\n", encoding="utf-8")
        signed = self._run_signoff_stdin(relative + "\n")
        self.assertEqual(signed.returncode, 0, signed.stderr)
        message.write_text("Subject without trailer\n", encoding="utf-8")
        refused = self._run_signoff_stdin(relative + "\n")
        self.assertEqual(refused.returncode, 1, refused.stderr)
        self.assertIn("no Signed-off-by", refused.stderr)

    def test_message_path_stdin_fail_closed_inputs(self) -> None:
        """Refuse empty stdin, two lines and a missing file with exit status two."""
        message = self.root / "present.txt"
        message.write_text(f"Subject\n\n{TRAILER}\n", encoding="utf-8")
        for path_line, label in (
            ("", "empty"),
            (f"{message}\nsecond\n", "two lines"),
            (str(self.root / "absent.txt") + "\n", "missing file"),
        ):
            with self.subTest(label=label):
                result = self._run_signoff_stdin(path_line)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("cannot decide", result.stderr)

    def test_message_path_stdin_allow_list_accepts_git_message_files(self) -> None:
        """Accept the commit and merge message files in relative and absolute form."""
        for name in ("COMMIT_EDITMSG", "MERGE_MSG"):
            relative = self.git("rev-parse", "--git-path", name)
            (self.root / relative).write_text(f"Subject\n\n{TRAILER}\n", encoding="utf-8")
            for form in (relative, str(self.root / relative)):
                with self.subTest(name=name, form=form):
                    result = self._run_signoff_stdin(form + "\n")
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_message_path_stdin_allow_list_accepts_linked_worktree_file(self) -> None:
        """Accept the commit message file of a linked worktree read from that worktree."""
        self.commit("base")
        linked = self.root / "linked-worktree"
        self.git("worktree", "add", "-q", "-b", "side", str(linked))
        named = subprocess.run(  # nosec B603 B607 - fixture Git argv, no shell, timeout set.
            ["git", "rev-parse", "--git-path", "COMMIT_EDITMSG"],
            cwd=linked,
            env=self.env,
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        ).stdout.strip()
        self.assertTrue(Path(named).is_absolute(), named)
        Path(named).write_text(f"Subject\n\n{TRAILER}\n", encoding="utf-8")
        result = self._run_signoff_stdin(named + "\n", cwd=linked)
        self.assertEqual(result.returncode, 0, result.stderr)

    def _reinit_git_dir(self, name: str) -> Path:
        """Move the fixture's Git directory to a new parent under the given name."""
        parent = self.root / "git-dirs" / str(len(list(self.root.glob("git-dirs/*"))))
        parent.mkdir(parents=True)
        self.git("init", "-q", "--separate-git-dir", str(parent / name))
        return parent / name

    def test_message_path_stdin_accepts_raw_and_shell_quoted_path(self) -> None:
        """Judge the same file for the path as it is and for its shell-quoted form."""
        self._check_raw_and_quoted("a b", "a$HOME b", "$(id)", "a'b", "a' b", "'q'", "a`id`")

    @unittest.skipUnless(os.name == "posix", "fixture path is not a valid Windows name")
    def test_message_path_stdin_accepts_posix_only_names(self) -> None:
        """Judge both forms for a double quote, a backslash and a trailing space."""
        self._check_raw_and_quoted('a"b', "a\\b", "end ")

    def _check_raw_and_quoted(self, *names: str) -> None:
        """Pass a signed and refuse an unsigned message in either form of each path."""
        for name in names:
            message = self._reinit_git_dir(name) / "MERGE_MSG"
            quoted = shlex.quote(str(message))
            self.assertNotEqual(quoted, str(message))
            for form in (str(message), quoted):
                with self.subTest(form=form):
                    message.write_text(f"Subject\n\n{TRAILER}\n", encoding="utf-8")
                    signed = self._run_signoff_stdin(form + "\n")
                    self.assertEqual(signed.returncode, 0, signed.stderr)
                    message.write_text("Subject without trailer\n", encoding="utf-8")
                    refused = self._run_signoff_stdin(form + "\n")
                    self.assertEqual(refused.returncode, 1, refused.stderr)

    def test_message_path_stdin_refuses_other_quoting(self) -> None:
        """Refuse quoting that no Lefthook version writes, even around the right file."""
        message = self._reinit_git_dir("a b") / "MERGE_MSG"
        message.write_text(f"Subject\n\n{TRAILER}\n", encoding="utf-8")
        plain = str(message)
        split = "'" + plain.replace("a b", "a''\\ ''b") + "'"
        for form in (f'"{plain}"', f"''{plain}''", split, f"'{plain}", f"{plain}'", "'", "''"):
            with self.subTest(form=form):
                result = self._run_signoff_stdin(form + "\n")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("allow-list", result.stderr)

    def test_message_path_stdin_allow_list_refuses_other_signed_file(self) -> None:
        """Refuse a signed file elsewhere in the work tree as cannot decide."""
        elsewhere = self.root / "elsewhere.txt"
        elsewhere.write_text(f"Subject\n\n{TRAILER}\n", encoding="utf-8")
        for form in ("elsewhere.txt", str(elsewhere), f"'{elsewhere}'"):
            with self.subTest(form=form):
                result = self._run_signoff_stdin(form + "\n")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("cannot decide", result.stderr)
                self.assertIn("allow-list", result.stderr)


class DestinationTipsTest(GitFixture):
    """Judge introduced commits against the tips each push destination advertises."""

    def bare(self, name: str) -> str:
        """Create an empty bare repository under the fixture root and return its path."""
        path = self.root / "remotes" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "--bare", "-b", "main", str(path))
        return str(path)

    def test_set_url_keeps_tracking_refs_but_the_new_destination_decides(self) -> None:
        """Refuse an unsigned commit when the destination URL changed but tracking refs remain."""
        a = self.bare("a.git")
        b = self.bare("b.git")
        unsigned = self.commit("unsigned", signed=False)
        self.git("push", "-q", a, "main")
        self.git("remote", "add", "origin", a)
        self.git("fetch", "-q", "origin")
        self.assertEqual(self.git("rev-parse", "refs/remotes/origin/main"), unsigned)
        self.git("remote", "set-url", "origin", b)
        signed_sha = self.commit("signed tip")
        tips_b = signoff.destination_tips(b, str(self.root))
        self.assertEqual(tips_b, ())
        refused = signoff.check_commits(signed_sha, ZERO, str(self.root), tip_sets=[tips_b])
        self.assertIsNotNone(refused)
        self.assertIn(unsigned, refused)
        tips_a = signoff.destination_tips(a, str(self.root))
        self.assertEqual(tips_a, (unsigned,))
        self.assertIsNone(
            signoff.check_commits(signed_sha, ZERO, str(self.root), tip_sets=[tips_a])
        )

    def test_union_over_destinations(self) -> None:
        """Union introduced commits across multiple destination tip sets."""
        a = self.bare("a.git")
        b = self.bare("b.git")
        unsigned = self.commit("unsigned", signed=False)
        self.git("push", "-q", a, "main")
        signed_sha = self.commit("signed tip")
        tips_a = signoff.destination_tips(a, str(self.root))
        tips_b = signoff.destination_tips(b, str(self.root))
        refused = signoff.check_commits(signed_sha, ZERO, str(self.root), tip_sets=[tips_a, tips_b])
        self.assertIsNotNone(refused)
        self.assertIn(unsigned, refused)
        self.assertIsNone(
            signoff.check_commits(signed_sha, ZERO, str(self.root), tip_sets=[tips_a, tips_a])
        )

    def test_no_tip_set_means_only_the_head_limits(self) -> None:
        """With no destination listed, only the advertised head limits the introduced commits."""
        unsigned = self.commit("unsigned", signed=False)
        signed_sha = self.commit("signed tip")
        commits = signoff.introduced_commits(signed_sha, ZERO, str(self.root), tip_sets=())
        self.assertEqual(commits, [signed_sha, unsigned])
        commits_head = signoff.introduced_commits(signed_sha, unsigned, str(self.root), tip_sets=())
        self.assertEqual(commits_head, [signed_sha])
        self.assertEqual(
            signoff.introduced_commits(signed_sha, unsigned, str(self.root)), commits_head
        )

    def test_one_empty_destination_does_not_take_the_head(self) -> None:
        """Walk past the pushed head when the only listed destination advertises no refs."""
        unsigned = self.commit("unsigned", signed=False)
        signed_sha = self.commit("signed tip")
        self.assertEqual(
            signoff.introduced_commits(signed_sha, unsigned, str(self.root), tip_sets=((),)),
            [signed_sha, unsigned],
        )
        self.assertEqual(
            signoff.check_commits(signed_sha, unsigned, str(self.root), tip_sets=((),)),
            f"commit {unsigned}: no Signed-off-by trailer",
        )

    def advertised_unsigned_head(self) -> tuple[str, str, tuple[str, ...]]:
        """Return a signed child, the unsigned head destination A advertises, and A's tips."""
        a = self.bare("a.git")
        self.commit("older signed")
        unsigned = self.commit("unsigned head", signed=False)
        self.git("push", "-q", a, "main")
        child = self.commit("signed child")
        return child, unsigned, signoff.destination_tips(a, str(self.root))

    def test_advertised_head_limits_only_the_destination_holding_it(self) -> None:
        """Refuse the head of destination A when destination B lacks it."""
        child, unsigned, tips_a = self.advertised_unsigned_head()
        b = self.bare("b.git")
        self.git("push", "-q", b, f"{self.git('rev-parse', unsigned + '^')}:refs/heads/main")
        tips_b = signoff.destination_tips(b, str(self.root))
        self.assertNotIn(unsigned, tips_b)
        refused = signoff.check_commits(child, unsigned, str(self.root), tip_sets=[tips_a, tips_b])
        self.assertIsNotNone(refused)
        self.assertIn(unsigned, refused)

    def test_empty_destination_does_not_hold_the_advertised_head(self) -> None:
        """Refuse the head of destination A when destination B advertises no refs."""
        child, unsigned, tips_a = self.advertised_unsigned_head()
        tips_b = signoff.destination_tips(self.bare("b.git"), str(self.root))
        self.assertEqual(tips_b, ())
        refused = signoff.check_commits(child, unsigned, str(self.root), tip_sets=[tips_a, tips_b])
        self.assertIsNotNone(refused)
        self.assertIn(unsigned, refused)

    def test_advertised_head_still_limits_its_own_and_the_default_walk(self) -> None:
        """Pass a single destination holding the head and the default walk with a head."""
        child, unsigned, tips_a = self.advertised_unsigned_head()
        self.assertIsNone(signoff.check_commits(child, unsigned, str(self.root), tip_sets=[tips_a]))
        self.assertIsNone(signoff.check_commits(child, unsigned, str(self.root)))

    def test_destination_count_cap_and_boundary(self) -> None:
        """Enforce the destination count cap and verify the boundary passes."""
        cap = signoff.MAX_REMOTES
        pushed = self.commit()
        with unittest.mock.patch.object(
            signoff, "_rev_list_introduced", return_value=[]
        ) as mock_rev:
            result = signoff.introduced_commits(pushed, ZERO, str(self.root), tip_sets=[()] * cap)
            self.assertEqual(result, [])
            self.assertEqual(mock_rev.call_count, cap)
            mock_rev.reset_mock()
            with self.assertRaisesRegex(ValueError, f"more than {cap} destinations"):
                signoff.introduced_commits(pushed, ZERO, str(self.root), tip_sets=[()] * (cap + 1))
            self.assertEqual(mock_rev.call_count, 0)

    def test_destination_tips_branches_tags_peeled_and_deduplicated(self) -> None:
        """Return branch and tag tips with peeled tag lines deduplicated."""
        a = self.bare("a.git")
        sha = self.commit()
        self.git("tag", "v1")
        self.git("tag", "-a", "v2", "-m", "annotated")
        self.git("push", "-q", a, "main", "v1", "v2")
        tag_obj = self.git("rev-parse", "v2")
        self.assertEqual(signoff.destination_tips(a, str(self.root)), (sha, tag_obj))

    def test_destination_tips_empty_missing_and_option_url(self) -> None:
        """Handle empty repositories, missing paths, and option-like URLs."""
        a = self.bare("a.git")
        self.assertEqual(signoff.destination_tips(a, str(self.root)), ())
        with self.subTest(label="missing path"), self.assertRaises(ValueError):
            signoff.destination_tips(str(self.root / "remotes" / "nope.git"), str(self.root))
        with self.subTest(label="option url"), self.assertRaises(ValueError):
            signoff.destination_tips("-x", str(self.root))

    def test_destination_tips_line_cap_and_allow_list(self) -> None:
        """Enforce the line cap and reject lines outside the allow-list."""
        url = "https://example.invalid/x.git"
        sha = "a" * 40
        lines = [f"{sha}\trefs/heads/b{index}" for index in range(signoff.MAX_TIPS)]
        with unittest.mock.patch.object(
            signoff, "_run_git", side_effect=[url + "\n", "\n".join(lines) + "\n"]
        ):
            self.assertEqual(signoff.destination_tips(url), (sha,))
        overflow = lines + [f"{sha}\trefs/heads/b{signoff.MAX_TIPS}"]
        with (
            unittest.mock.patch.object(
                signoff, "_run_git", side_effect=[url + "\n", "\n".join(overflow) + "\n"]
            ),
            self.assertRaisesRegex(ValueError, f"more than {signoff.MAX_TIPS} destination refs"),
        ):
            signoff.destination_tips(url)
        tag_sha = "b" * 64
        with unittest.mock.patch.object(
            signoff, "_run_git", side_effect=[url + "\n", f"{tag_sha}\trefs/tags/v1\n"]
        ):
            self.assertEqual(signoff.destination_tips(url), (tag_sha,))
        bad_lines = [
            f"{sha}\tHEAD",
            f"{sha}\trefs/pull/1/head",
            f"{'A' * 40}\trefs/heads/x",
            f"{'a' * 39}\trefs/heads/x",
            f"{sha} refs/heads/x",
            f"{sha}\trefs/heads/x y",
            f"{sha}\trefs/heads/x\x7fy",
        ]
        for line in bad_lines:
            with (
                self.subTest(line=line),
                unittest.mock.patch.object(
                    signoff, "_run_git", side_effect=[url + "\n", line + "\n"]
                ),
                self.assertRaisesRegex(ValueError, "unexpected ls-remote output line"),
            ):
                signoff.destination_tips(url)

    def test_destination_tips_disables_prompts_and_ends_options(self) -> None:
        """Verify ls-remote uses --end-of-options and disables terminal prompts."""
        url = "https://example.invalid/x.git"
        with unittest.mock.patch.object(
            signoff, "_run_git", side_effect=[url + "\n", ""]
        ) as mock_run:
            self.assertEqual(signoff.destination_tips(url), ())
        self.assertEqual(mock_run.call_count, 2)
        get_url_args = mock_run.call_args_list[0][0][0]
        self.assertEqual(get_url_args, ["ls-remote", "--get-url", "--end-of-options", url])
        list_args = mock_run.call_args_list[1][0][0]
        self.assertEqual(list_args, ["ls-remote", "--heads", "--tags", "--end-of-options", url])
        for call in mock_run.call_args_list:
            self.assertEqual(call[1]["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_destination_tips_accepts_nobreak_space_in_ref(self) -> None:
        """Accept a ref name containing U+00A0 (NO-BREAK SPACE)."""
        url = "https://example.invalid/x.git"
        sha = "c" * 40
        line = f"{sha}\trefs/heads/a\u00a0b"
        with unittest.mock.patch.object(signoff, "_run_git", side_effect=[url + "\n", line + "\n"]):
            self.assertEqual(signoff.destination_tips(url), (sha,))

    def test_destination_tips_refuses_insteadof_rewrite(self) -> None:
        """Refuse when insteadOf rewrites the destination URL to a different path."""
        a = self.bare("a.git")
        b = self.bare("b.git")
        self.git("config", f"url.{b}.insteadOf", a)
        with self.assertRaisesRegex(ValueError, "insteadOf"):
            signoff.destination_tips(a, str(self.root))
        self.assertEqual(signoff.destination_tips(b, str(self.root)), ())

    def test_destination_tips_refuses_when_get_url_differs(self) -> None:
        """Raise ValueError when --get-url output differs from the given URL."""
        url = "https://example.invalid/x.git"
        rewritten = "https://example.invalid/y.git"
        with (
            unittest.mock.patch.object(
                signoff, "_run_git", side_effect=[rewritten + "\n"]
            ) as mock_run,
            self.assertRaisesRegex(ValueError, "insteadOf"),
        ):
            signoff.destination_tips(url)
        self.assertEqual(mock_run.call_count, 1)

    def test_insteadof_refusal_withholds_urls(self) -> None:
        """Refuse an insteadOf rewrite before the tip lookup without printing either URL."""
        url = "https://user:token-a1@example.invalid/x.git"
        rewritten = "https://user:token-b2@example.invalid/y.git"
        with (
            unittest.mock.patch.object(
                signoff, "_run_git", side_effect=[rewritten + "\n"]
            ) as mock_run,
            self.assertRaisesRegex(ValueError, "insteadOf") as raised,
        ):
            signoff.destination_tips(url)
        self.assertEqual(mock_run.call_count, 1)
        for secret in ("token-a1", "token-b2", "example.invalid", "x.git", "y.git"):
            self.assertNotIn(secret, str(raised.exception))

    def test_remote_tracking_ref_never_limits_history(self) -> None:
        """Remote-tracking refs never limit history even when a configured remote exists."""
        unsigned = self.commit("stale unsigned", signed=False)
        self.git("update-ref", "refs/remotes/gone/main", unsigned)
        self.git("remote", "add", "origin", "https://example.invalid/origin.git")
        self.git("update-ref", "refs/remotes/origin/main", unsigned)
        signed_sha = self.commit("signed tip", signed=True)
        refused = signoff.check_commits(signed_sha, ZERO, str(self.root))
        self.assertIsNotNone(refused)
        self.assertIn(unsigned, refused)


class FakeClock:
    """A settable clock standing in for time.monotonic."""

    def __init__(self) -> None:
        """Start at zero seconds."""
        self.now = 0.0

    def __call__(self) -> float:
        """Return the current fake time."""
        return self.now


class _PositionTrackingBytesIO(io.BytesIO):
    """A BytesIO that records the read position before closing."""

    def __init__(self, buf: bytes = b"") -> None:
        """Initialize with the given buffer and set position to None."""
        super().__init__(buf)
        self.position_before_close: int | None = None

    def close(self) -> None:
        """Store the current position on first close; ignore subsequent closes."""
        if self.closed:
            return
        self.position_before_close = self.tell()
        super().close()


class _BlockingStream:
    """A stdout stand-in whose read1 blocks until the fake process is killed."""

    def __init__(self) -> None:
        """Create the release event; the stream starts open."""
        self.released = threading.Event()
        self.closed = False

    def read1(self, size: int) -> bytes:
        """Wait for the release, at most 5 seconds, then report end of stream."""
        self.released.wait(timeout=5)
        return b""

    def close(self) -> None:
        """Mark the stream closed."""
        self.closed = True


class FakeLogProcess:
    """A fake Popen that serves pre-baked log output and records kill and wait calls."""

    def __init__(
        self,
        raw: bytes,
        returncode: int = 0,
        *,
        stdout: _PositionTrackingBytesIO | _BlockingStream | None = None,
        timeout_waits: int = 0,
    ) -> None:
        """Store the raw output, return code, and optional stdout and timeout behaviour."""
        self.stdout = stdout if stdout is not None else _PositionTrackingBytesIO(raw)
        self.status = returncode
        self.returncode: int | None = None
        self.killed = False
        self.waits: list[float | None] = []
        self._timeout_waits = timeout_waits

    def kill(self) -> None:
        """Mark the process as killed."""
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        """Record the timeout, optionally raise, set returncode, and return status."""
        self.waits.append(timeout)
        if self._timeout_waits > 0:
            self._timeout_waits -= 1
            raise subprocess.TimeoutExpired(cmd="git", timeout=timeout)
        self.returncode = self.status
        return self.status


class BlockingLogProcess(FakeLogProcess):
    """A fake log process whose stdout blocks until kill releases it."""

    def __init__(self) -> None:
        """Serve a blocking stdout and no exit status."""
        super().__init__(b"", stdout=_BlockingStream())

    def kill(self) -> None:
        """Mark the process killed and release its stdout."""
        super().kill()
        self.stdout.released.set()


def empty_run(clock: FakeClock | None = None, step: float = 0.0) -> unittest.mock.Mock:
    """Stub subprocess.run: empty Git output, advancing the clock by step seconds per call."""

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
        """Serve one empty Git answer."""
        if clock is not None:
            clock.now += step
        return subprocess.CompletedProcess([], 0, stdout="", stderr="")

    return unittest.mock.Mock(side_effect=run)


def local_commit_run(clock: FakeClock | None = None, step: float = 0.0) -> unittest.mock.Mock:
    """Stub subprocess.run: rev-parse answers a local commit, other Git calls print nothing."""

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
        """Serve a local-commit answer for rev-parse and empty output otherwise."""
        if clock is not None:
            clock.now += step
        argv = args[0] if args else []
        if "rev-parse" in argv:
            return subprocess.CompletedProcess([], 0, stdout="a" * 40 + "\n", stderr="")
        return subprocess.CompletedProcess([], 0, stdout="", stderr="")

    return unittest.mock.Mock(side_effect=run)


class SignoffDeadlineTest(unittest.TestCase):
    """Run the sign-off Git calls under one total deadline."""

    def test_per_call_timeout_is_the_time_left_capped(self) -> None:
        """Give each call the time left on the deadline, never more than GIT_TIMEOUT."""
        for used, expected in ((115, 5), (30, 10)):
            with self.subTest(used=used):
                clock = FakeClock()
                run = empty_run()
                with (
                    unittest.mock.patch("scripts.signoff.subprocess.run", run),
                    signoff.deadline_scope(clock=clock),
                ):
                    clock.now = used
                    signoff.git(["remote"])
                self.assertEqual(run.call_args.kwargs["timeout"], expected)

    def test_boundary_just_before_the_deadline_still_runs(self) -> None:
        """Make the call with the half second left at 119.5 s used."""
        clock = FakeClock()
        run = empty_run()
        with (
            unittest.mock.patch("scripts.signoff.subprocess.run", run),
            signoff.deadline_scope(clock=clock),
        ):
            clock.now = 119.5
            try:
                signoff.git(["remote"])
            except ValueError as exc:
                self.fail(f"call refused with half a second left: {exc}")
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["timeout"], 0.5)

    def test_passed_deadline_makes_no_call(self) -> None:
        """Refuse before the next Git call at 120 s and 121 s used."""
        for used in (120, 121):
            with self.subTest(used=used):
                clock = FakeClock()
                run = local_commit_run()
                with (
                    unittest.mock.patch("scripts.signoff.subprocess.run", run),
                    signoff.deadline_scope(clock=clock),
                ):
                    clock.now = used
                    with self.assertRaises(ValueError) as caught:
                        signoff.check_commits("a" * 40, ZERO)
                self.assertIn("sign-off check deadline of 120 s passed", str(caught.exception))
                run.assert_not_called()

    def test_one_deadline_spans_every_call_of_a_check(self) -> None:
        """Refuse the third Git call once two calls used the whole deadline."""
        clock = FakeClock()
        run = local_commit_run(clock, 60)
        with (
            unittest.mock.patch("scripts.signoff.subprocess.run", run),
            signoff.deadline_scope(clock=clock),
            self.assertRaisesRegex(ValueError, "sign-off check deadline of 120 s passed"),
        ):
            signoff.check_commits("a" * 40, ZERO, tip_sets=[(), ()])
        self.assertEqual(run.call_count, 2)

    def test_default_keeps_the_fixed_timeout_on_every_call(self) -> None:
        """Pass GIT_TIMEOUT to every call of a check that runs without a deadline."""
        run = local_commit_run()
        with unittest.mock.patch("scripts.signoff.subprocess.run", run):
            signoff.check_commits("a" * 40, ZERO, tip_sets=[(), ()])
        timeouts = [call.kwargs["timeout"] for call in run.call_args_list]
        self.assertEqual(timeouts, [signoff.GIT_TIMEOUT] * 4)

    def test_deadline_ends_with_its_scope(self) -> None:
        """Return to GIT_TIMEOUT for calls made after the scope ended."""
        clock = FakeClock()
        run = empty_run()
        with unittest.mock.patch("scripts.signoff.subprocess.run", run):
            with signoff.deadline_scope(clock=clock):
                clock.now = 115
            clock.now = 200
            signoff.git(["remote"])
        self.assertEqual(run.call_args.kwargs["timeout"], signoff.GIT_TIMEOUT)

    def test_nested_deadline_scope_keeps_outer_deadline(self) -> None:
        """Keep the outer clock, start and limit when entering a nested deadline_scope."""
        clock = FakeClock()
        with signoff.deadline_scope(limit=5, clock=clock):
            clock.now = 4.0
            with signoff.deadline_scope():
                self.assertLessEqual(signoff.call_timeout(), 1.0)
            self.assertLessEqual(signoff.call_timeout(), 1.0)


if __name__ == "__main__":
    unittest.main()
