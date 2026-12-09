# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Exercise the sibling-site sweep on the real pull 25879 view-fix excerpt and synthetic fixtures.

tests/fixtures/sibling_site holds ff_vk_create_imageview() through the view usage struct of
ff_vk_create_imageviews_fmt() in libavutil/vulkan.c at FFmpeg e80875f9fc (base.c), b5e5270095
(view_fix.c: decode DPB usage dropped in the plural helper only, the miss of Forgejo_Fairy review
14857 item 3) and b3f7bead45 (fold.c: both helpers).
"""

from __future__ import annotations

import subprocess  # nosec B404 - fixed interpreter argv in a temporary test tree.
import sys
import tempfile
import time
import unittest
import unittest.mock
from functools import partial
from pathlib import Path
from types import ModuleType

from scripts import variant_sweep
from tests.helpers import run_git as fixture_git

run_git = partial(fixture_git, preserve_config=True)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "variant_sweep.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sibling_site"
TARGET = "libavutil/vulkan.c"
PLANTED_ROW = (
    "| libavutil/vulkan.c:42 | libavutil/vulkan.c:98 "
    "| VK_IMAGE_USAGE_HOST_TRANSFER_BIT_EXT)), | TODO |"
)
SCALE = """int scale_{n}(int *dst, const int *src, int count)
{{
    for (int i = 0; i < count; i++)
        dst[i] = (src[i] * 3 + 2) >> 2;
    return 0;
}}

"""
SCALE_OLD = "(src[i] * 3 + 2) >> 2;"
SCALE_NEW = "av_clip_uint8((src[i] * 3 + 2) >> 2);"
SCALE_SHOWN = "dst[i] = (src[i] * 3 + 2) >> 2;"


def fixture(name: str) -> str:
    """Read one committed excerpt of the real libavutil/vulkan.c."""
    return (FIXTURES / name).read_text(encoding="utf-8")


def section(report: str, name: str) -> str:
    """Return one class section, or an empty string when the report has none."""
    marker = f"class: {name}\n"
    if marker not in report:
        return ""
    return report.split(marker, 1)[1].split("class: ", 1)[0]


def sibling_module() -> ModuleType:
    """Load the sibling-site sweep the way sweep_all loads it."""
    return variant_sweep.sibling_module("sweep_sibling_site")


class SiblingSiteTest(unittest.TestCase):
    """Cover the planted pull 25879 miss, single-occurrence windows and report validation."""

    def setUp(self) -> None:
        """Commit the real base excerpt and a three-copy synthetic file."""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Path(self.directory.name)
        run_git(self.repo, "init", "-q")
        self.blocks = "".join(SCALE.format(n=n) for n in range(3))
        self.base = self.commit({TARGET: fixture("base.c"), "scale.c": self.blocks})
        self.output = self.repo / "sweep.md"

    def commit(self, files: dict[str, str | None]) -> str:
        """Write, add or delete the given files, commit, and return the full object ID."""
        for name, text in files.items():
            path = self.repo / name
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "--allow-empty", "-qm", "state")
        return run_git(self.repo, "rev-parse", "HEAD")

    def rebase_on(self, files: dict[str, str | None]) -> None:
        """Commit extra files and make that commit the sweep base."""
        self.base = self.commit(files)

    def full_report(self, head: str) -> str:
        """Run every sweep class through the public CLI and return the report."""
        result = subprocess.run(  # nosec B603 - fixed interpreter argv in a temporary test tree.
            [
                sys.executable,
                str(SCRIPT),
                "-C",
                str(self.repo),
                "--class",
                "all",
                self.base,
                head,
                "-o",
                str(self.output),
            ],
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.output.read_text(encoding="utf-8")

    def rows(self, head: str) -> list[str]:
        """Return the sibling-site table rows of one head."""
        report = sibling_module().sweep(str(self.repo), self.base, head, time.monotonic() + 60)
        return [line for line in report.splitlines() if line.endswith("| TODO |")]

    def valid(self, report: str, head: str) -> bool:
        """Validate a full report file at one head."""
        self.output.write_text(report, encoding="utf-8")
        return variant_sweep.validate_full_report(self.output, head)

    def test_planted_view_fix_lists_the_singular_helper(self) -> None:
        """The real view fix leaves the singular helper's mask; the full report lists it."""
        head = self.commit({TARGET: fixture("view_fix.c")})
        lines = fixture("view_fix.c").splitlines()
        self.assertTrue(lines[24].startswith("int ff_vk_create_imageview("))
        self.assertEqual(lines[41].strip(), "VK_IMAGE_USAGE_HOST_TRANSFER_BIT_EXT)),")
        self.assertTrue(lines[76].startswith("int ff_vk_create_imageviews_fmt("))
        self.assertEqual(lines[97].strip(), "VK_IMAGE_USAGE_VIDEO_DECODE_DPB_BIT_KHR |")
        rows = section(self.full_report(head), "sibling-site").splitlines()
        self.assertEqual([row for row in rows if row.startswith("| libavutil/")], [PLANTED_ROW])

    def test_planted_fold_lists_no_sibling(self) -> None:
        """With the fix in both helpers the window has no unchanged copy left."""
        head = self.commit({TARGET: fixture("fold.c")})
        table = section(self.full_report(head), "sibling-site").splitlines()
        self.assertIn(variant_sweep.REPORT_TABLES.get("sibling-site"), table)
        self.assertIn("no hits", table)
        self.assertEqual([row for row in table if row.startswith("| libavutil/")], [])

    def test_undisposed_sibling_row_is_refused(self) -> None:
        """A full report validates only after the sibling row gets a disposition."""
        head = self.commit({TARGET: fixture("view_fix.c")})
        reviewed = self.full_report(head).replace("| TODO |", "| no-variant: fixture |")
        answered = PLANTED_ROW.replace("| TODO |", "| no-variant: fixture |")
        self.assertEqual(reviewed.count(answered), 1)
        self.assertTrue(self.valid(reviewed, head))
        self.assertFalse(self.valid(reviewed.replace(answered, PLANTED_ROW), head))
        folded = PLANTED_ROW.replace("| TODO |", "| fold |")
        self.assertTrue(self.valid(reviewed.replace(answered, folded), head))
        before, after = reviewed.split("class: sibling-site\n", 1)
        self.assertFalse(self.valid(before + "class: " + after.split("class: ", 1)[1], head))

    def test_single_occurrence_window_gives_no_row(self) -> None:
        """A change whose pre-image window occurs once in the real excerpt yields no row."""
        source = fixture("base.c")
        line = "    *aspect = view_create_info.subresourceRange.aspectMask;\n"
        self.assertEqual(source.count(line), 1)
        head = self.commit(
            {TARGET: source.replace(line, line.replace("aspectMask;", "aspectMask ;"))}
        )
        self.assertEqual(self.rows(head), [])
        head = self.commit({TARGET: source.replace(line, line.replace("*aspect", "*(aspect)"))})
        self.assertEqual(self.rows(head), [])

    def test_two_unchanged_copies_give_two_rows(self) -> None:
        """Fixing one of three equal blocks lists the other two at their aligned lines."""
        head = self.commit({"scale.c": self.blocks.replace(SCALE_OLD, SCALE_NEW, 1)})
        self.assertEqual(
            self.rows(head),
            [
                f"| scale.c:11 | scale.c:4 | {SCALE_SHOWN} | TODO |",
                f"| scale.c:18 | scale.c:4 | {SCALE_SHOWN} | TODO |",
            ],
        )

    def test_rows_shared_by_two_hunks_merge(self) -> None:
        """Two fixed copies that both point at the third give one row, named by the first fix."""
        head = self.commit({"scale.c": self.blocks.replace(SCALE_OLD, SCALE_NEW, 2)})
        self.assertEqual(self.rows(head), [f"| scale.c:18 | scale.c:4 | {SCALE_SHOWN} | TODO |"])

    def test_whitespace_only_change_is_not_its_own_sibling(self) -> None:
        """A re-indented line still matches its window at its own site, which is no sibling."""
        source = "int only(int x)\n{\n    int y = x * 7 + 1;\n    return y >> 1;\n}\n"
        self.rebase_on({"only.c": source})
        head = self.commit({"only.c": source.replace("    int y", "        int y")})
        self.assertEqual(self.rows(head), [])

    def test_window_length_bound(self) -> None:
        """A window of 40 characters is compared; one of 39 is skipped."""
        module = sibling_module()
        for size, expected in ((40, 1), (39, 0)):
            with self.subTest(size=size):
                lines = ["a" * (size - 32), "b" * 7, "c" * 7, "d" * 7, "e" * 7]
                self.assertEqual(len(" ".join(lines)), size)
                base = "\n".join([*lines, "f" * 9, *lines]) + "\n"
                head = base.replace("c" * 7, "C" * 7, 1)
                hunk = module.Hunk("x.c", 3, 1, 3, 1)
                self.assertEqual(len(module.sibling_rows(hunk, base, head)), expected)

    def test_window_of_context_only_at_file_start_is_skipped(self) -> None:
        """An insertion before the first line has two context lines only and gives no row."""
        module = sibling_module()
        base = "int first_line_of_a_file = 1;\nint second_line_of_a_file = 2;\n" * 2
        hunk = module.Hunk("x.c", 0, 0, 1, 1)
        self.assertEqual(module.sibling_rows(hunk, base, "/* new */\n" + base), [])

    def test_window_of_context_only_at_file_end_is_skipped(self) -> None:
        """An insertion after the last line has two context lines only and gives no row."""
        module = sibling_module()
        block = "int value_of_the_block = 1;\nint other_value_of_block = 2;\n"
        base = block + "int separator_line_here = 0;\n" + block
        rows = module.sibling_rows(module.Hunk("x.c", 5, 0, 6, 1), base, base + "/* new */\n")
        self.assertEqual(rows, [])

    def test_pipe_in_window_text_is_escaped(self) -> None:
        """The shown window line escapes | so the row keeps four cells and validates."""
        block = (
            "static int mask_{n}(int a, int b)\n{{\n    int r = 0;\n    int t = 1;\n"
            "    int m = a | b;\n    return m + r + t;\n}}\n\n"
        )
        source = "".join(block.format(n=n) for n in range(2))
        self.rebase_on({"mask.c": source})
        head = self.commit({"mask.c": source.replace("a | b;", "(a | b) & 0xff;", 1)})
        rows = self.rows(head)
        self.assertEqual(rows, ["| mask.c:13 | mask.c:5 | int m = a &#124; b; | TODO |"])
        self.assertTrue(variant_sweep.reviewed_row(rows[0].replace("TODO", "fold"), "sibling-site"))

    def test_headers_swept_other_files_ignored(self) -> None:
        """Header hunks are compared; a Python file with the same lines is not."""
        self.rebase_on({"scale.h": self.blocks, "scale.py": self.blocks})
        changed = self.blocks.replace(SCALE_OLD, SCALE_NEW, 1)
        head = self.commit({"scale.h": changed, "scale.py": changed})
        rows = [row.split(" | ", 1)[0] for row in self.rows(head)]
        self.assertEqual(rows, ["| scale.h:11", "| scale.h:18"])

    def test_added_and_deleted_files_are_skipped(self) -> None:
        """A new copy of a block and a deleted file add no hunk to compare."""
        head = self.commit({"copy.c": self.blocks, "scale.c": None})
        self.assertEqual(self.rows(head), [])

    def test_hunk_count_bound(self) -> None:
        """More hunks than the bound stop the sweep with a limit error."""
        module = sibling_module()
        diff = "--- a/x.c\n+++ b/x.c\n@@ -1 +1 @@\n-a\n+b\n@@ -3 +3 @@\n-c\n+d\n"
        self.assertEqual(len(module.hunks(diff)), 2)
        with (
            unittest.mock.patch.object(module, "MAX_HUNKS", 1),
            self.assertRaisesRegex(RuntimeError, "hunk count limit exceeded: 2 > 1"),
        ):
            module.hunks(diff)

    def test_expired_deadline_is_refused(self) -> None:
        """A spent budget stops the sweep before Git runs."""
        with self.assertRaisesRegex(RuntimeError, "sweep deadline exceeded"):
            sibling_module().sweep(str(self.repo), self.base, self.base, time.monotonic() - 1)


if __name__ == "__main__":
    unittest.main()
