# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Execution fault tests for patches 0023 (hqdn3d_vulkan) and 0046 (exec pool init).

The Vulkan loader layer in tests/fixtures/vk_fault/vk_fault_layer.c
(VK_LAYER_VMAFX_fault) injects VK_ERROR_OUT_OF_DEVICE_MEMORY into
one of these calls:

- vkBeginCommandBuffer on a command buffer that has dispatched compute
- vkQueueSubmit2 or vkQueueSubmit2KHR on a filter submission
- vkCreateImageView after the first dispatch
- vkCreateCommandPool, vkAllocateCommandBuffers or the vkCreateSemaphore of an
  execution pool (a frame's semaphore is not counted)

On n9.1 a failed begin returns before claiming the execution context.
The filter discards an abandoned recording once, and ff_vk_exec_submit
discards the recording on its own failure. Each injected failure must end
FFmpeg within 30 seconds with a positive exit status and the layer's
injection marker for the configured hook and call number on stderr. A
baseline run with the layer enabled and no fault configured must exit 0
with `vk_fault: active none`. Every run must leave no command pool and no
semaphore behind when FFmpeg destroys the device; the layer counts them.

The last three calls fail inside ff_vk_exec_pool_init(). Without patch 0046 a
failed pool creation or command buffer allocation leaves command pools behind,
and the owner of the pool frees its arrays a second time. The layer also leaves
a garbage handle behind a failed pool or semaphore creation, so FFmpeg may not
use the handle afterwards.

The planted wrong case removes the filter's ff_vk_exec_discard call on a
recording failure. The context's timeline semaphore stays below its claimed
value and FFmpeg hangs in vkWaitSemaphores.

The device cases need an FFmpeg built with the series, a Vulkan device, a C
compiler and the Vulkan headers:

    VK_FFMPEG=/path/to/ffmpeg VK_DEVICE=0 python3 -m unittest tests.test_hqdn3d_vulkan_fault

Without the variables the device cases are skipped.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404 - fixed compiler and FFmpeg argv with bounded timeouts.
import tempfile
import unittest
import unittest.mock
from dataclasses import dataclass
from pathlib import Path

from scripts import vulkan_validate_run
from tests import helpers

FFMPEG, DEVICE = helpers.device_environment("VK")
LAYER_SOURCE = Path(__file__).resolve().parent / "fixtures" / "vk_fault" / "vk_fault_layer.c"
LAYER_NAME = "VK_LAYER_VMAFX_fault"
DEADLINE = 30
COMPILE_DEADLINE = 120
# The layer sees begin only on a reused command buffer; the filter keeps four per queue.
FRAMES = 80
FAULTS = ("begin=1", "submit=2", "view=1")
FAULT_HOOKS = {
    "begin": ("vkBeginCommandBuffer",),
    "submit": ("vkQueueSubmit2", "vkQueueSubmit2KHR"),
    "view": ("vkCreateImageView",),
    "alloc": ("vkAllocateCommandBuffers",),
    "pool": ("vkCreateCommandPool",),
    "sem": ("vkCreateSemaphore",),
}
NOTHING_LEFT = ("vk_fault: 0 command pools left", "vk_fault: 0 semaphores left")
CLEAN_END = "".join(f"{line}\n" for line in NOTHING_LEFT)
# The fault key of each call the layer counts in ff_vk_exec_pool_init, by the text it reports.
COUNTED = {
    "alloc": "command buffer allocations",
    "pool": "command pool creations",
    "sem": "pool semaphore creations",
}


@dataclass(frozen=True)
class FaultRun:
    """Outcome of one bounded FFmpeg invocation under the fault layer."""

    returncode: int | None
    stderr: str


def _compiler() -> str:
    """Return the absolute path of the C compiler cc found on PATH."""
    compiler = shutil.which("cc")
    if compiler is None:
        raise FileNotFoundError("no C compiler cc on PATH")
    return str(Path(compiler).absolute())


def _header_present(header: str) -> bool:
    """Return whether cc preprocesses a translation unit that includes header."""
    try:
        compiler = _compiler()
    except FileNotFoundError:
        return False
    proc = subprocess.run(  # nosec B603 - compiler argv is fixed; header name comes from tests.
        [compiler, "-E", "-x", "c", "-o", os.devnull, "-"],
        input=f"#include <{header}>\n",
        text=True,
        timeout=COMPILE_DEADLINE,
        check=False,
        capture_output=True,
    )
    return proc.returncode == 0


def _secure_getenv_present() -> bool:
    """Return whether cc compiles and links a call to secure_getenv."""
    try:
        compiler = _compiler()
    except FileNotFoundError:
        return False
    proc = subprocess.run(  # nosec B603 - compiler argv and source are fixed.
        [compiler, "-std=c17", "-D_GNU_SOURCE", "-Werror", "-x", "c", "-o", os.devnull, "-"],
        input='#include <stdlib.h>\nint main(void) { return secure_getenv("PATH") != NULL; }\n',
        text=True,
        timeout=COMPILE_DEADLINE,
        check=False,
        capture_output=True,
    )
    return proc.returncode == 0


def _required_markers(fault: str) -> tuple[str, tuple[str, ...]]:
    """Return the active marker and the acceptable injection lines."""
    if not fault:
        return "vk_fault: active none", ()
    hook, _, call = fault.partition("=")
    injection_lines = tuple(
        f"vk_fault: injected {function} failure (call {call})" for function in FAULT_HOOKS[hook]
    )
    return f"vk_fault: active {fault}", injection_lines


def fault_problems(fault: str, run: FaultRun) -> list[str]:
    """Return the broken bounded-failure rules for run, or [] when all hold."""
    if run.returncode is None:
        return [f"no exit within {DEADLINE} s"]
    problems: list[str] = []
    if run.returncode < 0:
        problems.append(f"killed by signal {-run.returncode}")
    elif not fault and run.returncode != 0:
        problems.append(f"exit status {run.returncode}")
    elif fault and run.returncode == 0:
        problems.append("exit status 0")
    active, injection_lines = _required_markers(fault)
    if active not in run.stderr:
        problems.append(f"missing {active}")
    if injection_lines and not any(line in injection_lines for line in run.stderr.splitlines()):
        problems.append(f"missing {' or '.join(injection_lines)}")
    lines = run.stderr.splitlines()
    problems.extend(f"missing {line}" for line in NOTHING_LEFT if line not in lines)
    return problems


def init_faults(key: str, stderr: str) -> list[str]:
    """Return faults for the first, second and last call of KEY a baseline run counted."""
    counted = re.search(rf"^vk_fault: (\d+) {COUNTED[key]}$", stderr, re.MULTILINE)
    calls = int(counted[1]) if counted else 0
    return [f"{key}={call}" for call in sorted({1, 2, calls}) if 0 < call <= calls]


def build_layer(directory: Path) -> Path:
    """Compile the Vulkan fault layer shared object and write its manifest."""
    lib = (directory / "libvk_fault.so").resolve()
    proc = subprocess.run(  # nosec B603 - compiler argv uses fixture-controlled flags and paths.
        [
            _compiler(),
            "-std=c17",
            "-D_GNU_SOURCE",
            "-O1",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-shared",
            "-fPIC",
            "-pthread",
            "-o",
            str(lib),
            str(LAYER_SOURCE),
        ],
        timeout=COMPILE_DEADLINE,
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"cc exited {proc.returncode} on {LAYER_SOURCE.name}: {proc.stderr[-2000:]}"
        )
    manifest = {
        "file_format_version": "1.2.0",
        "layer": {
            "name": LAYER_NAME,
            "type": "GLOBAL",
            "library_path": str(lib),
            "api_version": "1.4.0",
            "implementation_version": "1",
            "description": "VMAFx fault injection for the hqdn3d_vulkan execution tests",
            "functions": {
                "vkNegotiateLoaderLayerInterfaceVersion": "vkNegotiateLoaderLayerInterfaceVersion"
            },
        },
    }
    (directory / "VkLayer_vmafx_fault.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return directory


def _fault_environment(layer_dir: Path, fault: str) -> dict[str, str]:
    """Build the child environment with the fault layer in the loader search path."""
    env = {
        **os.environ,
        "VK_ADD_LAYER_PATH": str(layer_dir),
        "VK_LOADER_LAYERS_ENABLE": LAYER_NAME,
        "VMAFX_VK_FAULT": fault,
    }
    caller_path = os.environ.get("VK_LAYER_PATH")
    if caller_path:
        env["VK_LAYER_PATH"] = str(layer_dir) + os.pathsep + caller_path
    else:
        env.pop("VK_LAYER_PATH", None)
    return env


def run_fault(binary: str, device: str, layer_dir: Path, fault: str) -> FaultRun:
    """Run FFmpeg hqdn3d_vulkan with the fault layer and return its bounded result."""
    cmd = [
        binary,
        "-hide_banner",
        "-nostdin",
        "-xerror",
        "-init_hw_device",
        f"vulkan=vk:{device}",
        "-filter_hw_device",
        "vk",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=s=160x96:d={FRAMES / 10}:r=10",
        "-vf",
        "format=yuv420p,hwupload,hqdn3d_vulkan,hwdownload,format=yuv420p",
        "-f",
        "null",
        "-",
    ]
    env = _fault_environment(layer_dir, fault)
    vulkan_validate_run.guard_argv(cmd, env=env)
    try:
        done = subprocess.run(  # nosec B603 - explicit FFmpeg binary and fixed filter graph.
            cmd, env=env, capture_output=True, timeout=DEADLINE, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raw = exc.stderr
        stderr = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else (raw or "")
        return FaultRun(None, stderr)
    return FaultRun(done.returncode, done.stderr.decode("utf-8", errors="replace"))


class FaultEnvironmentTest(unittest.TestCase):
    """Fault layer discovery with inherited loader paths, without a device."""

    def test_caller_layer_path_is_prefixed(self) -> None:
        """Prepend the fault layer directory to the caller's nonempty layer path."""
        layer_dir = Path("fault-layer")
        caller_path = os.pathsep.join(("caller-layer", "other-layer"))
        with unittest.mock.patch.dict(os.environ, {"VK_LAYER_PATH": caller_path}):
            env = _fault_environment(layer_dir, "begin=1")
        self.assertEqual(env["VK_LAYER_PATH"], str(layer_dir) + os.pathsep + caller_path)
        self.assertEqual(env["VK_ADD_LAYER_PATH"], str(layer_dir))
        self.assertEqual(env["VK_LOADER_LAYERS_ENABLE"], LAYER_NAME)
        self.assertEqual(env["VMAFX_VK_FAULT"], "begin=1")

    def test_absent_caller_layer_path_stays_absent(self) -> None:
        """Keep the additive layer path when the caller has no layer path."""
        layer_dir = Path("fault-layer")
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("VK_LAYER_PATH", None)
            env = _fault_environment(layer_dir, "submit=2")
        self.assertNotIn("VK_LAYER_PATH", env)
        self.assertEqual(env["VK_ADD_LAYER_PATH"], str(layer_dir))
        self.assertEqual(env["VK_LOADER_LAYERS_ENABLE"], LAYER_NAME)
        self.assertEqual(env["VMAFX_VK_FAULT"], "submit=2")

    def test_empty_caller_layer_path_is_omitted(self) -> None:
        """Omit an empty caller layer path while retaining the additive layer path."""
        layer_dir = Path("fault-layer")
        with unittest.mock.patch.dict(os.environ, {"VK_LAYER_PATH": ""}):
            env = _fault_environment(layer_dir, "")
        self.assertNotIn("VK_LAYER_PATH", env)
        self.assertEqual(env["VK_ADD_LAYER_PATH"], str(layer_dir))
        self.assertEqual(env["VK_LOADER_LAYERS_ENABLE"], LAYER_NAME)
        self.assertEqual(env["VMAFX_VK_FAULT"], "")

    def test_run_fault_guards_validation_device_before_subprocess(self) -> None:
        """Refuse before starting FFmpeg when the device spec enables validation."""
        done = subprocess.CompletedProcess([], 0, b"", b"")
        with (
            unittest.mock.patch.dict(os.environ, {}, clear=True),
            unittest.mock.patch.object(
                vulkan_validate_run,
                "ensure_nofile",
                side_effect=vulkan_validate_run.NofileError("planted"),
            ),
            unittest.mock.patch.object(subprocess, "run", return_value=done) as mock_run,
        ):
            with self.assertRaises(vulkan_validate_run.NofileError):
                run_fault("ffmpeg", "0,debug=validate", Path("fault-layer"), "")
            mock_run.assert_not_called()

    def _run_fault_under(
        self, environ: dict[str, str]
    ) -> tuple[unittest.mock.MagicMock, unittest.mock.MagicMock]:
        """Run run_fault under a clean caller environment and return the guard and run mocks."""
        done = subprocess.CompletedProcess([], 0, b"", b"")
        with (
            unittest.mock.patch.dict(os.environ, environ, clear=True),
            unittest.mock.patch.object(
                vulkan_validate_run, "ensure_nofile", return_value=8192
            ) as mock_ensure,
            unittest.mock.patch.object(subprocess, "run", return_value=done) as mock_run,
        ):
            run_fault("ffmpeg", "0", Path("fault-layer"), "")
        return mock_ensure, mock_run

    def test_run_fault_guards_inherited_instance_layers(self) -> None:
        """Check the open-file limit when VK_INSTANCE_LAYERS enables the validation layer."""
        mock_ensure, mock_run = self._run_fault_under(
            {"VK_INSTANCE_LAYERS": "VK_LAYER_KHRONOS_validation"}
        )
        mock_ensure.assert_called_once_with(vulkan_validate_run.NOFILE_NEED)
        mock_run.assert_called_once()

    def test_run_fault_ignores_overwritten_caller_layers_enable(self) -> None:
        """Skip the open-file guard when the fault environment replaces VK_LOADER_LAYERS_ENABLE."""
        mock_ensure, mock_run = self._run_fault_under({"VK_LOADER_LAYERS_ENABLE": "*validation"})
        mock_ensure.assert_not_called()
        mock_run.assert_called_once()


class FaultRuleTest(unittest.TestCase):
    """The bounded-failure rule itself, without a device."""

    def test_clean_baseline_passes(self) -> None:
        """Accept a baseline run that exits zero with the active-none marker."""
        self.assertEqual(fault_problems("", FaultRun(0, f"vk_fault: active none\n{CLEAN_END}")), [])

    def test_nonzero_baseline_fails(self) -> None:
        """Reject a baseline run that exits nonzero."""
        self.assertEqual(
            fault_problems("", FaultRun(1, f"vk_fault: active none\n{CLEAN_END}")),
            ["exit status 1"],
        )

    def test_fault_exit_status_and_markers(self) -> None:
        """Check valid exits, invalid exits, timeouts and missing markers for each fault."""
        functions = ("vkBeginCommandBuffer", "vkQueueSubmit2", "vkCreateImageView")
        for fault, function in zip(FAULTS, functions, strict=True):
            active = f"{CLEAN_END}vk_fault: active {fault}\n"
            _, _, call = fault.partition("=")
            injection = f"vk_fault: injected {function} failure (call {call})"
            stderr = f"{active}{injection}\n"
            wrong_call = f"{active}vk_fault: injected {function} failure (call {int(call) + 1})\n"
            expected_injection = f"missing {injection}"
            if function == "vkQueueSubmit2":
                expected_injection += (
                    f" or vk_fault: injected vkQueueSubmit2KHR failure (call {call})"
                )
            cases = (
                ("positive exit", FaultRun(1, stderr), []),
                ("zero exit", FaultRun(0, stderr), ["exit status 0"]),
                ("signal", FaultRun(-11, stderr), ["killed by signal 11"]),
                ("timeout", FaultRun(None, stderr), ["no exit within 30 s"]),
                ("missing injection", FaultRun(1, active), [expected_injection]),
                ("wrong call", FaultRun(1, wrong_call), [expected_injection]),
            )
            for case, run, expected in cases:
                with self.subTest(fault=fault, case=case):
                    self.assertEqual(fault_problems(fault, run), expected)

    def test_submit_khr_marker_passes(self) -> None:
        """Accept the KHR alias at the configured submit call."""
        stderr = (
            "vk_fault: active submit=2\nvk_fault: injected vkQueueSubmit2KHR failure (call 2)\n"
            f"{CLEAN_END}"
        )
        self.assertEqual(fault_problems("submit=2", FaultRun(1, stderr)), [])

    def test_wrong_hook_fails(self) -> None:
        """Reject a different hook even at the configured call number."""
        stderr = (
            "vk_fault: active begin=1\nvk_fault: injected vkCreateImageView failure (call 1)\n"
            f"{CLEAN_END}"
        )
        self.assertEqual(
            fault_problems("begin=1", FaultRun(1, stderr)),
            ["missing vk_fault: injected vkBeginCommandBuffer failure (call 1)"],
        )

    def test_leftover_objects_fail(self) -> None:
        """Reject a run that destroys the device with objects left, or never does."""
        for number, line in enumerate(NOTHING_LEFT):
            other = NOTHING_LEFT[1 - number]
            for left in ("", *(line.replace(" 0 ", f" {count} ") for count in (3, 10, -1))):
                with self.subTest(line=line, left=left):
                    run = FaultRun(0, f"vk_fault: active none\n{other}\n{left}\n")
                    self.assertEqual(fault_problems("", run), [f"missing {line}"])

    def test_init_faults_cover_first_second_and_last(self) -> None:
        """Derive the faults of each call from the count of the baseline run."""
        for key, what in COUNTED.items():
            for count, calls in ((9, (1, 2, 9)), (2, (1, 2)), (1, (1,)), (0, ())):
                with self.subTest(key=key, count=count):
                    faults = init_faults(key, f"x\nvk_fault: {count} {what}\n")
                    self.assertEqual(faults, [f"{key}={call}" for call in calls])
            self.assertEqual(init_faults(key, "no layer\n"), [])

    def test_baseline_killed_by_signal_fails(self) -> None:
        """Reject a baseline run terminated by a signal."""
        self.assertEqual(
            fault_problems("", FaultRun(-6, f"vk_fault: active none\n{CLEAN_END}")),
            ["killed by signal 6"],
        )

    def test_compiler_ignores_cc_environment(self) -> None:
        """Ignore CC in the environment when resolving the C compiler."""
        with unittest.mock.patch.dict(os.environ, {"CC": "/nonexistent/evil-cc"}):
            try:
                compiler = _compiler()
            except FileNotFoundError as exc:
                self.assertIn("cc", str(exc))
                return
        self.assertNotEqual(compiler, "/nonexistent/evil-cc")
        self.assertTrue(Path(compiler).is_absolute(), compiler)

    def test_build_layer_compiles_without_device(self) -> None:
        """Build without a device; skip missing cc, Vulkan headers or secure_getenv outside VK."""
        if not (FFMPEG and DEVICE) and (
            not _header_present("vulkan/vulkan.h") or not _secure_getenv_present()
        ):
            self.skipTest(
                "no cc, Vulkan headers or secure_getenv; "
                "VK_FFMPEG and VK_DEVICE make the build mandatory"
            )
        with tempfile.TemporaryDirectory() as tmp:
            lib = build_layer(Path(tmp)) / "libvk_fault.so"
            self.assertTrue(lib.is_file())

    @unittest.skipUnless(
        _header_present("vulkan/vk_layer.h") and _secure_getenv_present(),
        "no cc, Vulkan headers or secure_getenv",
    )
    def test_surplus_destroy_is_not_reported_as_nothing_left(self) -> None:
        """Print a count below zero with its sign, so that it differs from none left."""
        main = 'int main(void) { for (int i = -12; i < 13; i += 12) log_count(i, "left"); }\n'
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "count"
            subprocess.run(  # nosec B603 - compiler argv and source are fixed.
                [_compiler(), "-std=c17", "-D_GNU_SOURCE", "-pthread", "-x", "c"]
                + ["-o", str(program), "-"],
                input=f'#include "{LAYER_SOURCE}"\n{main}',
                text=True,
                timeout=COMPILE_DEADLINE,
                check=True,
                capture_output=True,
            )
            run = subprocess.run(  # nosec B603 - program was compiled above from a fixed source.
                [str(program)], text=True, timeout=DEADLINE, check=True, capture_output=True
            )
        self.assertEqual(run.stderr, "vk_fault: -12 left\nvk_fault: 0 left\nvk_fault: 12 left\n")

    def test_build_layer_skips_without_secure_getenv_or_device(self) -> None:
        """Skip the no-device layer build when secure_getenv is unavailable."""
        with (
            unittest.mock.patch(__name__ + ".FFMPEG", ""),
            unittest.mock.patch(__name__ + ".DEVICE", ""),
            unittest.mock.patch(__name__ + "._header_present", return_value=True),
            unittest.mock.patch(__name__ + "._secure_getenv_present", return_value=False),
            unittest.mock.patch(
                __name__ + ".build_layer", side_effect=AssertionError("unexpected layer build")
            ) as build,
        ):
            with self.assertRaises(unittest.SkipTest):
                self.test_build_layer_compiles_without_device()
            build.assert_not_called()

    def test_build_layer_is_mandatory_with_device_without_secure_getenv(self) -> None:
        """Build the layer in the VK job even when secure_getenv is unavailable."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "libvk_fault.so").write_bytes(b"")
            with (
                unittest.mock.patch(__name__ + ".FFMPEG", "/fixture/ffmpeg"),
                unittest.mock.patch(__name__ + ".DEVICE", "0"),
                unittest.mock.patch(__name__ + "._header_present", return_value=True),
                unittest.mock.patch(__name__ + "._secure_getenv_present", return_value=False),
                unittest.mock.patch(__name__ + ".build_layer", return_value=Path(tmp)) as build,
            ):
                self.test_build_layer_compiles_without_device()
                build.assert_called_once()

    def test_secure_getenv_without_compiler_is_false(self) -> None:
        """Report secure_getenv as unavailable when no compiler exists."""
        with unittest.mock.patch(__name__ + "._compiler", side_effect=FileNotFoundError):
            self.assertFalse(_secure_getenv_present())

    @unittest.skipUnless(shutil.which("cc"), "no C compiler cc on PATH")
    def test_header_probe_finds_a_standard_header(self) -> None:
        """Report a standard C header as present when cc exists."""
        self.assertTrue(_header_present("stddef.h"))

    @unittest.skipUnless(shutil.which("cc"), "no C compiler cc on PATH")
    def test_header_probe_misses_an_absent_header(self) -> None:
        """Report a header no system ships as absent."""
        self.assertFalse(_header_present("vmafx_absent_header_0023.h"))

    def test_header_probe_without_compiler_is_false(self) -> None:
        """Report every header as absent when cc is not on PATH."""
        with unittest.mock.patch.object(shutil, "which", return_value=None):
            self.assertFalse(_header_present("stddef.h"))

    @unittest.skipUnless(shutil.which("cc"), "no C compiler cc on PATH")
    def test_build_failure_names_the_compiler_error(self) -> None:
        """Raise with the compiler stderr when the fault layer does not compile."""
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.c"
            bad.write_text("#error planted_0023_build_failure\n", encoding="utf-8")
            with (
                unittest.mock.patch(__name__ + ".LAYER_SOURCE", bad),
                self.assertRaises(RuntimeError) as raised,
            ):
                build_layer(Path(tmp))
            self.assertIn("planted_0023_build_failure", str(raised.exception))


@unittest.skipUnless(FFMPEG and DEVICE, "set VK_FFMPEG and VK_DEVICE")
class ExecutionFaultTest(unittest.TestCase):
    """Require FFmpeg to exit promptly after each injected execution fault."""

    layer_dir: Path

    @classmethod
    def setUpClass(cls) -> None:
        """Build the Vulkan fault layer and manifest in a temporary directory."""
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.layer_dir = build_layer(Path(scratch.name))

    def test_baseline_exits_zero(self) -> None:
        """Require the layer-enabled run without a configured fault to exit zero."""
        run = run_fault(FFMPEG, DEVICE, self.layer_dir, "")
        self.assertEqual(fault_problems("", run), [], run.stderr[-2000:])

    def test_faults_end_the_run(self) -> None:
        """Require each configured fault to terminate FFmpeg within the deadline."""
        for fault in FAULTS:
            with self.subTest(fault=fault):
                run = run_fault(FFMPEG, DEVICE, self.layer_dir, fault)
                self.assertEqual(fault_problems(fault, run), [], run.stderr[-2000:])

    def test_failed_pool_init_leaves_nothing_behind(self) -> None:
        """Fail each kind of call that sets up a pool and require a clean end."""
        baseline = run_fault(FFMPEG, DEVICE, self.layer_dir, "").stderr
        # One buffer and one semaphore per command pool, so every counted semaphore is a pool's.
        self.assertEqual(len({init_faults(key, baseline)[-1].split("=")[1] for key in COUNTED}), 1)
        for key in COUNTED:
            faults = init_faults(key, baseline)
            self.assertEqual(len(faults), 3, faults)
            for fault in faults:
                with self.subTest(fault=fault):
                    run = run_fault(FFMPEG, DEVICE, self.layer_dir, fault)
                    self.assertEqual(fault_problems(fault, run), [], run.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
