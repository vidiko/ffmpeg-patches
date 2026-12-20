# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Keep shared workflow setup in its composite actions."""

from __future__ import annotations

import copy
import json
import os
import shlex
import subprocess  # nosec B404 - local workflow shells run against fixtures.
import tempfile
import unittest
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
# Overhead for setup, the recorded pull check, patch generation and upload.
OVERLAP_JOB_OVERHEAD_SECONDS = 600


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

    def assert_links_shell_reports_status(self, setup: str, scan: dict) -> None:
        """Check capture, scan statuses and failure when stdout cannot be saved."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / "scan.sh"
            script.write_text('printf "scan output\\n"\nexit "$SCAN_RC"\n', encoding="utf-8")
            output = root / "github-output"
            subprocess.run(  # nosec B603 B607 - local workflow setup writes the fixture shell.
                [*BASH_STEP, "-c", setup],
                cwd=root,
                timeout=10,
                check=True,
            )
            shell = shlex.split(scan["shell"].format(script.name))
            for scan_rc, capture in ((0, True), (1, True), (2, True), (1, False)):
                with self.subTest(scan_rc=scan_rc, capture=capture):
                    output.write_text("", encoding="utf-8")
                    runner_temp = root if capture else root / "missing"
                    env = dict(
                        os.environ,
                        GITHUB_OUTPUT=str(output),
                        RUNNER_TEMP=str(runner_temp),
                        SCAN_RC=str(scan_rc),
                    )
                    result = run_workflow_shell(shell, root, env)
                    rc = scan_rc if capture else 2
                    self.assertEqual((result.returncode, result.stdout), (rc, "scan output\n"))
                    self.assertEqual(output.read_text(encoding="utf-8"), f"rc={rc}\n")
                    if capture:
                        self.assertEqual(
                            (runner_temp / "links-check.txt").read_text(encoding="utf-8"),
                            result.stdout,
                        )

    def test_links_job_checks_recorded_pulls_before_scan(self) -> None:
        """Fail on missing rows while still scanning and refreshing only for overlaps."""
        workflow = load_upstream_workflow()
        self.assert_upstream_permissions_are_read_only(workflow)
        job = workflow["jobs"]["links"]
        steps = job["steps"]
        command = "python3 scripts/upstream_conflicts.py --unrecorded"
        checks = [step for step in steps if step.get("run") == command]
        self.assertEqual(len(checks), 1)
        recorded = checks[0]
        at = steps.index(recorded)
        self.assertGreater(at, 0)
        self.assertEqual(steps[at - 1].get("uses"), "./.github/actions/setup-python")
        capture, scan, refresh = steps[at + 1], steps[at + 2], steps[at + 3]
        self.assertEqual(recorded["id"], "recorded")
        self.assertEqual(recorded["name"], "Check that every own open pull request is recorded")
        self.assertEqual(
            recorded["env"], {"FFMPEG_FORGEJO_LOGIN": "${{ vars.FFMPEG_FORGEJO_LOGIN }}"}
        )
        self.assertNotIn("if", recorded)
        self.assertNotIn("continue-on-error", job)
        for step in steps:
            if step is not scan:
                self.assertNotIn("continue-on-error", step)
        self.assertEqual(capture["name"], "Prepare the overlap scan shell")
        self.assertEqual(scan["id"], "links")
        self.assertIs(scan["continue-on-error"], True)
        for step in (capture, scan):
            self.assertEqual(step.get("if"), "${{ !cancelled() }}")
        self.assertEqual(refresh["id"], "refresh")
        self.assertEqual(refresh["if"], "${{ !cancelled() && steps.links.outputs.rc == '1' }}")
        self.assertEqual(steps[-1]["name"], "Fail unless the overlaps were routine")

    def test_links_job_saves_check_and_uploads_refresh_patch(self) -> None:
        """Refresh only after overlaps and publish the patch with read-only permissions."""
        workflow = load_upstream_workflow()
        self.assert_upstream_permissions_are_read_only(workflow)
        steps = workflow["jobs"]["links"]["steps"]
        capture, scan, refresh, upload, gate = steps[-5:]
        self.assertEqual(scan["id"], "links")
        self.assertEqual(scan["run"], "python3 scripts/upstream_links.py check")
        self.assertIs(scan["continue-on-error"], True)
        self.assert_links_shell_reports_status(capture["run"], scan)
        self.assertEqual(refresh["id"], "refresh")
        self.assertEqual(refresh["if"], "${{ !cancelled() && steps.links.outputs.rc == '1' }}")
        self.assertNotIn("continue-on-error", refresh)
        self.assertEqual(
            gate["if"],
            "${{ !cancelled() && steps.links.outcome == 'failure'"
            " && steps.refresh.outcome != 'success' }}",
        )
        self.assertEqual(gate["run"], "exit 1")
        self.assertIn("python3 scripts/upstream_refresh.py run", refresh["run"])
        self.assertIn('--check-output "$RUNNER_TEMP/links-check.txt"', refresh["run"])
        self.assertIn("--patch-out upstream-overlaps.patch", refresh["run"])
        self.assertIn('"$GITHUB_STEP_SUMMARY"', refresh["run"])
        self.assertEqual(
            upload["if"], "${{ !cancelled() && hashFiles('upstream-overlaps.patch') != '' }}"
        )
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
                "path": "upstream-overlaps.patch",
                "if-no-files-found": "error",
            },
        )
        planted = copy.deepcopy(workflow)
        planted["jobs"]["links"]["permissions"] = {"pull-requests": "write"}
        with self.assertRaisesRegex(AssertionError, "links"):
            self.assert_upstream_permissions_are_read_only(planted)

    def test_refresh_step_summarizes_only_a_new_patch(self) -> None:
        """Run refresh with a stub and verify its exit status and exact summary."""
        steps = load_upstream_workflow()["jobs"]["links"]["steps"]
        refresh = next(step for step in steps if step.get("id") == "refresh")
        patch_text = "--- a/manifest\n+++ b/manifest\n@@ -1 +1 @@\n-old\n+new\n"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stub = root / "python3"
            stub.write_text(
                '#!/bin/sh\nif [ "$STUB_PATCH" = 1 ]; then\n'
                '  printf "%s" "$STUB_PATCH_TEXT" > upstream-overlaps.patch\n'
                'fi\nexit "$STUB_RC"\n',
                encoding="utf-8",
            )
            stub.chmod(0o700)
            summary = root / "summary"
            patch_path = root / "upstream-overlaps.patch"
            env = dict(
                os.environ,
                PATH=f"{root}{os.pathsep}{os.environ['PATH']}",
                GITHUB_STEP_SUMMARY=str(summary),
                RUNNER_TEMP=directory,
                STUB_PATCH_TEXT=patch_text,
            )
            for patch, rc in ((1, 0), (1, 1), (1, 3), (0, 1), (0, 2)):
                with self.subTest(patch=patch, rc=rc):
                    summary.write_bytes(b"")
                    patch_path.unlink(missing_ok=True)
                    result = run_workflow_shell(
                        [*BASH_STEP, "-c", refresh["run"]],
                        root,
                        dict(env, STUB_PATCH=str(patch), STUB_RC=str(rc)),
                    )
                    expected = (
                        f"### Upstream overlap patch\n\n```diff\n{patch_text}```\n" if patch else ""
                    )
                    self.assertEqual(result.returncode, rc, result.stderr)
                    self.assertEqual(summary.read_bytes(), expected.encode("ascii"))
                    warned = "::warning title=Upstream overlaps::" in result.stdout
                    self.assertEqual(warned, rc == 0)

    def test_overlap_job_timeout_tracks_scan_budget(self) -> None:
        """Fit the recorded pull check and both scan budgets inside the job timeout."""
        workflow = load_upstream_workflow()
        job = workflow["jobs"]["links"]
        self.assertNotIn("needs", job)
        self.assertEqual(
            job["timeout-minutes"] * 60,
            2 * upstream_forge.SCAN_BUDGET_SECONDS + OVERLAP_JOB_OVERHEAD_SECONDS,
        )
        recorded = next(step for step in job["steps"] if step.get("id") == "recorded")
        self.assertEqual(recorded.get("timeout-minutes"), 5)
        self.assertLessEqual(
            2 * (upstream_forge.SCAN_BUDGET_SECONDS + upstream_forge.REQUEST_TIMEOUT)
            + recorded["timeout-minutes"] * 60,
            job["timeout-minutes"] * 60,
        )

    def test_scan_budget_covers_candidate_cap_at_measured_ci_pace(self) -> None:
        """Size SCAN_BUDGET_SECONDS to cover the candidate cap at the measured CI pace."""
        manifest = json.loads((ROOT / "upstream-contributions.json").read_text(encoding="utf-8"))
        open_targets = sum(1 for row in manifest["contributions"] if row["state"] == "open")
        pre_plan = open_targets + upstream_forge.MAX_PULL_PAGES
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
