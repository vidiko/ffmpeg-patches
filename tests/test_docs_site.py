# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Tests for the documentation site: its build hook, pages and workflow."""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import docs_site  # noqa: E402
import series  # noqa: E402

BASE = "FFMPEG_REMOTE=https://example.org/f.git\nFFMPEG_TAG=n1.0\nFFMPEG_COMMIT=" + "a" * 40 + "\n"
LINK_CHECK = (
    "lychee --offline --include-fragments --index-files index.html "
    "--root-dir \"$PWD/build-docs\" 'build-docs/**/*.html'"
)
SITE = "https://vidiko.github.io/ffmpeg-patches/"
PATCH = "From: A <a@example.org>\nSubject: [PATCH] avfilter/x: use a*b | c <d> [e] `f`\n\n---\n"


def make_series(root: Path, status: str = "unsubmitted") -> None:
    """Write a series with one patch of STATUS under ROOT."""
    (root / "patches").mkdir()
    (root / "base.env").write_text(BASE, encoding="utf-8")
    (root / "series.txt").write_text("0001-x.patch\n", encoding="utf-8")
    (root / "patches/0001-x.patch").write_text(PATCH, encoding="utf-8")
    (root / "patches/0001-x.toml").write_text(
        f'status = "{status}"\nupstream = "https://example.org/pulls/1"\n'
        'consumers = ["vmafx", "pelorus"]\n',
        encoding="utf-8",
    )


class HookTest(unittest.TestCase):
    """The markers of a page and the text that replaces them."""

    def setUp(self) -> None:
        """Create a scratch series."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_base_names_the_pinned_release(self) -> None:
        """The base marker gives the tag and the commit of base.env."""
        make_series(self.root)
        text = docs_site.fill("before\n<!-- series:base -->\nafter\n", self.root)
        self.assertEqual(
            text,
            f"before\nThe series is pinned to FFmpeg `n1.0`, commit `{'a' * 40}`.\nafter\n",
        )

    def test_counts_cover_every_status(self) -> None:
        """The counts table has a row for each status and the total."""
        make_series(self.root, "merged")
        text = docs_site.fill("<!-- series:counts -->", self.root)
        for status, count in (("unsubmitted", 0), ("submitted", 0), ("merged", 1), ("rejected", 0)):
            self.assertIn(f"| `{status}` | {count} |", text)
        self.assertIn("| **Total** | **1** | |", text)

    def test_unknown_status_stops_the_build(self) -> None:
        """A status without a site text is refused instead of left out of the counts."""
        make_series(self.root, "parked")
        with self.assertRaisesRegex(series.SeriesError, "parked"):
            docs_site.fill("<!-- series:counts -->", self.root)

    def test_patch_row_links_and_escapes(self) -> None:
        """A patch row links the file and the pull request and escapes its subject."""
        make_series(self.root, "submitted")
        row = docs_site.fill("<!-- series:patches -->", self.root).splitlines()[-1]
        self.assertEqual(
            row,
            "| [0001](https://github.com/vidiko/ffmpeg-patches/blob/main/patches/0001-x.patch)"
            r" | avfilter/x: use a\*b \| c \<d\> \[e\] \`f\` | [submitted](https://example.org/pulls/1)"
            " | vmafx, pelorus |",
        )

    def test_contribution_title_stays_text(self) -> None:
        """A title from the records cannot add HTML, a link or emphasis to a page."""
        data = series.read_contributions(ROOT, series.Findings())
        entry = dict(data["contributions"][0])
        for title, shown in (
            ("x <svg onload=alert(1)>", r"| x \<svg onload=alert(1)\> |"),
            ("[a](javascript:b)", r"| \[a\](javascript:b) |"),
            ("*a* `b` _c_ d_e", r"| \*a\* \`b\` \_c\_ d_e |"),
            ("a\\<b>", r"| a\\\<b\> |"),
        ):
            entry["title"] = title
            row = series.contributions_table({**data, "contributions": [entry]})
            with self.subTest(title=title):
                self.assertIn(shown, row)
                self.assertIn(f"[{entry['number']}]({entry['url']})", row)

    def test_incomplete_base_stops_the_build(self) -> None:
        """A base.env without the commit raises instead of giving half a sentence."""
        make_series(self.root)
        (self.root / "base.env").write_text(BASE.partition("FFMPEG_COMMIT")[0], encoding="utf-8")
        with self.assertRaisesRegex(series.SeriesError, "FFMPEG_COMMIT"):
            docs_site.fill("<!-- series:base -->", self.root)

    def test_unknown_marker_stops_the_build(self) -> None:
        """A misspelt marker is an error, not a comment that vanishes from the page."""
        for name in ("series:patchs", "series:Patches", "series:patch_table", "serie:patches"):
            for line in (f"<!-- {name} -->", f"<!--{name}-->", f"  <!-- {name}--> "):
                with self.subTest(line=line), self.assertRaisesRegex(series.SeriesError, name):
                    docs_site.fill(line, self.root)

    def test_almost_a_marker_stops_the_build(self) -> None:
        """A marker with a space or without its colon is refused too."""
        for line in (
            "<!-- series: patches -->",
            "<!-- seriespatches -->",
            "<!-- series -->",
            "<!-- series:base > -->",
        ):
            with self.subTest(line=line), self.assertRaisesRegex(series.SeriesError, "unknown"):
                docs_site.fill(line, self.root)

    def test_patches_keep_the_series_order(self) -> None:
        """The table follows series.txt, not the file names."""
        make_series(self.root)
        for suffix in ("patch", "toml"):
            source = self.root / f"patches/0001-x.{suffix}"
            (self.root / f"patches/0000-y.{suffix}").write_bytes(source.read_bytes())
        (self.root / "series.txt").write_text("0001-x.patch\n0000-y.patch\n", encoding="utf-8")
        with unittest.mock.patch.object(
            series, "read_series", return_value=["0001-x.patch", "0000-y.patch"]
        ):
            rows = docs_site.fill("<!-- series:patches -->", self.root).splitlines()[-2:]
        self.assertIn("0001-x.patch", rows[0])
        self.assertIn("0000-y.patch", rows[1])

    def test_unreadable_contributions_stop_the_build(self) -> None:
        """A broken record file raises its reason."""
        (self.root / "upstream-contributions.json").write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(series.SeriesError, "invalid JSON"):
            docs_site.fill("<!-- series:contributions -->", self.root)

    def test_marker_spacing_does_not_matter(self) -> None:
        """A known marker is filled whatever the space around it."""
        make_series(self.root)
        for line in ("<!--series:base-->", "  <!-- series:base --> "):
            with self.subTest(line=line):
                self.assertIn("`n1.0`", docs_site.fill(line, self.root))

    def test_text_without_a_marker_is_unchanged(self) -> None:
        """Other comments and a marker inside a line stay as they are."""
        text = "<!-- note -->\nuse `<!-- series:base -->` here\n"
        self.assertEqual(docs_site.fill(text, self.root), text)

    def test_missing_series_stops_the_build(self) -> None:
        """An unreadable record raises instead of giving an empty table."""
        with self.assertRaises((series.SeriesError, OSError)):
            docs_site.fill("<!-- series:patches -->", self.root)

    def test_event_reads_this_repository(self) -> None:
        """The MkDocs event fills a page from the repository it is in."""
        make_series(self.root)
        with unittest.mock.patch.object(docs_site, "ROOT", self.root):
            text = docs_site.on_page_markdown("<!-- series:base -->", page=None)
        self.assertIn("`n1.0`", text)


class PagesTest(unittest.TestCase):
    """The committed pages and the workflow that publishes them."""

    def test_every_marker_is_known(self) -> None:
        """Each marker of a committed page can be filled."""
        found = set()
        for page in sorted((ROOT / "docs").rglob("*.md")):
            text = page.read_text(encoding="utf-8")
            found.update(docs_site.MARKER.findall(text))
            docs_site.fill(text, ROOT)
        self.assertEqual(found, set(docs_site.TEXTS))

    def test_contribution_table_equals_the_readme(self) -> None:
        """The site shows the table that README.md carries."""
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(docs_site.contributions_text(ROOT).strip(), readme)

    def test_readme_links_work_outside_the_repository(self) -> None:
        """README.md is in the release archive without docs/, so it links the site."""
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"\]\(docs/[^)]*\.md[^)]*\)", readme), [])
        links = re.findall(rf"\]\({re.escape(SITE)}([^)#]*)\)", readme)
        self.assertGreater(len(links), 10)
        for link in links:
            page = ROOT / "docs" / link
            found = (page / "index.md", page / "README.md", page.with_suffix(".md"))
            with self.subTest(link=link):
                self.assertTrue(any(name.is_file() for name in found))

    def test_filled_pages_are_linked_on_the_site(self) -> None:
        """A page the build fills shows no table on the forge, so other pages link the site."""
        page = (ROOT / "docs/reference/contributions.md").read_text(encoding="utf-8")
        self.assertIn(f"]({SITE}reference/upstream/)", page)
        self.assertNotIn("](upstream.md)", page)

    def test_release_commands_stop_at_the_first_failure(self) -> None:
        """Nothing of a release is unpacked or read after a check that failed."""
        page = (ROOT / "docs/guides/use-a-release.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```bash\n(.*?)```", page, re.DOTALL)
        gated = [block for block in blocks if "gh release download" in block]
        self.assertEqual(len(gated), 1)
        steps = gated[0].replace("\\\n", " ").strip().split("\n")
        self.assertTrue(all(step.endswith("&&") for step in steps[:-1]), steps)
        self.assertNotRegex(gated[0], r"\|\||;|#")
        order = ["cosign", "sha256sum", "gh attestation", "tar", "cd", ". ./base.env"]
        found = [next(i for i, step in enumerate(steps) if step.startswith(o)) for o in order]
        self.assertEqual(found, sorted(found))
        self.assertEqual([b for b in blocks if "tar -xzf" in b or ". ./base.env" in b], gated)

    def test_pages_load_nothing_from_outside(self) -> None:
        """Neither the stylesheet nor a page names an outside font, script or image."""
        css = (ROOT / "docs/stylesheets/site.css").read_text(encoding="utf-8")
        self.assertNotRegex(css, r"@import|url\(\s*['\"]?(?:https?:)?//")
        for page in sorted((ROOT / "docs").rglob("*.md")):
            text = page.read_text(encoding="utf-8")
            self.assertNotRegex(
                text, r"<script|<link|!\[[^\]]*\]\(https?:|\bsrc=\"https?:", page.name
            )

    def test_site_build_runs_the_hook(self) -> None:
        """mkdocs.yml names the hook, without which the tables stay empty."""
        text = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^hooks:\n  - scripts/docs_site\.py$")

    def test_a_pull_request_builds_and_checks_the_site(self) -> None:
        """The build is strict, the links are checked and a draft does not pass."""
        workflow = yaml.safe_load((ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8"))
        self.assertIn("pull_request", workflow["on"])
        steps = workflow["jobs"]["build"]["steps"]
        runs = [step.get("run", "") for step in steps]
        self.assertIn("draft == true", steps[0]["if"])
        self.assertTrue(runs[0].strip().endswith("exit 1"))
        self.assertIn("python scripts/check_docs_render.py", runs)
        self.assertIn("mkdocs build --strict", runs)
        links = [" ".join(run.replace("\\\n", " ").split()) for run in runs if "lychee --" in run]
        self.assertEqual(links, [LINK_CHECK])

    def test_no_check_can_be_skipped_or_ignored(self) -> None:
        """Every event reaches the build job, and none of its steps may fail quietly."""
        text = (ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        self.assertEqual(set(workflow["on"]), {"pull_request", "push", "merge_group"})
        self.assertEqual(workflow["on"]["push"], {"branches": ["main"]})
        self.assertIsNone(workflow["on"]["merge_group"])
        self.assertEqual(
            workflow["on"]["pull_request"],
            {"types": ["opened", "synchronize", "reopened", "ready_for_review"]},
        )
        self.assertEqual(workflow["jobs"]["deploy"]["needs"], "build")
        self.assertNotIn("continue-on-error", text)
        build = workflow["jobs"]["build"]
        self.assertEqual(build["name"], "docs (site build and links)")
        self.assertNotIn("if", build)
        for step in build["steps"][1:-1]:
            self.assertEqual(step["if"], "github.event.pull_request.draft != true", step)
        upload = build["steps"][-1]
        self.assertEqual(upload["if"], "github.event_name == 'push'")
        self.assertEqual(upload["with"], {"path": "build-docs/ffmpeg-patches"})
        self.assertIn('echo "${LYCHEE_SHA256}  $archive" | sha256sum -c -', text)

    def test_tools_and_actions_are_pinned(self) -> None:
        """The workflow takes hashed packages and pinned actions, and keeps no token."""
        text = (ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        self.assertEqual(workflow["defaults"], {"run": {"shell": "bash"}})
        self.assertIn("pip install --require-hashes -r docs/requirements.txt", text)
        steps = [step for job in workflow["jobs"].values() for step in job["steps"]]
        used = [step["uses"] for step in steps if "uses" in step]
        for name in used:
            self.assertRegex(name, r"^\./|@[0-9a-f]{40}$")
        checkouts = [step for step in steps if step.get("uses", "").startswith("actions/checkout@")]
        self.assertEqual([s["with"] for s in checkouts], [{"persist-credentials": False}])
        self.assertEqual({step["shell"] for step in steps if "shell" in step}, {"bash"})

    def test_broken_links_are_warnings(self) -> None:
        """The strict build stops on a warning, so no link check may sink below one."""
        text = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
        checks = text.partition("\nvalidation:\n")[2].partition("\n\n")[0]
        levels = re.findall(r"(\w+): (\w+)$", checks, re.MULTILINE)
        self.assertEqual(len(levels), 7)
        self.assertEqual({level for _, level in levels}, {"warn"})

    def test_theme_loads_nothing_from_outside(self) -> None:
        """The theme fonts stay off and the site adds only its own stylesheet."""
        text = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
        # LINK_CHECK reads this folder; it passes without a page if the build writes elsewhere.
        self.assertRegex(text, r"(?m)^site_dir: build-docs/ffmpeg-patches$")
        self.assertRegex(text, r"(?m)^  font: false$")
        self.assertRegex(text, r"(?m)^extra_css:\n  - stylesheets/site\.css\n\n")
        self.assertNotIn("extra_javascript", text)

    def test_only_a_push_to_main_publishes(self) -> None:
        """The deploy job alone may write, and only for main."""
        text = (ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", workflow["jobs"]["build"])
        deploy = workflow["jobs"]["deploy"]
        self.assertEqual(deploy["permissions"], {"pages": "write", "id-token": "write"})
        self.assertEqual(
            re.sub(r"\s+", " ", deploy["if"]),
            "github.event_name == 'push' && github.ref == 'refs/heads/main'",
        )


if __name__ == "__main__":
    unittest.main()
