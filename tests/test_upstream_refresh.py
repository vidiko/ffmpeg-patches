# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Verify that a failed overlap check produces an applicable manifest patch."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from scripts import upstream_refresh
from tests.helpers import run_git
from tests.test_upstream_links import (
    API,
    PLANTED_OTHER_25950_JSON,
    PLANTED_OWN_25805_JSON,
    PLANTED_SCENE_SAD_FILES_JSON,
    TODAY,
    FakeForge,
    manifest_entry,
    run_cli,
    write_manifest,
)

RELATION = "25805 25950 bcoudurier same-files merged\n"


def planted_forge() -> FakeForge:
    """Serve the planted own and overlapping pulls with the same changed file."""
    pulls = f"{API}/pulls"
    files = "files?limit=50&page=1"
    return FakeForge(
        {
            f"{pulls}/25805": PLANTED_OWN_25805_JSON,
            f"{pulls}/25805/{files}": PLANTED_SCENE_SAD_FILES_JSON,
            f"{pulls}/25950/{files}": PLANTED_SCENE_SAD_FILES_JSON,
            f"{pulls}?state=all&sort=recentupdate&limit=50&page=1": (
                f"[{PLANTED_OTHER_25950_JSON}, {PLANTED_OWN_25805_JSON}]"
            ),
        }
    )


class UpstreamRefreshTest(unittest.TestCase):
    """Cover refresh publication, unchanged manifests and unusable input."""

    def setUp(self) -> None:
        """Create a root with one open contribution and a saved relation."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.manifest = write_manifest(self.root, [manifest_entry(25805, state="open")])
        self.original = self.manifest.read_bytes()
        self.check_output = self.root / "check.txt"
        self.check_output.write_text(RELATION, encoding="utf-8")
        self.patch = self.root / "upstream-overlaps.patch"

    def run_refresh(self, forge: FakeForge) -> tuple[int, str, str]:
        """Run refresh against an offline forge and capture both output streams."""
        out, err = io.StringIO(), io.StringIO()
        args = [
            "--root",
            str(self.root),
            "run",
            "--check-output",
            str(self.check_output),
            "--patch-out",
            str(self.patch),
        ]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = upstream_refresh.main(args, fetch=forge, today=TODAY, sleep=lambda _: None)
        return rc, out.getvalue(), err.getvalue()

    def fresh_root(self, name: str) -> Path:
        """Create a fresh root with the bytes from before the refresh."""
        root = self.root / name
        root.mkdir()
        (root / self.manifest.name).write_bytes(self.original)
        return root

    def test_planted_pair_yields_one_applicable_patch(self) -> None:
        """Apply the refresh in a fresh repository and compare both scan outcomes."""
        self.original = self.original.removesuffix(b"\n")
        self.manifest.write_bytes(self.original)
        rc, output, err = run_cli(self.root, planted_forge(), "check")
        self.assertEqual((rc, output, err), (1, RELATION, ""))
        self.check_output.write_text(output, encoding="utf-8")
        rc, output, err = self.run_refresh(planted_forge())
        self.assertEqual((rc, err), (1, ""))
        self.assertIn("Filled own pulls: 25805\n", output)
        self.assertIn(f"Patch: {self.patch}\n", output)
        self.assertGreaterEqual(len(output.splitlines()), 3)
        self.assertTrue(self.patch.is_file())
        self.assertTrue(
            self.patch.read_bytes().startswith(
                b"--- a/upstream-contributions.json\n+++ b/upstream-contributions.json\n@@ "
            )
        )
        patched = self.fresh_root("patched")
        run_git(patched, "init")
        run_git(patched, "apply", str(self.patch))
        self.assertEqual((patched / self.manifest.name).read_bytes(), self.manifest.read_bytes())
        self.assertEqual(run_cli(patched, planted_forge(), "check"), (0, "", ""))
        control = self.fresh_root("control")
        self.assertEqual(run_cli(control, planted_forge(), "check"), (1, RELATION, ""))

    def test_undecided_only_output_writes_no_patch(self) -> None:
        """Ignore undecided diagnostics and output without a relation."""
        for case, message in (
            ("undecided diagnostic", "25805 25950 bcoudurier same-files undecided: 5 files read"),
            ("undecided state", "25805 25950 bcoudurier same-files undecided"),
            ("no relation", "window 2026-11-06; expected requests 42"),
        ):
            with self.subTest(case=case):
                self.check_output.write_text(f"{message}\n", encoding="utf-8")
                forge = FakeForge({})
                rc, output, err = self.run_refresh(forge)
                self.assertEqual((rc, err, forge.read), (1, "", []))
                self.assertEqual(len(output.splitlines()), 1)
                self.assertFalse(self.patch.exists())
                self.assertEqual(self.manifest.read_bytes(), self.original)

    def test_fill_error_exits_two_without_patch(self) -> None:
        """Report a failed forge read without writing a patch."""
        rc, _, err = self.run_refresh(FakeForge({}))
        self.assertFalse(self.patch.exists())
        self.assertEqual(rc, 2)
        self.assertIn("upstream_refresh: fill exited with status 2", err)
        self.assertEqual(self.manifest.read_bytes(), self.original)

    def test_stale_patch_is_removed_without_new_patch(self) -> None:
        """Remove a previous patch on both no-fill and fill-error exits."""
        for case, message, expected_rc in (
            ("undecided-only", "25805 25950 bcoudurier same-files undecided\n", 1),
            ("fill-error", RELATION, 2),
        ):
            with self.subTest(case=case):
                self.patch.write_bytes(b"old patch\n")
                self.check_output.write_text(message, encoding="utf-8")
                rc, _, _ = self.run_refresh(FakeForge({}))
                self.assertEqual(rc, expected_rc)
                self.assertFalse(self.patch.exists())

    def test_publication_failure_leaves_no_patch(self) -> None:
        """Clean up the staged file when writing or replacing the patch fails."""
        for case in ("write", "replace"):
            with self.subTest(case=case):
                destination = self.root / case
                destination.mkdir()
                self.patch = destination / self.patch.name
                self.manifest.write_bytes(self.original)
                os_api = unittest.mock.Mock(wraps=upstream_refresh.os)
                failure = OSError(f"planted {case} failure")
                with tempfile.NamedTemporaryFile(dir=destination, delete=False) as staged:
                    target = staged if case == "write" else os_api
                    with (
                        unittest.mock.patch.object(
                            upstream_refresh, "NamedTemporaryFile", return_value=staged
                        ),
                        unittest.mock.patch.object(upstream_refresh, "os", os_api),
                        unittest.mock.patch.object(target, case, side_effect=failure),
                    ):
                        rc, _, err = self.run_refresh(planted_forge())
                self.assertEqual(rc, 2)
                self.assertIn(f"upstream_refresh: {failure}", err)
                self.assertFalse(self.patch.exists())
                self.assertEqual(list(destination.iterdir()), [])

    def test_relation_fields_are_ascii_digits(self) -> None:
        """Accept a long ASCII other pull and reject a non-ASCII own pull."""
        for case, own, other, selected in (
            ("long other", "25805", "1" * 5000, True),
            ("non-ASCII own", "\u0662\u0665\u0668\u0660\u0665", "25950", False),
        ):
            with self.subTest(case=case):
                self.manifest.write_bytes(self.original)
                self.patch.unlink(missing_ok=True)
                self.check_output.write_text(
                    f"{own} {other} bcoudurier same-files merged\n", encoding="utf-8"
                )
                rc, out, err = self.run_refresh(planted_forge())
                self.assertEqual((rc, err), (1, ""))
                self.assertEqual("Filled own pulls: 25805\n" in out, selected)
                self.assertEqual(self.patch.is_file(), selected)
                self.assertEqual(self.manifest.read_bytes() != self.original, selected)

    def test_unchanged_manifest_writes_no_patch(self) -> None:
        """Skip the patch when replaying a refresh on the filled manifest."""
        self.assertEqual(self.run_refresh(planted_forge())[0], 1)
        self.assertTrue(self.patch.is_file())
        self.patch.unlink()
        filled = self.manifest.read_bytes()
        rc, output, err = self.run_refresh(planted_forge())
        self.assertEqual((rc, err), (1, ""))
        self.assertEqual(len(output.splitlines()), 1)
        self.assertFalse(self.patch.exists())
        self.assertEqual(self.manifest.read_bytes(), filled)

    def test_oversized_or_undecodable_output_exits_two(self) -> None:
        """Reject oversized and invalid UTF-8 input before attempting a fill."""
        for case, data in (
            ("oversized", RELATION.encode("ascii") + b" " * (1024 * 1024)),
            ("invalid UTF-8", b"\xff"),
        ):
            with self.subTest(case=case):
                self.check_output.write_bytes(data)
                forge = FakeForge({})
                rc, _, err = self.run_refresh(forge)
                self.assertEqual((rc, forge.read), (2, []))
                self.assertTrue(err.startswith("upstream_refresh:"))
                self.assertFalse(self.patch.exists())
                self.assertEqual(self.manifest.read_bytes(), self.original)

    def test_oversized_manifest_exits_two(self) -> None:
        """Reject an oversized manifest before fill and preserve its bytes."""
        oversized = self.original + b" " * upstream_refresh.MAX_MANIFEST_BYTES
        self.manifest.write_bytes(oversized)
        forge = planted_forge()
        rc, _, err = self.run_refresh(forge)
        self.assertEqual((rc, forge.read), (2, []))
        self.assertIn("contribution manifest exceeds", err)
        self.assertFalse(self.patch.exists())
        self.assertEqual(self.manifest.read_bytes(), oversized)


if __name__ == "__main__":
    unittest.main()
