# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Exercise the diff-aware patch and upstream-range comment-block gate in fixtures."""

from __future__ import annotations

import subprocess  # nosec B404 - fixed Git and Python commands in disposable fixtures.
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import isolated_git_environment

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "comment_blocks.py"

RED_24970_LINES = (
    "    /* Unequal queue family indices define a queue family ownership transfer,",
    "     * and an exclusive image can only be transferred to a queue family that",
    "     * exists (or to the external or foreign one), never to",
    "     * VK_QUEUE_FAMILY_IGNORED (VUID-VkImageMemoryBarrier2-image-09118).",
    "     * Frames on a device with a single queue family are tracked as owned by",
    "     * that family, so a caller that asks for no particular family keeps the",
    "     * current owner: equal indices mean no transfer. */",
)
GREEN_24970_LINES = (
    "    /* An exclusive image cannot be released to VK_QUEUE_FAMILY_IGNORED",
    "     * (VUID-VkImageMemoryBarrier2-image-09118): keep the current owner. */",
)
CODE_24970_LINE = "    if (new_qf == VK_QUEUE_FAMILY_IGNORED &&"


def _git(root: Path, *args: str) -> str:
    """Run bounded Git commands with fixture-only author, hook, and signing settings."""
    result = subprocess.run(  # nosec B603 B607 - fixed Git executable and fixture arguments.
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        env=isolated_git_environment(),
    )
    return result.stdout.strip()


def _format_patch(
    file_path: str,
    added_lines: tuple[str, ...] | list[str],
    *,
    start_line: int = 200,
    new_file: bool = False,
) -> str:
    """Build a minimal git format-patch document with accurate hunk line counts."""
    header = [
        "From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001",
        "From: Fixture <fixture@invalid>",
        "Date: Mon, 1 Jan 2026 00:00:00 +0000",
        "Subject: [PATCH] vulkan: adjust queue family handling",
        "",
        "Update queue family transfer handling.",
        "---",
        f" {file_path} | {len(added_lines)} +",
        "",
        f"diff --git a/{file_path} b/{file_path}",
    ]
    if new_file:
        hunk = [
            "new file mode 100644",
            "--- /dev/null",
            f"+++ b/{file_path}",
            f"@@ -0,0 +1,{len(added_lines)} @@",
            *(f"+{line}" for line in added_lines),
        ]
    else:
        new_count = 2 + len(added_lines)
        hunk = [
            f"--- a/{file_path}",
            f"+++ b/{file_path}",
            f"@@ -{start_line},2 +{start_line},{new_count} @@ static int transfer_image(void)",
            " int before = 0;",
            *(f"+{line}" for line in added_lines),
            " return before;",
        ]
    return "\n".join([*header, *hunk, "-- ", "2.47.0", ""])


def _noisy_non_hunk_patch(noise: tuple[str, ...]) -> str:
    """Build a patch placing comment-like lines in commit message, diffstat, and signature."""
    return "\n".join(
        [
            "From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001",
            "From: Fixture <fixture@invalid>",
            "Date: Mon, 1 Jan 2026 00:00:00 +0000",
            "Subject: [PATCH] vulkan: non-hunk noise check",
            "",
            *noise,
            "---",
            " libavutil/vulkan.c | 1 +",
            *noise,
            "",
            "diff --git a/libavutil/vulkan.c b/libavutil/vulkan.c",
            "--- a/libavutil/vulkan.c",
            "+++ b/libavutil/vulkan.c",
            "@@ -200,2 +200,3 @@ static int transfer_image(void)",
            " int before = 0;",
            f"+{CODE_24970_LINE}",
            " return before;",
            "-- ",
            "2.47.0",
            *noise,
            "",
        ]
    )


def _block_lines(count: int, *, doxygen: bool = False) -> list[str]:
    """Build a multi-line C comment of count lines with plain or doxygen opening."""
    opener = "/**" if doxygen else "/*"
    if count == 1:
        return [f"    {opener} single line */"]
    middle = [f"     * body line {index}" for index in range(2, count)]
    return [f"    {opener} opening line", *middle, "     * closing line */"]


class CommentBlocksTest(unittest.TestCase):
    """Verify comment-block counting, exemptions, grandfathering, and range checks."""

    def setUp(self) -> None:
        """Create a committed fixture repository containing one clean base patch."""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.patches = self.root / "patches"
        self.patches.mkdir()
        _git(self.root, "init", "-q")
        base_patch = self.patches / "0001-base.patch"
        base_sidecar = self.patches / "0001-base.toml"
        base_patch.write_text(
            _format_patch("libavutil/mem.c", ["    int ok = 1;"]), encoding="utf-8"
        )
        base_sidecar.write_text('status = "unsubmitted"\n', encoding="utf-8")
        _git(self.root, "add", "patches/0001-base.patch", "patches/0001-base.toml")
        _git(self.root, "commit", "-qm", "base")

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run scripts/comment_blocks.py with cwd at the fixture repository."""
        return subprocess.run(  # nosec B603 - fixed Python executable and local script path.
            [sys.executable, str(SCRIPT), *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env=isolated_git_environment(),
        )

    def stage_patch(
        self,
        stem: str,
        patch_text: str,
        *,
        status: str | None = "unsubmitted",
    ) -> str:
        """Write a patch and optional sidecar in patches/ and stage them with git add."""
        rel_patch = f"patches/{stem}.patch"
        (self.root / rel_patch).write_text(patch_text, encoding="utf-8")
        paths = [rel_patch]
        sidecar = self.root / f"patches/{stem}.toml"
        if status is None:
            sidecar.unlink(missing_ok=True)
        else:
            sidecar.write_text(f'status = "{status}"\n', encoding="utf-8")
            paths.append(f"patches/{stem}.toml")
        _git(self.root, "add", *paths)
        return rel_patch

    def test_planted_red_24970_comment_fails(self) -> None:
        """The 7-line upstream review 24970 comment fails with path, line, and cap 3."""
        patch_text = _format_patch(
            "libavutil/vulkan.c", [*RED_24970_LINES, CODE_24970_LINE], start_line=200
        )
        rel_patch = self.stage_patch("0002-vulkan-qf", patch_text)
        result = self.run_cli("patches", "--base", "HEAD")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(
            f"{rel_patch}: libavutil/vulkan.c:201: plain comment block of 7 lines exceeds 3",
            result.stdout,
        )

    def test_planted_green_24970_comment_passes(self) -> None:
        """The 2-line upstream review 24970 comment passes cleanly."""
        patch_text = _format_patch(
            "libavutil/vulkan.c", [*GREEN_24970_LINES, CODE_24970_LINE], start_line=200
        )
        self.stage_patch("0002-vulkan-qf", patch_text)
        result = self.run_cli("patches", "--base", "HEAD")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_plain_boundary_three_passes_and_four_fails(self) -> None:
        """Plain comment blocks of 3 lines pass while 4 lines fail against cap 3."""
        three = _format_patch("libavutil/vulkan.c", [*_block_lines(3), CODE_24970_LINE])
        self.stage_patch("0002-plain", three)
        self.assertEqual(self.run_cli("patches", "--base", "HEAD").returncode, 0)
        four = _format_patch("libavutil/vulkan.c", [*_block_lines(4), CODE_24970_LINE])
        self.stage_patch("0002-plain", four)
        result = self.run_cli("patches", "--base", "HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertIn("plain comment block of 4 lines exceeds 3", result.stdout)

    def test_doxygen_boundary_six_passes_and_seven_fails(self) -> None:
        """Doxygen comment blocks of 6 lines pass while 7 lines fail against cap 6."""
        six = _format_patch("libavutil/vulkan.h", [*_block_lines(6, doxygen=True), "int f(void);"])
        self.stage_patch("0002-dox", six)
        self.assertEqual(self.run_cli("patches", "--base", "HEAD").returncode, 0)
        seven = _format_patch(
            "libavutil/vulkan.h", [*_block_lines(7, doxygen=True), "int f(void);"]
        )
        self.stage_patch("0002-dox", seven)
        result = self.run_cli("patches", "--base", "HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertIn("doxygen comment block of 7 lines exceeds 6", result.stdout)

    def test_four_line_slash_slash_run_fails(self) -> None:
        """Four consecutive // comment lines fail as a 4-line plain comment block."""
        lines = [f"    // line {index}" for index in range(1, 5)] + [CODE_24970_LINE]
        self.stage_patch("0002-slashes", _format_patch("libavutil/vulkan.c", lines))
        result = self.run_cli("patches", "--base", "HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertIn("plain comment block of 4 lines exceeds 3", result.stdout)

    def test_trailing_comment_after_code_splits_two_line_blocks(self) -> None:
        """A code line carrying a trailing comment splits adjacent 2-line blocks."""
        lines = [
            *_block_lines(2),
            "    int keep = 1; /* trailing comment on code line */",
            *_block_lines(2),
        ]
        self.stage_patch("0002-split", _format_patch("libavutil/vulkan.c", lines))
        result = self.run_cli("patches", "--base", "HEAD")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_exemptions_allow_line_one_and_spdx_headers(self) -> None:
        """A 17-line header at line 1 and a 5-line SPDX block both pass."""
        new_file_lines = [*_block_lines(17), "int added_symbol(void);"]
        self.stage_patch(
            "0002-newfile", _format_patch("libavutil/new_unit.c", new_file_lines, new_file=True)
        )
        self.assertEqual(self.run_cli("patches", "--base", "HEAD").returncode, 0)
        spdx_lines = [
            "    /*",
            "     * Copyright (c) 2026 Example",
            # REUSE-IgnoreStart
            "     * SPDX-License-Identifier: LGPL-2.1-or-later",
            # REUSE-IgnoreEnd
            "     * Permission granted.",
            "     */",
            "    int x = 0;",
        ]
        self.stage_patch(
            "0002-newfile", _format_patch("libavutil/vulkan.c", spdx_lines, start_line=40)
        )
        self.assertEqual(self.run_cli("patches", "--base", "HEAD").returncode, 0)

    def test_skipped_statuses_and_missing_sidecar_fail_closed(self) -> None:
        """Merged and rejected patches skip with a line while missing sidecars run."""
        patch_text = _format_patch("libavutil/vulkan.c", [*RED_24970_LINES, CODE_24970_LINE])
        for status in ("merged", "rejected"):
            rel_patch = self.stage_patch("0002-skip", patch_text, status=status)
            result = self.run_cli("patches", "--base", "HEAD")
            self.assertEqual(result.returncode, 0)
            self.assertIn(f"skip {rel_patch}: status {status}", result.stdout)
        self.stage_patch("0002-nosidecar", patch_text, status=None)
        self.assertEqual(self.run_cli("patches", "--base", "HEAD").returncode, 1)

    def test_grandfathering_allows_rename_and_shift_until_edited(self) -> None:
        """Renaming and shifting a committed 7-line patch passes until a word changes."""
        initial = _format_patch(
            "libavutil/vulkan.c", [*RED_24970_LINES, CODE_24970_LINE], start_line=100
        )
        self.stage_patch("0002-grand", initial)
        _git(self.root, "commit", "-qm", "commit existing long comment")
        _git(self.root, "mv", "patches/0002-grand.patch", "patches/0005-grand.patch")
        _git(self.root, "mv", "patches/0002-grand.toml", "patches/0005-grand.toml")
        shifted = _format_patch(
            "libavutil/vulkan.c", [*RED_24970_LINES, CODE_24970_LINE], start_line=340
        )
        (self.root / "patches/0005-grand.patch").write_text(shifted, encoding="utf-8")
        self.assertEqual(self.run_cli("patches", "--base", "HEAD").returncode, 0)
        edited_lines = (RED_24970_LINES[0].replace("Unequal", "Distinct"), *RED_24970_LINES[1:])
        edited = _format_patch(
            "libavutil/vulkan.c", [*edited_lines, CODE_24970_LINE], start_line=340
        )
        (self.root / "patches/0005-grand.patch").write_text(edited, encoding="utf-8")
        self.assertEqual(self.run_cli("patches", "--base", "HEAD").returncode, 1)

    def test_non_hunk_text_and_signature_produce_no_block(self) -> None:
        """Commit message, diffstat, and -- signature comment lines produce no block."""
        noise = (
            "+ /* message line 1",
            "+  * message line 2",
            "+  * message line 3",
            "+  * message line 4 */",
            " /* indented line 1",
            "  * indented line 2",
            "  * indented line 3",
            "  * indented line 4 */",
        )
        self.stage_patch("0002-noise", _noisy_non_hunk_patch(noise))
        result = self.run_cli("patches", "--base", "HEAD")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_non_comment_file_paths_produce_no_finding(self) -> None:
        """Overlong comments added to .py and .mak paths in a patch are ignored."""
        for index, target in enumerate(("tools/gen.py", "ffbuild/common.mak"), start=2):
            patch_text = _format_patch(target, [*RED_24970_LINES, "x = 1"])
            self.stage_patch(f"000{index}-nonc", patch_text)
        result = self.run_cli("patches", "--base", "HEAD")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_range_subcommand_checks_ffmpeg_commits_and_unknown_base(self) -> None:
        """The range subcommand flags 7 lines, passes 2 lines, and exits 2 on bad base."""
        tree_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tree_dir.cleanup)
        tree = Path(tree_dir.name)
        _git(tree, "init", "-q")
        vulkan_c = tree / "libavutil" / "vulkan.c"
        vulkan_c.parent.mkdir(parents=True)
        # REUSE-IgnoreStart
        base_body = ["/* SPDX-License-Identifier: LGPL-2.1-or-later */", "int f(int new_qf) {"]
        # REUSE-IgnoreEnd
        vulkan_c.write_text("\n".join([*base_body, "    return 0;", "}", ""]), encoding="utf-8")
        _git(tree, "add", "libavutil/vulkan.c")
        _git(tree, "commit", "-qm", "base")
        base_rev = _git(tree, "rev-parse", "HEAD")
        red_body = [*base_body, *RED_24970_LINES, CODE_24970_LINE, "    return 0;", "}", ""]
        vulkan_c.write_text("\n".join(red_body), encoding="utf-8")
        _git(tree, "add", "libavutil/vulkan.c")
        _git(tree, "commit", "-qm", "red")
        red = self.run_cli("range", "--tree", str(tree), "--base", base_rev)
        self.assertEqual(red.returncode, 1)
        self.assertIn("libavutil/vulkan.c:3: plain comment block of 7 lines exceeds 3", red.stdout)
        green_body = [*base_body, *GREEN_24970_LINES, CODE_24970_LINE, "    return 0;", "}", ""]
        vulkan_c.write_text("\n".join(green_body), encoding="utf-8")
        _git(tree, "add", "libavutil/vulkan.c")
        _git(tree, "commit", "-qm", "green")
        green = self.run_cli("range", "--tree", str(tree), "--base", base_rev)
        self.assertEqual(green.returncode, 0, green.stdout)
        bad = self.run_cli("range", "--tree", str(tree), "--base", "deadbeefdeadbeef")
        self.assertEqual(bad.returncode, 2)


if __name__ == "__main__":
    unittest.main()
