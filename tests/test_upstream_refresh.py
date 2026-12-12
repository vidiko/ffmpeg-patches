# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Verify that a failed overlap check produces an applicable manifest patch."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
