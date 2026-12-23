# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Verify that a failed overlap check produces an applicable manifest patch."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
import unittest.mock
from datetime import timedelta
from pathlib import Path

from scripts import series, upstream_links, upstream_links_manifest, upstream_refresh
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
ROUTINE_LINE = "Routine overlap patch: same-files related rows and related states only.\n"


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


def related_row(number: int, **changes: object) -> dict[str, object]:
    """Return a related manifest row, by default a same-files row seen today."""
    row: dict[str, object] = {
        "number": number,
        "kind": "pull",
        "author": "bcoudurier",
        "reason": "same-files",
        "state": "open",
        "seen": "2026-11-12",
    }
    return row | changes


def rel(manifest: dict) -> list:
    """Return the related list of the first contribution in manifest."""
    return manifest["contributions"][0]["related"]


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

    def set_manifest(self, data: dict[str, object]) -> None:
        """Overwrite the fixture manifest and saved baseline with custom JSON data."""
        self.original = (json.dumps(data, indent=2) + "\n").encode("utf-8")
        self.manifest.write_bytes(self.original)

    def run_stubbed_fill(self, status: int = 0) -> tuple[int, str, str, unittest.mock.MagicMock]:
        """Run refresh with upstream_links.main mocked to return status."""
        with unittest.mock.patch.object(
            upstream_refresh.upstream_links, "main", return_value=status
        ) as stub_fill:
            rc, output, err = self.run_refresh(FakeForge({}))
        return rc, output, err, stub_fill

    def assert_patch_applies(self) -> Path:
        """Verify the patch header and apply the diff in a fresh Git repository."""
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
        return patched

    def test_planted_pair_yields_one_applicable_patch(self) -> None:
        """Apply the refresh in a fresh repository and compare both scan outcomes."""
        self.original = self.original.removesuffix(b"\n")
        self.manifest.write_bytes(self.original)
        rc, output, err = run_cli(self.root, planted_forge(), "check")
        self.assertEqual((rc, output, err), (1, RELATION, ""))
        self.check_output.write_text(output, encoding="utf-8")
        rc, output, err = self.run_refresh(planted_forge())
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("Filled own pulls: 25805\n", output)
        self.assertIn(f"Patch: {self.patch}\n", output)
        self.assertIn(ROUTINE_LINE, output)
        self.assertGreaterEqual(len(output.splitlines()), 4)
        patched = self.assert_patch_applies()
        self.assertEqual(run_cli(patched, planted_forge(), "check"), (0, "", ""))
        control = self.fresh_root("control")
        self.assertEqual(run_cli(control, planted_forge(), "check"), (1, RELATION, ""))

    def test_planted_rewrite_of_kept_row_stays_red(self) -> None:
        """Exit 1 with a patch when fill rewrites a kept related row."""
        kept = related_row(25950, author="someone-else", state="open")
        self.set_manifest(
            {"checked": "2026-11-12", "contributions": [manifest_entry(25805, related=[kept])]}
        )
        rc, output, err = self.run_refresh(planted_forge())
        self.assertEqual((rc, err), (1, ""))
        self.assertNotIn(ROUTINE_LINE, output)
        self.assert_patch_applies()

    def test_undecided_line_keeps_routine_patch_red(self) -> None:
        """Exit 1 when the check output also holds an undecided comparison."""
        undecided = "25805 25951 bcoudurier same-files undecided: 5 files read\n"
        self.check_output.write_text(RELATION + undecided, encoding="utf-8")
        rc, output, err = self.run_refresh(planted_forge())
        self.assertEqual((rc, err), (1, ""))
        self.assertNotIn(ROUTINE_LINE, output)
        self.assertIn("Undecided file comparisons in the check output keep the run red.\n", output)
        self.assert_patch_applies()

    def test_routine_change_accepts_only_same_files_rows_and_states(self) -> None:
        """Classify manifest pairs: positive, negative and boundary cases."""

        def fill_related(manifest: dict, total: int) -> None:
            """Keep row 1 and append same-files rows through the requested total."""
            rel(manifest).extend(related_row(n) for n in range(2, total + 1))

        kept = related_row(1, state="open")
        base = {"checked": "2026-11-12", "contributions": [{"number": 7, "related": [kept]}]}
        cases = (
            ("identical", lambda m: None, True),
            ("new same-files row", lambda m: rel(m).append(related_row(2)), True),
            ("state change", lambda m: rel(m)[0].update(state="merged"), True),
            ("new row other reason", lambda m: rel(m).append(related_row(2, reason="x")), False),
            ("removed row", lambda m: rel(m).clear(), False),
            ("author change", lambda m: rel(m)[0].update(author="other"), False),
            ("seen change", lambda m: rel(m)[0].update(seen="2026-12-01"), False),
            (
                "fixes_issues change",
                lambda m: m["contributions"][0].update(fixes_issues=[9]),
                False,
            ),
            ("checked change", lambda m: m.update(checked="2026-12-01"), False),
            ("new contribution", lambda m: m["contributions"].append({"number": 8}), False),
            ("duplicate row", lambda m: rel(m).append(dict(kept)), False),
            ("non-dict row", lambda m: rel(m).append(3), False),
            ("related at cap", lambda m: fill_related(m, series.MAX_RELATED), True),
            ("related over cap", lambda m: fill_related(m, series.MAX_RELATED + 1), False),
        )
        before = json.dumps(base).encode("utf-8")
        for case, change, expected in cases:
            with self.subTest(case=case):
                after = json.loads(before)
                change(after)
                result = upstream_refresh.routine_change(before, json.dumps(after).encode("utf-8"))
                self.assertIs(result, expected)
        self.assertFalse(upstream_refresh.routine_change(b"[]", b"[]"))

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
                self.assertEqual((rc, err), (0 if selected else 1, ""))
                self.assertEqual("Filled own pulls: 25805\n" in out, selected)
                self.assertEqual(self.patch.is_file(), selected)
                self.assertEqual(self.manifest.read_bytes() != self.original, selected)

    def test_unchanged_manifest_writes_no_patch(self) -> None:
        """Skip the patch when replaying a refresh on the filled manifest."""
        self.assertEqual(self.run_refresh(planted_forge())[0], 0)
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

    def test_fill_cleanup_failure_still_publishes_patch(self) -> None:
        """Keep the published patch and exit 3 when fill reports incomplete cleanup."""
        real_main = upstream_refresh.upstream_links.main
        status_three = upstream_links_manifest.PUBLISHED_WITH_LEFTOVERS
        cleanup_line = f"published {self.manifest}; cleanup incomplete; exit {status_three}"

        def stub_fill(argv: list[str], **kwargs: object) -> int:
            """Rewrite the manifest via fill, emit the cleanup line and return 3."""
            self.assertEqual(real_main(argv, **kwargs), 0)
            print(cleanup_line)
            return status_three

        with unittest.mock.patch.object(upstream_refresh.upstream_links, "main", stub_fill):
            rc, output, err = self.run_refresh(planted_forge())
        self.assertEqual(rc, status_three)
        self.assertIn("Filled own pulls: 25805\n", output)
        self.assertIn(f"{cleanup_line}\n", output)
        self.assertIn(f"Patch: {self.patch}\n", output)
        self.assertEqual(
            err,
            "upstream_refresh: fill published the manifest "
            "but left cleanup incomplete (status 3)\n",
        )
        patched = self.assert_patch_applies()
        self.assertEqual(run_cli(patched, planted_forge(), "check"), (0, "", ""))

    def test_fill_status_three_without_change_exits_two(self) -> None:
        """Exit 2 without a patch when fill returns status 3 on unchanged bytes."""
        rc, output, err, _ = self.run_stubbed_fill(upstream_links_manifest.PUBLISHED_WITH_LEFTOVERS)
        self.assertEqual((rc, output), (2, ""))
        self.assertFalse(self.patch.exists())
        self.assertIn("status 3", err)
        self.assertEqual(self.manifest.read_bytes(), self.original)

    def test_fill_reads_the_scan_window(self) -> None:
        """Pass the smallest bounded fill age that covers the overlap scan window."""
        min_days = upstream_links_manifest.MIN_FILL_MAX_AGE_DAYS
        entries = [manifest_entry(25805, state="open")]
        calls: list[list[str]] = []

        def record_fill(argv: list[str], **_kwargs: object) -> int:
            """Capture fill CLI arguments without mutating the manifest."""
            calls.append(list(argv))
            return 0

        cases = (
            ("today", TODAY.isoformat(), 7),
            ("20 days before", (TODAY - timedelta(days=20)).isoformat(), 27),
            ("after today", (TODAY + timedelta(days=10)).isoformat(), min_days),
        )
        for case, checked, expected in cases:
            with self.subTest(case=case):
                calls.clear()
                self.set_manifest({"checked": checked, "contributions": entries})
                with unittest.mock.patch.object(
                    upstream_refresh.upstream_links, "main", record_fill
                ):
                    rc, _, err = self.run_refresh(FakeForge({}))
                self.assertEqual((rc, err, len(calls)), (1, "", 1))
                argv = calls[0]
                age_days = int(argv[argv.index("--max-age-days") + 1])
                self.assertEqual(age_days, expected)
                window = upstream_links.check_window(checked, None)
                self.assertLessEqual(upstream_links_manifest.fill_window(age_days, TODAY), window)
                if age_days > min_days:
                    self.assertGreater(
                        upstream_links_manifest.fill_window(age_days - 1, TODAY), window
                    )

    def test_checked_date_beyond_fill_limit_exits_two(self) -> None:
        """Reject a checked date whose scan window exceeds the 365-day fill ceiling."""
        checked = (TODAY - timedelta(days=400)).isoformat()
        self.set_manifest(
            {"checked": checked, "contributions": [manifest_entry(25805, state="open")]}
        )
        rc, output, err, stub_fill = self.run_stubbed_fill()
        self.assertEqual((rc, output), (2, ""))
        self.assertFalse(self.patch.exists())
        self.assertIn("beyond the 365-day fill limit", err)
        stub_fill.assert_not_called()

    def test_invalid_checked_date_exits_two(self) -> None:
        """Reject an impossible, missing or non-string manifest checked date."""
        entries = [manifest_entry(25805, state="open")]
        for case, data in (
            ("impossible date", {"checked": "2026-02-30", "contributions": entries}),
            ("missing checked", {"contributions": entries}),
            ("non-string checked", {"checked": 20261112, "contributions": entries}),
        ):
            with self.subTest(case=case):
                self.set_manifest(data)
                rc, output, err, stub_fill = self.run_stubbed_fill()
                self.assertEqual((rc, output), (2, ""))
                self.assertTrue(err.startswith("upstream_refresh:"))
                self.assertFalse(self.patch.exists())
                stub_fill.assert_not_called()


if __name__ == "__main__":
    unittest.main()
