# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Unit tests for scripts/vulkan_validate_run.py and its caller wiring."""

from __future__ import annotations

import os
import signal
import subprocess  # nosec B404 - test fixture spawns runner subprocesses with explicit argv.
import sys
import tempfile
import unittest
import unittest.mock
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

from scripts import measure_hqdn3d, vulkan_validate_run
from tests import helpers

ROOT = Path(__file__).resolve().parent.parent

LAUNCHER = (
    "import os, resource, sys; "
    "resource.setrlimit(resource.RLIMIT_NOFILE, (int(sys.argv[1]), int(sys.argv[2]))); "
    "os.execv(sys.executable, "
    "[sys.executable, '-B', 'scripts/vulkan_validate_run.py', *sys.argv[3:]])"
)
WRITE_SOFT_LIMIT = (
    "import pathlib, resource, sys; "
    "soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE); "
    "pathlib.Path(sys.argv[1]).write_text(str(soft), encoding='utf-8')"
)
WRITE_MARKER = "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('ran', encoding='utf-8')"
SEGFAULT_CHILD = (
    "import os, signal\n"
    "try:\n"
    "    import resource\n"
    "    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
    "except (ImportError, OSError, ValueError):\n"
    "    pass\n"
    "os.kill(os.getpid(), signal.SIGSEGV)\n"
)

OPTION_SYNTAX_TRUE_SPECS = (
    "vulkan=vk,debug=validate",
    "vulkan=vk,layers=VK_LAYER_KHRONOS_validation",
    "vulkan=vk:0,debug='validate'",
    "vulkan:0,debug='validate'",
    "vulkan=vk:0,debug=valid\\ate",
    "vulkan=vk:0,DEBUG=validate",
    "vulkan=vk:0, debug = validate",
    "vulkan=vk:0,debug=0,debug=validate",
    "vulkan=vk:0,layers='VK_LAYER_A+VK_LAYER_KHRONOS_validation'",
)
OPTION_SYNTAX_FALSE_SPECS = (
    "vulkan=vk:0,debug=validate,debug=0",
    "vulkan=vk:0,debug='validate,x'",
    "vulkan=vk:0,x='a,debug=validate'",
    "vulkan=vk:0,debug=\\'validate\\'",
    "vulkan,debug=validate",
    "vulkan=vk@src",
    "vulkan=vk:0,debug",
    "vulkan=vk:0,debug=validate,junk",
    "vulkan=vk:0,=validate",
    "Vulkan=vk:0,debug=validate",
    "vulkan=vk",
)


class VulkanValidateRunTests(unittest.TestCase):
    """Positive, negative, boundary, CLI, and wiring tests for vulkan_validate_run."""

    def _require_nofile_limit(self) -> None:
        """Skip when POSIX RLIMIT_NOFILE or an 8192 hard limit is unavailable."""
        if vulkan_validate_run.resource is None:
            self.skipTest("RLIMIT_NOFILE is POSIX only")
        _, hard = vulkan_validate_run.resource.getrlimit(vulkan_validate_run.resource.RLIMIT_NOFILE)
        if hard != vulkan_validate_run.resource.RLIM_INFINITY and hard < 8192:
            self.skipTest(f"current RLIMIT_NOFILE hard limit {hard} is below 8192")

    def _run_with_limits(
        self, soft: int, hard: int, *runner_args: str
    ) -> subprocess.CompletedProcess[str]:
        """Launch vulkan_validate_run.py in a child with RLIMIT_NOFILE set to (soft, hard)."""
        cmd = [sys.executable, "-c", LAUNCHER, str(soft), str(hard), *runner_args]
        return subprocess.run(  # nosec B603 - test fixture runs local launcher argv without shell.
            cmd,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def _run_cli(self, *runner_args: str) -> subprocess.CompletedProcess[str]:
        """Run vulkan_validate_run.py in a child process with a sufficient open-file limit."""
        if vulkan_validate_run.resource is not None:
            _, hard = vulkan_validate_run.resource.getrlimit(
                vulkan_validate_run.resource.RLIMIT_NOFILE
            )
            if hard == vulkan_validate_run.resource.RLIM_INFINITY or hard >= 8192:
                return self._run_with_limits(8192, 8192, *runner_args)
        cmd = [sys.executable, "-B", "scripts/vulkan_validate_run.py", *runner_args]
        return subprocess.run(  # nosec B603 - test fixture runs local runner script without shell.
            cmd,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_t1_raises_soft_limit_to_hard(self) -> None:
        """Soft 1024 and hard 8192 raises the child soft limit to 8192 and exits 0."""
        self._require_nofile_limit()
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "soft.txt"
            res = self._run_with_limits(
                1024, 8192, "--", sys.executable, "-B", "-c", WRITE_SOFT_LIMIT, str(marker)
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(int(marker.read_text(encoding="utf-8")), 8192)

    def test_t2_refuses_when_hard_limit_below_need(self) -> None:
        """Soft 1024 and hard 1024 exits 78 without starting the child and names the remedy."""
        self._require_nofile_limit()
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "soft.txt"
            res = self._run_with_limits(
                1024, 1024, "--", sys.executable, "-B", "-c", WRITE_SOFT_LIMIT, str(marker)
            )
            self.assertEqual(res.returncode, 78)
            self.assertTrue(res.stderr.startswith("vulkan_validate_run: "), res.stderr)
            for expected in ("RLIMIT_NOFILE", "1024", "4096", vulkan_validate_run.ISSUE_URL):
                self.assertIn(expected, res.stderr)
            self.assertFalse(marker.exists())

    def test_t3_boundary_at_hard_limit_2048(self) -> None:
        """Soft 1024 and hard 2048 with --need 2048 raises soft to 2048 and exits 0."""
        self._require_nofile_limit()
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "soft.txt"
            res = self._run_with_limits(
                1024,
                2048,
                "--need",
                "2048",
                "--",
                sys.executable,
                "-B",
                "-c",
                WRITE_SOFT_LIMIT,
                str(marker),
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(int(marker.read_text(encoding="utf-8")), 2048)

    def test_t3_boundary_above_hard_limit_2049(self) -> None:
        """Soft 1024 and hard 2048 with --need 2049 exits 78 without starting the child."""
        self._require_nofile_limit()
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "soft.txt"
            res = self._run_with_limits(
                1024,
                2048,
                "--need",
                "2049",
                "--",
                sys.executable,
                "-B",
                "-c",
                WRITE_SOFT_LIMIT,
                str(marker),
            )
            self.assertEqual(res.returncode, 78)
            self.assertFalse(marker.exists())

    def test_t4_timeout_returns_124(self) -> None:
        """Runner exits 124 after --timeout 1, passing --need 1 to run at any hard limit."""
        try:
            res = self._run_cli(
                "--need",
                "1",
                "--timeout",
                "1",
                "--",
                sys.executable,
                "-B",
                "-c",
                "import time; time.sleep(30)",
            )
        except subprocess.TimeoutExpired as exc:
            self.fail(f"runner exceeded outer subprocess timeout: {exc}")
        else:
            self.assertEqual(res.returncode, 124)
            self.assertIn("timeout", res.stderr.lower())
            self.assertIn("1", res.stderr)

    def test_t5_exit_signal_and_not_started_statuses(self) -> None:
        """Runner maps exit 5, SIGSEGV 139, and missing 127, with --need 1 for any hard limit."""
        five = self._run_cli("--need", "1", "--", sys.executable, "-B", "-c", "raise SystemExit(5)")
        self.assertEqual(five.returncode, 5)
        if hasattr(signal, "SIGSEGV") and vulkan_validate_run.resource is not None:
            segv = self._run_cli("--need", "1", "--", sys.executable, "-B", "-c", SEGFAULT_CHILD)
            self.assertEqual(segv.returncode, 139)
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing-ffmpeg-binary"
            not_started = self._run_cli("--need", "1", "--", str(missing))
            self.assertEqual(not_started.returncode, 127)
            self.assertIn("missing-ffmpeg-binary", not_started.stderr)

    def test_t6_usage_errors_return_2_without_starting_child(self) -> None:
        """Missing '--', empty command, --need 0, and --timeout 0 exit 2 and start no child."""
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "marker.txt"
            child = [sys.executable, "-B", "-c", WRITE_MARKER, str(marker)]
            cases = [
                child,
                ["--"],
                ["--need", "0", "--", *child],
                ["--timeout", "0", "--", *child],
            ]
            for argv in cases:
                res = self._run_cli(*argv)
                self.assertEqual(res.returncode, 2, f"argv={argv!r} stderr={res.stderr!r}")
                self.assertIn("usage:", res.stderr.lower())
                self.assertFalse(marker.exists())

    def test_t7_validation_requested(self) -> None:
        """validation_requested with empty env matches Vulkan debug 1..3/names and layers=."""
        true_specs = (
            "vulkan=vk:0,debug=validate",
            "vulkan=vk:0,debug=1",
            "vulkan:0,debug=validate",
            "vulkan=vk:0,debug=printf",
            "vulkan=vk:0,debug=2",
            "vulkan=vk:0,debug=practices",
            "vulkan=vk:0,debug=3",
            "vulkan=vk:0,debug=0,layers=VK_LAYER_KHRONOS_validation",
            "vulkan=vk:0,layers=VK_LAYER_A+VK_LAYER_KHRONOS_validation",
        )
        for spec in true_specs:
            self.assertTrue(
                vulkan_validate_run.validation_requested(
                    ["ffmpeg", "-init_hw_device", spec], env={}
                ),
                spec,
            )
        false_argvs = [
            ["ffmpeg", "-init_hw_device", "vulkan=vk:0"],
            ["ffmpeg", "-init_hw_device", "vulkan=vk:0,debug=0"],
            ["ffmpeg", "-init_hw_device", "vulkan=vk:0,debug=4"],
            ["ffmpeg", "-init_hw_device", "vulkan=vk:0,debug=validated"],
            ["ffmpeg", "-init_hw_device", "vulkan=vk:0,layers=VK_LAYER_KHRONOS_validation_x"],
            ["ffmpeg", "-init_hw_device", "vulkan=vk:0,layers=vk_layer_khronos_validation"],
            ["ffmpeg", "-init_hw_device", "cuda=cu:0,debug=validate"],
            ["ffmpeg", "-init_hw_device"],
            ["ffmpeg", "-init_hw_device", "vulkan=vk:0", "-vf", "hqdn3d=debug=validate"],
        ]
        for argv in false_argvs:
            self.assertFalse(vulkan_validate_run.validation_requested(argv, env={}), repr(argv))

    def test_t8_guard_argv(self) -> None:
        """guard_argv checks argv and explicit or inherited env, skips plain, and propagates."""
        valid_argv = ["ffmpeg", "-init_hw_device", "vulkan=vk:0,debug=validate"]
        plain_argv = ["ffmpeg", "-init_hw_device", "vulkan=vk:0"]
        layer_env = {"VK_INSTANCE_LAYERS": "VK_LAYER_KHRONOS_validation"}
        with unittest.mock.patch.object(
            vulkan_validate_run, "ensure_nofile", return_value=8192
        ) as mocked:
            vulkan_validate_run.guard_argv(plain_argv, env={})
            mocked.assert_not_called()
            vulkan_validate_run.guard_argv(valid_argv, need=5000, env={})
            mocked.assert_called_once_with(5000)
            mocked.reset_mock()
            vulkan_validate_run.guard_argv(plain_argv, env=layer_env)
            mocked.assert_called_once_with(vulkan_validate_run.NOFILE_NEED)
            mocked.reset_mock()
            with unittest.mock.patch.dict(os.environ, {}, clear=True):
                vulkan_validate_run.guard_argv(plain_argv)
            mocked.assert_not_called()
            with unittest.mock.patch.dict(os.environ, layer_env, clear=True):
                vulkan_validate_run.guard_argv(plain_argv)
            mocked.assert_called_once_with(vulkan_validate_run.NOFILE_NEED)
        with (
            unittest.mock.patch.object(
                vulkan_validate_run,
                "ensure_nofile",
                side_effect=vulkan_validate_run.NofileError("planted refusal"),
            ),
            self.assertRaises(vulkan_validate_run.NofileError),
        ):
            vulkan_validate_run.guard_argv(valid_argv, env={})

    def _assert_refused(
        self,
        target_subprocess: ModuleType,
        call: Callable[[], subprocess.CompletedProcess[bytes]],
    ) -> None:
        """Check call raises NofileError from ensure_nofile before subprocess.run executes."""

        def fail_run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
            self.fail("subprocess.run was called despite NofileError")

        with (
            unittest.mock.patch.object(
                vulkan_validate_run,
                "ensure_nofile",
                side_effect=vulkan_validate_run.NofileError("planted"),
            ),
            unittest.mock.patch.object(target_subprocess, "run", side_effect=fail_run),
            self.assertRaises(vulkan_validate_run.NofileError),
        ):
            call()

    def _assert_unguarded(
        self,
        target_subprocess: ModuleType,
        call: Callable[[], subprocess.CompletedProcess[bytes]],
    ) -> None:
        """Check call skips ensure_nofile and invokes subprocess.run without loader env vars."""
        done: subprocess.CompletedProcess[bytes] = subprocess.CompletedProcess(
            args=["ffmpeg"], returncode=0, stdout=b"", stderr=b""
        )
        with (
            unittest.mock.patch.dict(os.environ),
            unittest.mock.patch.object(vulkan_validate_run, "ensure_nofile") as mocked_ensure,
            unittest.mock.patch.object(target_subprocess, "run", return_value=done) as mocked_run,
        ):
            os.environ.pop("VK_INSTANCE_LAYERS", None)
            os.environ.pop("VK_LOADER_LAYERS_ENABLE", None)
            self.assertIs(call(), done)
            mocked_ensure.assert_not_called()
            mocked_run.assert_called_once()

    def test_t9_caller_wiring(self) -> None:
        """Both helpers filter functions and measure_hqdn3d.run_command_line call guard_argv."""
        valid_dev = ("vulkan=vk:0,debug=validate", "vk")
        plain_dev = ("vulkan=vk:0", "vk")
        src = ["-f", "lavfi", "-i", "nullsrc"]
        self._assert_refused(
            helpers.subprocess,
            lambda: helpers.filter_frames("ffmpeg", valid_dev, src, "null"),
        )
        self._assert_unguarded(
            helpers.subprocess,
            lambda: helpers.filter_frames("ffmpeg", plain_dev, src, "null"),
        )
        self._assert_refused(
            helpers.subprocess,
            lambda: helpers.filter_frame("ffmpeg", valid_dev, b"\x00" * 6, "null", (2, "null")),
        )
        self._assert_unguarded(
            helpers.subprocess,
            lambda: helpers.filter_frame("ffmpeg", plain_dev, b"\x00" * 6, "null", (2, "null")),
        )
        self._assert_refused(
            measure_hqdn3d.subprocess,
            lambda: measure_hqdn3d.run_command_line(
                ["ffmpeg", "-init_hw_device", "vulkan=vk:0,debug=validate", "-f", "null", "-"]
            ),
        )
        self._assert_unguarded(
            measure_hqdn3d.subprocess,
            lambda: measure_hqdn3d.run_command_line(
                ["ffmpeg", "-init_hw_device", "vulkan=vk:0", "-f", "null", "-"]
            ),
        )

    def test_t10_validation_requested_env(self) -> None:
        """validation_requested matches VK_INSTANCE_LAYERS and VK_LOADER_LAYERS_ENABLE globs."""
        plain_argv = ["ffmpeg", "-init_hw_device", "vulkan=vk:0"]
        true_envs = (
            {"VK_INSTANCE_LAYERS": "VK_LAYER_KHRONOS_validation"},
            {"VK_INSTANCE_LAYERS": "VK_LAYER_A:VK_LAYER_KHRONOS_validation"},
            {"VK_INSTANCE_LAYERS": "VK_LAYER_A;VK_LAYER_KHRONOS_validation"},
            {"VK_LOADER_LAYERS_ENABLE": "*validation"},
            {"VK_LOADER_LAYERS_ENABLE": "VK_LAYER_KHRONOS_*"},
            {"VK_LOADER_LAYERS_ENABLE": "*khronos_val*"},
            {"VK_LOADER_LAYERS_ENABLE": "vk_layer_khronos_validation"},
            {"VK_LOADER_LAYERS_ENABLE": "~all~"},
            {"VK_LOADER_LAYERS_ENABLE": "~explicit~"},
            {"VK_LOADER_LAYERS_ENABLE": "VK_LAYER_A,*validation"},
        )
        for env in true_envs:
            self.assertTrue(
                vulkan_validate_run.validation_requested(plain_argv, env=env), repr(env)
            )
        false_envs: tuple[dict[str, str], ...] = (
            {},
            {"VK_INSTANCE_LAYERS": ""},
            {"VK_INSTANCE_LAYERS": "VK_LAYER_KHRONOS_validation_x"},
            {"VK_LOADER_LAYERS_ENABLE": ""},
            {"VK_LOADER_LAYERS_ENABLE": "~implicit~"},
            {"VK_LOADER_LAYERS_ENABLE": "VK_LAYER_VMAFX_fault"},
            {"VK_LOADER_LAYERS_ENABLE": "*fault"},
            {"VK_LOADER_LAYERS_ENABLE": "validation"},
        )
        for env in false_envs:
            self.assertFalse(
                vulkan_validate_run.validation_requested(plain_argv, env=env), repr(env)
            )

    def test_t11_device_option_syntax(self) -> None:
        """validation_requested parses FFmpeg colon-less, quoted, escaped, and invalid specs."""
        for spec in OPTION_SYNTAX_TRUE_SPECS:
            with self.subTest(spec=spec):
                self.assertTrue(
                    vulkan_validate_run.validation_requested(
                        ["ffmpeg", "-init_hw_device", spec], env={}
                    )
                )
        for spec in OPTION_SYNTAX_FALSE_SPECS:
            with self.subTest(spec=spec):
                self.assertFalse(
                    vulkan_validate_run.validation_requested(
                        ["ffmpeg", "-init_hw_device", spec], env={}
                    )
                )

    def test_t12_help_exits_0_without_child(self) -> None:
        """Help before '--' exits 0 without starting child; '--help' after '--' runs child."""
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "marker.txt"
            child = [sys.executable, "-B", "-c", WRITE_MARKER, str(marker)]
            help_cases = (
                ["--help"],
                ["-h"],
                ["--help", "--", *child],
                ["--need", "0", "--help", "--", *child],
            )
            for argv in help_cases:
                with self.subTest(argv=argv):
                    res = self._run_cli(*argv)
                    self.assertEqual(res.returncode, 0, res.stderr)
                    self.assertIn("usage:", res.stdout)
                    self.assertIn("--need", res.stdout)
                    self.assertFalse(marker.exists())
            ran = self._run_cli("--need", "1", "--", *child, "--help")
            self.assertEqual(ran.returncode, 0, ran.stderr)
            self.assertEqual(marker.read_text(encoding="utf-8"), "ran")

    def test_t13_inherited_env_reaches_callers(self) -> None:
        """Inherited VK_INSTANCE_LAYERS triggers guard_argv across all three plain callers."""
        plain_dev = ("vulkan=vk:0", "vk")
        src = ["-f", "lavfi", "-i", "nullsrc"]
        plain_calls: tuple[
            tuple[ModuleType, Callable[[], subprocess.CompletedProcess[bytes]]], ...
        ] = (
            (
                helpers.subprocess,
                lambda: helpers.filter_frames("ffmpeg", plain_dev, src, "null"),
            ),
            (
                helpers.subprocess,
                lambda: helpers.filter_frame("ffmpeg", plain_dev, b"\x00" * 6, "null", (2, "null")),
            ),
            (
                measure_hqdn3d.subprocess,
                lambda: measure_hqdn3d.run_command_line(
                    ["ffmpeg", "-init_hw_device", "vulkan=vk:0", "-f", "null", "-"]
                ),
            ),
        )
        with unittest.mock.patch.dict(
            os.environ, {"VK_INSTANCE_LAYERS": vulkan_validate_run.VALIDATION_LAYER}, clear=True
        ):
            for target_subprocess, call in plain_calls:
                self._assert_refused(target_subprocess, call)


if __name__ == "__main__":
    unittest.main()
