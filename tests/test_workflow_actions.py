# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Keep shared workflow setup in its composite actions."""

from __future__ import annotations

import copy
import json
import os
import subprocess  # nosec B404 - local workflow shells run against fixtures.
import sys
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import yaml

from scripts import upstream_links_forge as upstream_forge

ROOT = Path(__file__).resolve().parents[1]
PYTHON_ACTION = ROOT / ".github/actions/setup-python/action.yml"
BASE_ACTION = ROOT / ".github/actions/load-base/action.yml"
BASE_EXPORT = "grep -E '^FFMPEG_(REMOTE|TAG|COMMIT)=' base.env >> \"$GITHUB_ENV\""
BASH_STEP = ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail"]
# Scheduled upstream.yml (2026-11-24): 36 pre-plan requests (~129 s), 130 file listings (~140 s).
CI_PRE_PLAN_SECONDS = 3.6
CI_FILE_LISTING_SECONDS = 1.08
BUDGET_HEADROOM = 1.2
# Overhead for setup, the recorded pull check and upload.
OVERLAP_JOB_OVERHEAD_SECONDS = 2100


def github_yaml_files() -> list[Path]:
    """Enumerate GitHub YAML files, including workflows and composite actions."""
    return sorted(
        path for path in (ROOT / ".github").rglob("*") if path.suffix in {".yml", ".yaml"}
    )


def load_base_action() -> dict:
    """Read the actual shared base-loading action."""
    return yaml.safe_load(BASE_ACTION.read_text(encoding="utf-8"))


def load_upstream_workflow() -> dict:
    """Read the actual upstream workflow."""
    return yaml.safe_load((ROOT / ".github/workflows/upstream.yml").read_text(encoding="utf-8"))


# Conditions under which a job runs on every merge group, whatever its needs did.
RUNS_ALWAYS = ("${{ !cancelled() }}", "${{ always() }}")


def required_contexts() -> set[str]:
    """Read the check names the main ruleset requires."""
    ruleset = json.loads((ROOT / ".github/rulesets/main.json").read_text(encoding="utf-8"))
    return {
        check["context"]
        for rule in ruleset["rules"]
        if rule["type"] == "required_status_checks"
        for check in rule["parameters"]["required_status_checks"]
    }


def runs_on_every_group(job: dict[str, object]) -> bool:
    """Whether no merge group can skip the job; a skipped job counts as passed."""
    condition = job.get("if", True)
    # Without a status function, a failed need skips the job.
    return condition in RUNS_ALWAYS or (condition is True and "needs" not in job)


def merge_group_contexts(texts: list[str]) -> set[str]:
    """List the job names that run on every merge group, matrix names expanded."""
    names: set[str] = set()
    for text in texts:
        workflow = yaml.safe_load(text)
        # Unquoted "on" is a YAML 1.1 boolean.
        triggers = workflow.get("on", workflow.get(True))
        if "merge_group" not in triggers:
            continue
        settings = triggers["merge_group"] or {}
        if settings.keys() - {"types"} or settings.get("types") == []:
            continue
        for key, job in workflow["jobs"].items():
            if not runs_on_every_group(job):
                continue
            name = job.get("name", key)
            languages = job.get("strategy", {}).get("matrix", {}).get("language", [""])
            names.update(name.replace("${{ matrix.language }}", item) for item in languages)
    return names


def run_workflow_shell(
    shell: list[str], root: Path, environment: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run a local workflow shell and capture its status and output."""
    return subprocess.run(  # nosec B603 B607 - workflow shell uses local fixture commands.
        shell, cwd=root, env=environment, capture_output=True, text=True, timeout=10, check=False
    )


def run_load_base(contents: str) -> tuple[subprocess.CompletedProcess[str], str]:
    """Execute the action's actual script with isolated input and output files."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "base.env").write_text(contents, encoding="utf-8")
        github_env = root / "github-env"
        github_env.touch()
        result = run_workflow_shell(
            [*BASH_STEP, "-c", load_base_action()["runs"]["steps"][0]["run"]],
            root,
            dict(os.environ, GITHUB_ENV=str(github_env)),
        )
        return result, github_env.read_text(encoding="utf-8")


class WorkflowActionsTest(unittest.TestCase):
    def assert_python_setup_is_shared(self, text: str) -> None:
        """Reject direct setup-python uses in workflow or action steps."""
        document = yaml.safe_load(text)
        steps = list(document.get("runs", {}).get("steps", []))
        for job in document.get("jobs", {}).values():
            steps.extend(job.get("steps", []))
        for step in steps:
            self.assertNotEqual(step.get("uses", "").split("@", 1)[0], "actions/setup-python")

    def assert_base_loading_is_shared(self, text: str) -> None:
        """Reject inline base exports outside the shared action."""
        self.assertNotIn('base.env >> "$GITHUB_ENV"', text)

    def assert_upstream_permissions_are_read_only(self, workflow: dict) -> None:
        """Reject write scopes at workflow or job level."""
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        for name, job in workflow["jobs"].items():
            permissions = job.get("permissions", {})
            if permissions != "read-all":
                self.assertIsInstance(permissions, dict, name)
                self.assertNotIn("write", permissions.values(), name)

    def test_links_job_checks_recorded_pulls_before_scan(self) -> None:
        """Fail on missing rows while still scanning, with no masked exit status."""
        workflow = load_upstream_workflow()
        self.assert_upstream_permissions_are_read_only(workflow)
        job = workflow["jobs"]["links"]
        steps = job["steps"]
        recorded, scan, warn, upload = steps[-4:]
        self.assertEqual(recorded["id"], "recorded")
        self.assertEqual(recorded["run"], "python3 scripts/upstream_conflicts.py --unrecorded")
        self.assertEqual(
            recorded["env"], {"FFMPEG_FORGEJO_LOGIN": "${{ vars.FFMPEG_FORGEJO_LOGIN }}"}
        )
        self.assertNotIn("if", recorded)
        self.assertEqual(steps[-5].get("uses"), "./.github/actions/setup-python")
        self.assertEqual((scan["id"], scan["if"]), ("links", "${{ !cancelled() }}"))
        for item in (job, *steps):
            self.assertNotIn("continue-on-error", item)
        found = "${{ !cancelled() && hashFiles('upstream-overlaps.txt') != '' }}"
        self.assertEqual((warn["if"], upload["if"]), (found, found))

    def test_links_job_uploads_the_warning_file(self) -> None:
        """Publish the overlap list with the pinned upload action and read-only permissions."""
        workflow = load_upstream_workflow()
        upload = workflow["jobs"]["links"]["steps"][-1]
        drift_upload = next(
            step
            for step in workflow["jobs"]["drift"]["steps"]
            if step.get("with", {}).get("name") == "upstream-drift"
        )
        self.assertEqual(upload["uses"], drift_upload["uses"])
        self.assertTrue(upload["uses"].startswith("actions/upload-artifact@"))
        self.assertEqual(
            upload["with"],
            {
                "name": "upstream-overlaps",
                "path": "upstream-overlaps.txt",
                "if-no-files-found": "error",
            },
        )
        planted = copy.deepcopy(workflow)
        planted["jobs"]["links"]["permissions"] = {"pull-requests": "write"}
        with self.assertRaisesRegex(AssertionError, "links"):
            self.assert_upstream_permissions_are_read_only(planted)

    def run_scan_step(self, root: Path, stub_rc: int) -> tuple[int, list[str]]:
        """Run the scan step with a python3 stub; return its status and the stub arguments."""
        steps = load_upstream_workflow()["jobs"]["links"]["steps"]
        scan = next(step for step in steps if step.get("id") == "links")
        stub, seen = root / "python3", root / "args"
        stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > args\nexit "$STUB_RC"\n', "utf-8")
        stub.chmod(0o700)
        env = dict(
            os.environ,
            PATH=f"{root}{os.pathsep}{os.environ['PATH']}",
            STUB_RC=str(stub_rc),
        )
        result = run_workflow_shell([*BASH_STEP, "-c", scan["run"]], root, env)
        return result.returncode, seen.read_text(encoding="utf-8").splitlines()

    @unittest.skipUnless(sys.platform == "linux", "the step needs GNU date")
    def test_scan_step_keeps_every_failure_red(self) -> None:
        """Pass findings (0) only; a crash (1) or a read error (2) fails the step."""
        for status in (0, 1, 2):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                before = datetime.now(UTC).date()
                rc, args = self.run_scan_step(Path(directory), status)
                after = datetime.now(UTC).date()
                self.assertEqual(rc, status)
                self.assertEqual(args[:3], ["scripts/upstream_links.py", "check", "--since"])
                since = date.fromisoformat(args[3]) + timedelta(days=7)
                self.assertIn(since, (before, after))
                self.assertEqual(args[4:], ["--warn-file", "upstream-overlaps.txt"])

    def test_warn_step_lists_every_entry(self) -> None:
        """Copy the findings to the job summary and annotate their number."""
        steps = load_upstream_workflow()["jobs"]["links"]["steps"]
        warn = next(step for step in steps if step.get("id") == "warn")
        entries = "1 2 alice same-files open\n1 3 bob same-files merged\n"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "upstream-overlaps.txt").write_text(entries, encoding="utf-8")
            summary = root / "summary"
            result = run_workflow_shell(
                [*BASH_STEP, "-c", warn["run"]],
                root,
                dict(os.environ, GITHUB_STEP_SUMMARY=str(summary)),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                summary.read_text(encoding="utf-8"),
                f"### New related upstream pull requests\n\n```text\n{entries}```\n",
            )
            self.assertTrue(
                result.stdout.startswith("::warning title=Upstream overlaps::2 report lines")
            )

    def run_filter_deps_step(self, root: Path, stub: str) -> tuple[int, str, str]:
        """Run the filter dependency step with a python3 stub; return status, log and summary."""
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/master.yml").read_text(encoding="utf-8")
        )
        steps = workflow["jobs"]["master"]["steps"]
        names = [step.get("id") for step in steps]
        self.assertEqual(names[-3:], ["fetch", "filter-deps", "apply"])
        self.assertEqual(steps[-1]["if"], "${{ !cancelled() && steps.fetch.outcome == 'success' }}")
        for item in (workflow["jobs"]["master"], *steps):
            self.assertNotIn("continue-on-error", item)
        self.assertNotIn("if", steps[-2])
        job_minutes = workflow["jobs"]["master"]["timeout-minutes"]
        self.assertLessEqual(steps[-2].get("timeout-minutes", job_minutes), job_minutes // 2)
        python3, summary = root / "python3", root / "summary"
        wanted = "scripts/filter_lib_deps.py --warn-file filter-deps.txt ffmpeg"
        guard = f'[ "$*" = "{wanted}" ] || exit 99'
        python3.write_text(f"#!/bin/sh\n{guard}\n{stub}\n", encoding="utf-8")
        python3.chmod(0o700)
        summary.touch()
        env = dict(
            os.environ,
            PATH=f"{root}{os.pathsep}{os.environ['PATH']}",
            GITHUB_STEP_SUMMARY=str(summary),
        )
        result = run_workflow_shell([*BASH_STEP, "-c", steps[-2]["run"]], root, env)
        return result.returncode, result.stdout, summary.read_text(encoding="utf-8")

    def test_filter_deps_step_warns_per_finding(self) -> None:
        """Each finding is one annotation and one summary line, and the step passes."""
        stub = 'printf "a libx: new gap, f.c:2 (g)\\nb liby: stale exception\\n" > "$3"'
        with tempfile.TemporaryDirectory() as directory:
            status, log, summary = self.run_filter_deps_step(Path(directory), stub)
        self.assertEqual(status, 0)
        self.assertEqual(
            log,
            "::warning title=Filter dependency::a libx: new gap, f.c:2 (g)\n"
            "::warning title=Filter dependency::b liby: stale exception\n",
        )
        self.assertIn("```text\na libx: new gap, f.c:2 (g)\nb liby: stale exception\n```", summary)

    def test_filter_deps_step_is_silent_when_clean_and_red_on_failure(self) -> None:
        """No findings leave no trace; a crash (1) or an input error (2) fails the step."""
        for wanted in (0, 1, 2):
            with self.subTest(status=wanted), tempfile.TemporaryDirectory() as directory:
                result = self.run_filter_deps_step(Path(directory), f"exit {wanted}")
                self.assertEqual(result, (wanted, "", ""))

    def test_drift_job_stays_red_on_series_drift(self) -> None:
        """A changed record or a failed comparison ends the drift job with exit 1."""
        steps = load_upstream_workflow()["jobs"]["drift"]["steps"]
        self.assertEqual(steps[-1]["run"], "exit 1")
        self.assertEqual(
            steps[-1]["if"],
            "${{ !cancelled() && (steps.patch.outputs.changed == 'true'"
            " || steps.drift.outcome == 'failure') }}",
        )

    def test_overlap_job_timeout_tracks_scan_budget(self) -> None:
        """Fit the recorded pull check and the scan budget inside the job timeout."""
        workflow = load_upstream_workflow()
        job = workflow["jobs"]["links"]
        self.assertNotIn("needs", job)
        self.assertEqual(
            job["timeout-minutes"] * 60,
            upstream_forge.SCAN_BUDGET_SECONDS + OVERLAP_JOB_OVERHEAD_SECONDS,
        )
        recorded = next(step for step in job["steps"] if step.get("id") == "recorded")
        self.assertEqual(recorded.get("timeout-minutes"), 30)
        self.assertLessEqual(
            upstream_forge.SCAN_BUDGET_SECONDS
            + upstream_forge.REQUEST_TIMEOUT
            + recorded["timeout-minutes"] * 60,
            job["timeout-minutes"] * 60,
        )

    def test_scan_budget_covers_candidate_cap_at_measured_ci_pace(self) -> None:
        """Size SCAN_BUDGET_SECONDS to cover the candidate cap at the measured CI pace."""
        manifest = json.loads((ROOT / "upstream-contributions.json").read_text(encoding="utf-8"))
        open_targets = sum(1 for row in manifest["contributions"] if row["state"] == "open")
        # The list pages and one closing read; lost pages are not part of the bound.
        pre_plan = open_targets + upstream_forge.MAX_PULL_PAGES + 1
        listings = open_targets + upstream_forge.MAX_CANDIDATES
        need = pre_plan * CI_PRE_PLAN_SECONDS + listings * CI_FILE_LISTING_SECONDS
        usable = (
            upstream_forge.SCAN_BUDGET_SECONDS
            - upstream_forge.REQUEST_TIMEOUT
            - upstream_forge.REQUEST_PAUSE_SECONDS
        )
        self.assertGreaterEqual(
            usable,
            BUDGET_HEADROOM * need,
            f"usable={usable:.1f}s < {BUDGET_HEADROOM} * need ({need:.2f}s) for N={open_targets}",
        )

    def test_required_checks_report_on_merge_groups(self) -> None:
        """A required check without a merge_group run would block the merge queue."""
        required = required_contexts()
        self.assertTrue(required)
        texts = [
            path.read_text(encoding="utf-8")
            for path in sorted((ROOT / ".github/workflows").glob("*.yml"))
        ]
        self.assertEqual(required - merge_group_contexts(texts), set())

    def test_planted_merge_group_gaps_are_found(self) -> None:
        """A missing trigger and a branch filter both leave the check unreported."""
        jobs = "jobs:\n  one:\n    name: gate\n"
        for trigger, expected in (
            ("'on':\n  merge_group:\n", {"gate"}),
            ("'on':\n  merge_group:\n    types: [checks_requested]\n", {"gate"}),
            ("'on':\n  merge_group:\n    types: []\n", set()),
            ("'on':\n  push:\n", set()),
            ("'on':\n  merge_group:\n    branches: [other]\n", set()),
        ):
            with self.subTest(trigger=trigger):
                self.assertEqual(merge_group_contexts([trigger + jobs]), expected)

    def test_planted_job_that_a_merge_group_can_skip_is_found(self) -> None:
        """A skipped job counts as passed, so its check would let a broken group through."""
        head = "'on':\n  merge_group:\njobs:\n  one:\n    name: gate\n"
        for extra, expected in (
            ("    if: ${{ !cancelled() }}\n", {"gate"}),
            ("    if: ${{ always() }}\n", {"gate"}),
            ("    if: github.event_name == 'pull_request'\n", set()),
            ("    if: false\n", set()),
            ("    if: true\n", {"gate"}),
            ("    needs: scope\n", set()),
            ("    needs: scope\n    if: true\n", set()),
            ("    needs: scope\n    if: ${{ always() }}\n", {"gate"}),
            ("    needs: scope\n    if: ${{ !cancelled() }}\n", {"gate"}),
        ):
            with self.subTest(extra=extra):
                self.assertEqual(merge_group_contexts([head + extra]), expected)

    def test_scope_step_runs_everything_outside_pull_requests(self) -> None:
        """Only a pull request narrows the series gates; a merge group runs all of them."""
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/series.yml").read_text(encoding="utf-8")
        )
        steps = workflow["jobs"]["scope"]["steps"]
        script = next(step["run"] for step in steps if step.get("id") == "scope")
        with tempfile.TemporaryDirectory() as folder:
            stub = Path(folder) / "python3"
            stub.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
            stub.chmod(0o755)
            for event, full in (("merge_group", True), ("push", True), ("pull_request", False)):
                environment = {
                    "PATH": f"{folder}:{os.environ['PATH']}",
                    "EVENT_NAME": event,
                    "BASE_SHA": "base",
                    "HEAD_SHA": "head",
                    "GITHUB_OUTPUT": "output",
                    "GITHUB_STEP_SUMMARY": "summary",
                }
                with self.subTest(event=event):
                    done = run_workflow_shell([*BASH_STEP, "-c", script], ROOT, environment)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual("--full" in done.stdout, full, done.stdout)

    def test_python_setup_has_single_owner(self) -> None:
        """Only the Python composite action may use actions/setup-python directly."""
        for path in github_yaml_files():
            if path != PYTHON_ACTION:
                with self.subTest(path=path.relative_to(ROOT)):
                    self.assert_python_setup_is_shared(path.read_text(encoding="utf-8"))

    def test_base_loading_has_single_owner(self) -> None:
        """Only load-base may export the pinned base inline."""
        for path in github_yaml_files():
            if path != BASE_ACTION:
                with self.subTest(path=path.relative_to(ROOT)):
                    self.assert_base_loading_is_shared(path.read_text(encoding="utf-8"))

    def test_planted_raw_python_setup_is_rejected(self) -> None:
        """Reject planted raw setup-python steps in workflows and composites."""
        for fixture in (
            "jobs:\n  build:\n    steps:\n      - uses: actions/setup-python@planted\n",
            "runs:\n  using: composite\n  steps:\n    - uses: actions/setup-python@planted\n",
        ):
            with self.subTest(fixture=fixture), self.assertRaises(AssertionError):
                self.assert_python_setup_is_shared(fixture)

    def test_planted_inline_base_export_is_rejected(self) -> None:
        """Reject a planted inline copy of the base export."""
        fixture = f"jobs:\n  build:\n    steps:\n      - run: {BASE_EXPORT}\n"
        with self.assertRaises(AssertionError):
            self.assert_base_loading_is_shared(fixture)

    def test_load_base_action_contract(self) -> None:
        """The composite action runs exactly the pinned-base grep under bash."""
        action = load_base_action()
        self.assertEqual(action["name"], "Load the pinned base")
        self.assertEqual(
            action["runs"],
            {"using": "composite", "steps": [{"shell": "bash", "run": BASE_EXPORT}]},
        )

    def test_load_base_exports_only_pinned_keys(self) -> None:
        """Export all three pinned values while excluding unrelated variables."""
        expected = (
            "FFMPEG_REMOTE=https://example.invalid/ffmpeg.git\n"
            "FFMPEG_TAG=n8.0\nFFMPEG_COMMIT=abc123\n"
        )
        result, exported = run_load_base(expected + "FOO=1\nFFMPEG_TAG_EXTRA=excluded\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(exported, expected)

    def test_load_base_without_pinned_keys_fails(self) -> None:
        """No pinned keys yield grep rc 1, which must fail the step."""
        result, exported = run_load_base("FOO=1\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(exported, "")


if __name__ == "__main__":
    unittest.main()
