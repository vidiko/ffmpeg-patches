# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Exercise FATE target selection with a stub make executable."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess  # nosec B404 - fixed Bash argv, temporary workflow fixtures, explicit timeout.
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import yaml

from scripts import fate_targets

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "series.yml"
WORKFLOW_TARGETS = ("fate-zeta", "fate-filter-scale_cuda-bgra-nv12", "fate-hwdevice", "fate-alpha")
# The four-target run catches a single negative-offset slice that passes the
# 4000-target run. The step-line test rejects every other change to the step's
# commands outside the make line.
WORKFLOW_TARGET_COUNT = 4000
WORKFLOW_STEP_LINES = (
    "mapfile -t targets < <(python3 ../scripts/fate_targets.py .)",
    'if [ "${#targets[@]}" -eq 0 ]; then',
    'echo "::error::FFmpeg listed no FATE target"',
    "exit 1",
    "fi",
    'echo "FATE targets: ${#targets[@]}" | tee -a "$GITHUB_STEP_SUMMARY"',
    None,
)


def fate_workflow_step() -> dict[str, str]:
    """Load the no-sample FATE step from the series workflow."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["apply-build"]["steps"]
    return next(
        steps[index]
        for index in range(len(steps))
        if steps[index].get("name") == "Run the FATE tests that need no samples"
    )


class FateTargetsTest(unittest.TestCase):
    def run_with_make(self, body: str) -> tuple[int, str, str]:
        """Run the helper with a temporary build path and only the stub on PATH."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build = root / "ffmpeg build"
            build.mkdir()
            make = root / "make"
            make.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
            make.chmod(0o700)
            out, err = io.StringIO(), io.StringIO()
            with (
                unittest.mock.patch.dict(os.environ, {"PATH": str(root)}),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                status = fate_targets.main([str(build)])
            return status, out.getvalue(), err.getvalue()

    def test_upstream_set_excludes_hardware_and_preserves_order(self) -> None:
        """Exclude hardware and status lines while keeping first occurrences in order."""
        status, out, err = self.run_with_make(
            r"""
test "$1" = -s && test "$2" = -C && test -d "$3" && test "$4" = fate-list || exit 2
printf '%s\n' 'building fate-unused' fate-zeta
if [ "$5" != FATE_HW-yes= ]; then
    printf 'GEN\ttests/pixfmts.mak\n'
    printf '%s\n' fate-filter-scale_cuda-bgra-nv12 fate-filter-hqdn3d-vulkan \
        fate-hwcontext-cuda fate-hwdevice
fi
printf '%s\n' fate-alpha fate-zeta"""
        )
        self.assertEqual(status, 0, err)
        self.assertNotIn("fate-filter-scale_cuda-bgra-nv12", out)
        self.assertEqual(out, "fate-zeta\nfate-alpha\n")
        self.assertEqual(err, "")

    def test_single_target(self) -> None:
        """Print a single target even when make omits the final newline."""
        self.assertEqual(self.run_with_make("printf %s fate-one"), (0, "fate-one\n", ""))

    def test_failed_make(self) -> None:
        """Report make's exit and diagnostic without printing partial targets."""
        status, out, err = self.run_with_make(
            "printf '%s\\n' fate-partial; printf '%s\\n' 'broken makefile' >&2; exit 7"
        )
        self.assertEqual((status, out), (1, ""))
        self.assertIn("make fate-list failed (exit 7): broken makefile", err)

    def test_empty_list(self) -> None:
        """Reject a successful listing that only contains a make status line."""
        status, out, err = self.run_with_make("printf 'GEN\\ttests/pixfmts.mak\\n'")
        self.assertEqual((status, out), (1, ""))
        self.assertIn("listed no FATE target", err)

    def test_timeout(self) -> None:
        """Report a make deadline as a failure with no partial output."""
        with unittest.mock.patch.object(fate_targets, "MAKE_TIMEOUT_SECONDS", 0.1):
            status, out, err = self.run_with_make("printf '%s\\n' fate-partial; exec /bin/sleep 10")
        self.assertEqual((status, out), (1, ""))
        self.assertIn("make fate-list timed out", err)

    def run_workflow_step(
        self, root: Path, targets: tuple[str, ...], *, make_exit_status: int = 0
    ) -> subprocess.CompletedProcess[str]:
        """Run the no-sample FATE step with a strict helper stub and log make calls."""
        step = fate_workflow_step()
        self.assertEqual(step["working-directory"], "build")
        scripts = root / "scripts"
        scripts.mkdir()
        output = "\n".join(targets) + ("\n" if targets else "")
        (scripts / "fate_targets.py").write_text(
            f"""import sys

if sys.argv[1:] != ["."]:
    print("expected build directory .", file=sys.stderr)
    raise SystemExit(2)
print({output!r}, end="")
""",
            encoding="utf-8",
        )
        build = root / step["working-directory"]
        build.mkdir()
        bin_dir = root / "bin"
        bin_dir.mkdir()
        make = bin_dir / "make"
        make.write_text(
            f"""#!{sys.executable}
import json
import os
import sys
from pathlib import Path

with Path(os.environ["MAKE_ARGUMENTS"]).open("a", encoding="utf-8") as log:
    print(json.dumps(sys.argv[1:]), file=log)
status = int(os.environ["MAKE_EXIT_STATUS"])
if status:
    print("make: *** [fate-zeta] Error", status)
raise SystemExit(status)
""",
            encoding="utf-8",
        )
        make.chmod(0o700)
        env = {
            **os.environ,
            "PATH": os.pathsep.join((str(bin_dir), os.environ.get("PATH", os.defpath))),
            "GITHUB_STEP_SUMMARY": str(root / "summary.txt"),
            "MAKE_ARGUMENTS": str(root / "make-args.txt"),
            "MAKE_EXIT_STATUS": str(make_exit_status),
        }
        return subprocess.run(  # nosec B603 B607 - Bash runs the checked-in FATE step in a fixture.
            ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
            cwd=build,
            env=env,
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )

    def test_workflow_make_line_passes_whole_target_array(self) -> None:
        """Require one whole-array argument directly after make's -k option."""
        run = fate_workflow_step()["run"]
        make_calls = list(
            re.finditer(r"^[ \t]*make[ \t]+.*?(?<!\S)-k(?=[ \t]|$)(.*)$", run, re.MULTILINE)
        )
        self.assertEqual(len(make_calls), 1)
        make_call = make_calls[0]
        whole_array = '"${targets[@]}"'
        self.assertRegex(make_call[1], rf"^[ \t]+{re.escape(whole_array)}(?=[ \t]|$)")
        make_line = make_call[0]
        self.assertEqual(make_line.count(whole_array), 1)
        self.assertNotRegex(make_line.replace(whole_array, "", 1), r"\btargets\b")

    def test_workflow_step_runs_only_known_lines(self) -> None:
        """Require the known FATE commands in order, with a placeholder for make."""
        run_lines = fate_workflow_step()["run"].splitlines()
        lines: list[str | None] = []
        for index in range(len(run_lines)):
            line = run_lines[index].strip()
            if line:
                lines.append(None if line.split(maxsplit=1)[0] == "make" else line)
        self.assertEqual(tuple(lines), WORKFLOW_STEP_LINES)

    @unittest.skipUnless(shutil.which("bash"), "bash is required to run the FATE workflow step")
    def test_workflow_passes_all_targets_to_make(self) -> None:
        """Pass every helper target to one make call in order and report the count."""
        for count in (len(WORKFLOW_TARGETS), WORKFLOW_TARGET_COUNT):
            targets = WORKFLOW_TARGETS + tuple(
                f"fate-gen-{index:04d}" for index in range(count - len(WORKFLOW_TARGETS))
            )
            with self.subTest(count=count), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                result = self.run_workflow_step(root, targets)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                make_args = root / "make-args.txt"
                self.assertTrue(make_args.is_file(), "FATE step did not call make")
                calls = make_args.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(calls), 1)
                arguments = json.loads(calls[0])
                if arguments[:1] == ["-j"]:
                    arguments[:2] = ["".join(arguments[:2])]
                self.assertEqual(arguments[1:], ["-k", *targets])
                self.assertRegex(arguments[0], r"^-j[0-9]+$")
                summary = (root / "summary.txt").read_text(encoding="utf-8")
                self.assertEqual(summary.splitlines(), [f"FATE targets: {count}"])

    @unittest.skipUnless(shutil.which("bash"), "bash is required to run the FATE workflow step")
    def test_workflow_fails_when_make_fails(self) -> None:
        """Return a failure after one unsuccessful make call."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = self.run_workflow_step(root, WORKFLOW_TARGETS, make_exit_status=2)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            make_args = root / "make-args.txt"
            self.assertTrue(make_args.is_file(), "FATE step did not call make")
            calls = make_args.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(calls), 1)

    @unittest.skipUnless(shutil.which("bash"), "bash is required to run the FATE workflow step")
    def test_workflow_rejects_empty_target_list(self) -> None:
        """Report an empty helper listing before calling make."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = self.run_workflow_step(root, ())
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("::error::FFmpeg listed no FATE target", result.stdout.splitlines())
            self.assertFalse((root / "make-args.txt").exists())
