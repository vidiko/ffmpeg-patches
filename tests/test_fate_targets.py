# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Exercise FATE target selection with a stub make executable."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import yaml

from scripts import fate_targets

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "series.yml"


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

    def test_workflow_uses_helper(self) -> None:
        """Require the no-sample FATE step to use the helper without a name filter."""
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        steps = workflow["jobs"]["apply-build"]["steps"]
        step = next(
            steps[index]
            for index in range(len(steps))
            if steps[index].get("name") == "Run the FATE tests that need no samples"
        )
        self.assertEqual(step["working-directory"], "build")
        self.assertIn("mapfile -t targets < <(python3 ../scripts/fate_targets.py .)", step["run"])
        self.assertNotIn("grep", step["run"])
        self.assertNotIn("fate-", step["run"])
