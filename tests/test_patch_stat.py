# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Tests for scripts/patch_stat.py against patches written by Git itself."""

from __future__ import annotations

import os
import re
import tempfile
import unittest.mock
from pathlib import Path

from scripts import patch_stat, series
from tests.helpers import run_git

LONG = "libavfilter/a_rather_long_directory_name/another_long_one/source_file_with_a_name.c"
FORMAT = (*series.FORMAT_PATCH, "-1")


def numbered(count: int, prefix: str = "line") -> str:
    """Return a file of count different lines."""
    return "".join(f"{prefix} {n}\n" for n in range(count))


class GitCase(unittest.TestCase):
    """A repository whose commits become patches."""

    def setUp(self) -> None:
        """Start an empty repository."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tree = Path(scratch.name)
        run_git(self.tree, "init", "-q")

    def patch(self, files: dict[str, str | None]) -> str:
        """Commit the files (None deletes one) and return the patch Git writes."""
        for name, text in files.items():
            path = self.tree / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if text is None:
                path.unlink()
            else:
                path.write_text(text, encoding="utf-8")
        run_git(self.tree, "add", "-A")
        run_git(self.tree, "commit", "-q", "-m", "change")
        output = self.tree.parent / f"{self.tree.name}.patch"
        self.addCleanup(output.unlink, missing_ok=True)
        run_git(self.tree, *FORMAT, f"--output={output}")
        return output.read_bytes().decode()


class SummaryTest(GitCase):
    """The computed summary equals the one Git writes."""

    def assert_same(self, files: dict[str, str | None]) -> str:
        """Commit the files and require a clean check of the patch."""
        text = self.patch(files)
        self.assertIsNone(patch_stat.summary_error(text), text[:2000])
        return text

    def test_new_changed_and_deleted_files(self) -> None:
        """Mode lines, one-line hunks and a missing final newline agree with Git."""
        self.assert_same({"a.c": numbered(9), "one": "x\n", "gone.c": numbered(3, "other")})
        self.assert_same(
            {"a.c": numbered(9).replace("line 4", "new 4"), "one": "y", "gone.c": None}
        )
        self.assert_same({"one": "z"})

    def test_mode_change_agrees_with_git(self) -> None:
        """A mode change passes with and without changed lines; a stale one does not."""
        self.assert_same({"run.sh": "a\n", "b.c": "b\n"})
        (self.tree / "run.sh").chmod(0o755)
        text = self.assert_same({"run.sh": "c\n", "b.c": "d\n"})
        line = "\n mode change 100644 => 100755 run.sh"
        self.assertEqual(text.count(line), 1)
        self.assertIn("has 3 lines", patch_stat.summary_error(text.replace(line, "")) or "")
        (self.tree / "run.sh").chmod(0o644)
        self.assertIn(" run.sh | 0\n", self.assert_same({}))

    def test_type_change_agrees_with_git(self) -> None:
        """Git writes two sections for a file that becomes a link, but one summary line."""
        self.assert_same({"a": "target\n", "b": "x\n"})
        (self.tree / "a").unlink()
        (self.tree / "a").symlink_to("target")
        text = self.assert_same({"b": "y\n"})
        self.assertEqual(text.count("\ndiff --git a/a b/a\n"), 2)
        self.assertIn("\n mode change 100644 => 120000 a\n", text)

    def test_lines_outside_the_hunk_counts_are_refused(self) -> None:
        """A changed line after the counted end cannot pass unread, though Git skips it."""
        self.patch({"a.c": numbered(9), "b.c": "x\n"})
        text = self.patch({"a.c": numbered(9).replace("line 4", "new 4"), "b.c": "y\n"})
        section = "\ndiff --git a/b.c b/b.c\n"
        self.assertEqual(text.count(section), 1)
        for extra in ("+more", "-less", "-- "):
            for planted in (text.replace(section, f"\n{extra}{section}"), f"{text}{extra}\n"):
                with self.subTest(extra=extra, at_end=planted.startswith(text)):
                    error = patch_stat.summary_error(planted)
                    self.assertEqual(error, f"3 '{extra[0]}' lines, but the hunk headers cover 2")

    def test_corrupt_patches_are_refused(self) -> None:
        """A patch Git cannot read fails, also with a correct summary."""
        self.patch({"a.c": numbered(9)})
        text = self.patch({"a.c": numbered(9).replace("line 4", "new 4")})
        header = "@@ -2,7 +2,7 @@"
        for old, new in (
            (header, "@@ -2,8 +2,8 @@"),
            ("\n line 7\n", "\n"),
            ("\n line 5\n", "\nline 5\n"),
            ("\n line 5\n", "\n\\x\n line 5\n"),
            ("\n line 7\n", "\n line 7\n\n@@ -20 +20 @@\n-a\n+b\n"),
            ("\n--- a/a.c\n", "\njunk\n--- a/a.c\n"),
            ("\n--- a/a.c\n", "\n\n--- a/a.c\n"),
            (
                "\ndiff --git a/a.c b/a.c\n",
                "\ndiff --git a/b.c b/b.c\nindex 1234567..2345678 100644\ndiff --git a/a.c b/a.c\n",
            ),
        ):
            with self.subTest(new=new):
                self.assertEqual(text.count(old), 1)
                error = patch_stat.summary_error(text.replace(old, new))
                self.assertIn("git apply cannot read the patch", error or "")
        error = patch_stat.summary_error(text.replace("+++ b/a.c", "+++ b/z.c"))
        self.assertIn("the hunks give 'z.c | 2 +-'", error or "")

    def test_repeated_section_header_is_refused(self) -> None:
        """A header without a section fails, also with a Git that skips it."""
        text = self.patch({"a.c": "x\n"})
        header = "diff --git a/a.c b/a.c\n"
        self.assertEqual(text.count(header), 1)
        planted = text.replace(header, header * 2)
        self.assertIsNotNone(patch_stat.summary_error(planted))
        with unittest.mock.patch.object(
            patch_stat, "git_listing", return_value=patch_stat.git_listing(text)
        ):
            self.assertIsNone(patch_stat.summary_error(text))
            error = patch_stat.summary_error(planted)
        self.assertEqual(error, "2 'diff --git' lines, but Git reads 1 sections")

    def test_missing_git_is_an_error_text(self) -> None:
        """Without Git the check reports an error instead of a traceback."""
        text = self.patch({"a.c": "x\n"})
        with unittest.mock.patch.dict(os.environ, {"PATH": str(self.tree)}):
            self.assertIn("git", patch_stat.summary_error(text) or "")

    def test_line_added_by_hand_needs_a_new_hunk_header(self) -> None:
        """A changed hunk with a corrected summary fails until its header counts fit, as in Git."""
        self.patch({"a.c": numbered(9)})
        text = self.patch({"a.c": numbered(9).replace("line 4", "new 4")})
        header = "@@ -2,7 +2,7 @@"
        self.assertEqual(text.count(header), 1)
        one = "1 insertion(+), 1 deletion(-)"
        for edited, graph, total, fitting, reason in (
            ("+new 4\n+more\n", "3 ++-", "2 insertions(+), 1 deletion(-)", "7 +2,8", "corrupt"),
            ("+new 4\n-less\n", "3 +--", "1 insertion(+), 2 deletions(-)", "8 +2,7", "corrupt"),
            ("", "1 -", "1 deletion(-)", "7 +2,6", "corrupt"),
        ):
            with self.subTest(edited=edited):
                planted = text.replace("+new 4\n", edited)
                planted = planted.replace("2 +-", graph).replace(one, total)
                self.assertIn(reason, patch_stat.summary_error(planted) or "")
                self.assertIsNone(
                    patch_stat.summary_error(planted.replace(header, f"@@ -2,{fitting} @@"))
                )

    def test_graph_is_scaled_like_git(self) -> None:
        """Every mix of small and large changes gives the graph Git draws."""
        for added, deleted in ((1, 400), (400, 1), (57, 0), (58, 3), (300, 299), (0, 90)):
            with self.subTest(added=added, deleted=deleted):
                self.assert_same({"big.c": numbered(deleted, "old"), "small.c": "a\n"})
                self.assert_same({"big.c": numbered(added, "new"), "small.c": "b\n"})
                self.assert_same({"big.c": None, "small.c": None})

    def test_long_name_is_shortened_like_git(self) -> None:
        """A path wider than the line loses its start at a slash, or anywhere."""
        text = self.assert_same({LONG: numbered(80), "short.c": "a\n"})
        self.assertIn(" ...", text)
        self.assert_same({"n" * 90: numbered(80)})

    def test_wrong_lines_are_named(self) -> None:
        """A stale graph, count, total or missing mode line is refused."""
        text = self.patch({"a.c": numbered(4), "b.c": numbered(2)})
        for have, planted, reason in (
            (" a.c | 4 ++++", " a.c | 4 +++", "'a.c | 4 +++', the hunks give 'a.c | 4 ++++'"),
            (" b.c | 2 ++", " b.c | 3 ++", "the hunks give 'b.c | 2 ++'"),
            ("6 insertions", "7 insertions", "the hunks give '2 files changed, 6"),
            ("\n create mode 100644 b.c", "", "has 4 lines, the hunks give 5"),
        ):
            with self.subTest(planted=planted):
                self.assertEqual(text.count(have), 1)
                error = patch_stat.summary_error(text.replace(have, planted))
                self.assertIn(reason, error or "")

    def test_no_summary_and_other_forms_are_refused(self) -> None:
        """A patch without a summary, with a rename, a binary or a quoted name cannot pass."""
        self.patch({"a.c": numbered(30), "0.c": "x\n"})
        text = self.patch({"a.c": None, "b.c": numbered(30), "0.c": "y\n"})
        self.assertIn("form: rename a.c => b.c (100%)", patch_stat.summary_error(text) or "")
        text = self.patch({"c.bin": "\0\0"})
        self.assertIn("form: -\t-\tc.bin", patch_stat.summary_error(text) or "")
        text = self.patch({"\u00fc.c": "x\n"})
        self.assertIn('form: 1\t0\t"', patch_stat.summary_error(text) or "")
        self.assertIn("no file summary", patch_stat.summary_error("no patch") or "")


class SeriesCheckTest(unittest.TestCase):
    """The check of the series, which the push gate and CI run, uses it."""

    def test_carriage_return_inside_a_line_passes(self) -> None:
        """A lone CR does not end a line, and a CRLF checkout reads like an LF one."""
        source = sorted((series.ROOT / "patches").glob("*.patch"))[0]
        text = source.read_text(encoding="utf-8")
        line = next(line for line in text.split("\n") if re.match(r"\+\w|\+ +\w", line))
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / source.name
            for content in (
                text.replace(line, f"{line[:2]}\r{line[2:]}", 1),
                text.replace("\n", "\r\n"),
            ):
                path.write_bytes(content.encode())
                findings = series.Findings()
                series.check_patch_form(path, findings)
                self.assertEqual(findings.errors, [])

    def test_stale_summary_fails_the_series_check(self) -> None:
        """A wrong file name in the summary of a real patch is a finding."""
        source = sorted((series.ROOT / "patches").glob("*.patch"))[0]
        text = source.read_text(encoding="utf-8")
        planted = text.replace("\n---\n ", "\n---\n x", 1)
        self.assertNotEqual(planted, text)
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / source.name
            for content, count in ((text, 0), (planted, 1)):
                path.write_text(content, encoding="utf-8")
                findings = series.Findings()
                series.check_patch_form(path, findings)
                self.assertEqual(len(findings.errors), count, findings.errors)
        self.assertIn("the hunks give", findings.errors[0])


if __name__ == "__main__":
    unittest.main()
