# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Regression tests for patches 0014, 0017, 0030 and 0034 (tonemap_opencl).

0014: tonemap_opencl declares the matrix and range of its output on the
link. Without it, a software conversion after hwdownload took BT.709 frames
as the input's BT.2020 matrix and converted them again; a pure red HDR10
frame came out with Y 73 instead of 63 after format=yuv420p.

0017: tonemap_opencl=tonemap=bt2408_hable runs the CPU tonemap=bt2408_hable
math on the GPU. On flat frames both paths give the same 8-bit code values;
the test allows one code value of difference.

0030: a frame whose properties differ from the first frame's must come out
as it does from a fresh filter. libavfilter/tests/tonemap_opencl sends such
frames to one filter and compares each result with a filter of its own.
A filter whose first frame fails while it creates its buffers must start
over on the next frame; tests/fixtures/ocl_fault makes each of them fail.

0034: tonemap_opencl=tonemap=bt2408_hable:peak_detect=1 measures the peak
on the GPU like tonemap=bt2408_hable:peak_detect=1 does on the CPU. A raw
frame carries no light level side data, so its static peak is the PQ
maximum of 10000 cd/m^2, far above the flat test colours.

Each check has a planted wrong case that the comparison must refuse: a
frame mislabelled as BT.2020 before the conversion, a GPU run at four
times the peak, and a GPU run without detection on the static peak.

The device cases need an FFmpeg built with the series, OpenCL and zimg, and
an OpenCL device:

    OCL_FFMPEG=/path/to/ffmpeg OCL_DEVICE=0.0 \\
        python3 -m unittest tests.test_tonemap_opencl

OCL_DEVICE is the platform.device index of -init_hw_device opencl. Without
both variables they are skipped. The 0030 case also needs a C compiler and
the program tonemap_opencl on PATH: make libavfilter/tests/tonemap_opencl in
the build directory and add its libavfilter/tests to PATH.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - explicit fixture tool paths and values, no shell.
import tempfile
import unittest
from pathlib import Path

from tests import helpers
from tests.helpers import (
    COLOURS,
    CPU,
    PQ_INPUT,
    SIZE,
    centre_yuv,
    flat_frame,
    worst_difference,
)

FFMPEG, DEVICE = helpers.device_environment("OCL")
STATE_TOOL = shutil.which("tonemap_opencl") or ""
GPU = (
    "format=p010,hwupload,tonemap_opencl=tonemap={curve}:m=bt709:r=tv:p=bt709:t=bt709:"
    "peak={peak},hwdownload,format=nv12"
)
CPU_DETECT = CPU.replace("peak={peak},", "peak={peak}:peak_detect=1,")
GPU_DETECT = GPU.replace("peak={peak},", "peak={peak}:peak_detect=1,")

# Lines the state test program prints.
STATE_FRAMES = 10
STATE_REFUSALS = 2
RETRY_LINE = "retry: first {}, next same"

FAULT_SOURCE = Path(__file__).resolve().parent / "fixtures" / "ocl_fault" / "ocl_fault.c"
# Without peak detection a filter creates three buffers. The program filters
# its first frame with a reference filter, so the retried one makes calls 4 to 6.
FILTER_BUFFERS = 3


def run(frame: bytes, chain: str) -> bytes:
    """Filter one raw frame through PQ_INPUT and chain; return raw output."""
    cmd = [
        FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error",
        "-init_hw_device", f"opencl=ocl:{DEVICE}", "-filter_hw_device", "ocl",
        "-f", "rawvideo", "-pix_fmt", "yuv420p10le", "-s", f"{SIZE}x{SIZE}", "-i", "pipe:0",
        "-vf", f"{PQ_INPUT},{chain}", "-f", "rawvideo", "pipe:1",
    ]  # fmt: skip
    done = subprocess.run(  # nosec B603 - test argv uses explicit fixture tool paths and values.
        cmd, input=frame, capture_output=True, timeout=120, check=False
    )
    if done.returncode != 0:
        raise AssertionError(f"{cmd} exited {done.returncode}: {done.stderr.decode()}")
    return done.stdout


class HelperTest(unittest.TestCase):
    """The shared helpers must build and read frames as the cases expect."""

    def test_flat_frame_size_and_values(self) -> None:
        """A flat frame has 4:2:0 10-bit size and the asked values."""
        frame = flat_frame(292, 388, 956)
        self.assertEqual(len(frame), SIZE * SIZE * 3)
        self.assertEqual(frame[:2], (292).to_bytes(2, "little"))
        self.assertEqual(frame[-2:], (956).to_bytes(2, "little"))

    def test_centre_reads_each_plane(self) -> None:
        """The centre reader returns one value per plane."""
        luma = SIZE * SIZE
        frame = bytes([10]) * luma + bytes([20]) * (luma // 4) + bytes([30]) * (luma // 4)
        self.assertEqual(centre_yuv(frame), (10, 20, 30))

    def test_centre_refuses_a_short_frame(self) -> None:
        """A frame that is too short raises."""
        with self.assertRaises(ValueError):
            centre_yuv(bytes(SIZE * SIZE))

    def test_detect_chains_add_the_option(self) -> None:
        """The detection chains differ from the plain ones by peak_detect=1."""
        for plain, detect in ((CPU, CPU_DETECT), (GPU, GPU_DETECT)):
            self.assertNotIn("peak_detect", plain)
            self.assertIn("peak={peak}:peak_detect=1,", detect)

    def test_worst_difference(self) -> None:
        """The largest difference over the planes is reported."""
        self.assertEqual(worst_difference((63, 102, 240), (63, 102, 240)), 0)
        self.assertEqual(worst_difference((63, 102, 240), (73, 100, 241)), 10)


@unittest.skipUnless(FFMPEG and DEVICE, "set OCL_FFMPEG and OCL_DEVICE")
class OutputLinkTest(unittest.TestCase):
    """0014: a software conversion after tonemap_opencl must not re-matrix."""

    def test_conversion_keeps_the_output_matrix(self) -> None:
        """NV12 and a software round trip through yuv420p agree."""
        frame = flat_frame(*COLOURS[0])
        for curve in ("hable", "bt2408_hable"):
            with self.subTest(curve=curve):
                chain = GPU.format(curve=curve, peak=10)
                nv12 = run(frame, f"{chain},format=nv12")
                via_sws = run(frame, f"{chain},format=yuv420p,format=nv12")
                self.assertEqual(nv12, via_sws)

    def test_planted_wrong_matrix_is_refused(self) -> None:
        """A frame mislabelled as BT.2020 must differ by more than 1."""
        frame = flat_frame(*COLOURS[0])
        chain = GPU.format(curve="bt2408_hable", peak=10)
        right = run(frame, f"{chain},format=yuv420p")
        wrong = run(frame, f"{chain},setparams=colorspace=bt2020nc,"
                           "scale=out_color_matrix=bt709,format=yuv420p")  # fmt: skip
        self.assertGreater(worst_difference(centre_yuv(right), centre_yuv(wrong)), 1)


@unittest.skipUnless(FFMPEG and DEVICE, "set OCL_FFMPEG and OCL_DEVICE")
class Bt2408HableTest(unittest.TestCase):
    """0017: the GPU bt2408_hable path must match the CPU path."""

    def test_gpu_matches_cpu(self) -> None:
        """Every flat colour is within one code value of the CPU result."""
        for colour in COLOURS:
            with self.subTest(colour=colour):
                frame = flat_frame(*colour)
                cpu = centre_yuv(run(frame, CPU.format(peak=10)))
                gpu = centre_yuv(run(frame, GPU.format(curve="bt2408_hable", peak=10)
                                     + ",format=yuv420p"))  # fmt: skip
                self.assertLessEqual(worst_difference(cpu, gpu), 1, f"cpu {cpu} gpu {gpu}")

    def test_planted_wrong_peak_is_refused(self) -> None:
        """Four times the peak must differ by more than 1."""
        worst = 0
        for colour in COLOURS:
            frame = flat_frame(*colour)
            cpu = centre_yuv(run(frame, CPU.format(peak=10)))
            gpu = centre_yuv(run(frame, GPU.format(curve="bt2408_hable", peak=40)
                                 + ",format=yuv420p"))  # fmt: skip
            worst = max(worst, worst_difference(cpu, gpu))
        self.assertGreater(worst, 1)


@unittest.skipUnless(FFMPEG and DEVICE, "set OCL_FFMPEG and OCL_DEVICE")
class PeakDetectTest(unittest.TestCase):
    """0034: GPU peak detection must match CPU peak detection."""

    def worst_against_cpu_detection(self, gpu_chain: str) -> int:
        """Return the largest difference from the CPU run with detection."""
        worst = 0
        for colour in COLOURS:
            frame = flat_frame(*colour)
            cpu = centre_yuv(run(frame, CPU_DETECT.format(peak=0)))
            gpu = centre_yuv(run(frame, gpu_chain.format(curve="bt2408_hable", peak=0)
                                 + ",format=yuv420p"))  # fmt: skip
            worst = max(worst, worst_difference(cpu, gpu))
        return worst

    def test_gpu_detection_matches_cpu_detection(self) -> None:
        """Detected peaks give results within one code value."""
        self.assertLessEqual(self.worst_against_cpu_detection(GPU_DETECT), 1)

    def test_planted_static_peak_is_refused(self) -> None:
        """The static peak of a raw frame must differ by more than 1."""
        self.assertGreater(self.worst_against_cpu_detection(GPU), 1)


def state_problems(returncode: int, stdout: str, first: str = "ok") -> list[str]:
    """What is wrong with a run of the state test program.

    first is how the first frame of its retry case must end: ok or failed.
    """
    lines = stdout.splitlines()
    problems = [f"exit {returncode}"] if returncode else []
    frames = [line for line in lines if line[:1].isdigit()]
    if len(frames) != STATE_FRAMES:
        problems.append(f"{len(frames)} frame lines instead of {STATE_FRAMES}")
    problems += [line for line in frames if not line.endswith(" same")]
    refusals = [line for line in lines if " frames: " in line]
    if len(refusals) != STATE_REFUSALS:
        problems.append(f"{len(refusals)} refusal lines instead of {STATE_REFUSALS}")
    problems += [line for line in refusals if not line.endswith(": refused")]
    retries = [line for line in lines if line.startswith("retry: ")]
    if retries != [RETRY_LINE.format(first)]:
        problems.append(f"retry lines {retries}, the first frame should be {first}")
    return problems


def run_state_tool(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the state test program on the device under test."""
    return subprocess.run(  # nosec B603 - test argv uses explicit fixture tool paths and values.
        [STATE_TOOL, DEVICE], capture_output=True, text=True, timeout=300, check=False, env=env
    )


class StateOutputTest(unittest.TestCase):
    """The reader of the program's output must not pass a short or bad run."""

    good = (
        "retry: first ok, next same\n"
        + "".join(f"{i} hdr10 same\n" for i in range(STATE_FRAMES))
        + "".join(f"smpte170m after {i} frames: refused\n" for i in range(STATE_REFUSALS))
    )

    def test_good_output_passes(self) -> None:
        """A complete run without a difference has no problems."""
        self.assertEqual(state_problems(0, self.good), [])
        failed = self.good.replace("first ok", "first failed")
        self.assertEqual(state_problems(0, failed, "failed"), [])

    def test_bad_output_is_refused(self) -> None:
        """Each kind of bad run is reported."""
        for name, code, text in (
            ("exit code", 1, self.good),
            ("no output", 0, ""),
            ("different frame", 0, self.good.replace("hdr10 same", "hdr10 DIFF", 1)),
            ("accepted matrix", 0, self.good.replace(": refused", ": NOT REFUSED", 1)),
            ("no retry line", 0, self.good.replace("retry: ", "", 1)),
            ("different retry", 0, self.good.replace("next same", "next DIFF", 1)),
            ("unexpected failure", 0, self.good.replace("first ok", "first failed", 1)),
        ):
            with self.subTest(name):
                self.assertTrue(state_problems(code, text))


@unittest.skipUnless(DEVICE and STATE_TOOL, "set OCL_DEVICE and add tonemap_opencl to PATH")
class FrameStateTest(unittest.TestCase):
    """0030: a change of frame properties must not leave stale state."""

    def test_each_frame_matches_a_fresh_filter(self) -> None:
        """The program reports ten equal frames and two refusals."""
        done = run_state_tool(dict(os.environ))
        self.assertEqual(state_problems(done.returncode, done.stdout), [], done.stderr[-2000:])

    def test_a_failed_buffer_does_not_break_the_next_frame(self) -> None:
        """Whichever buffer fails on the first frame, the next frame is right."""
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp, "ocl_fault.so").resolve()
            helpers.compile_shared(FAULT_SOURCE, lib)
            for call in range(FILTER_BUFFERS + 1, 2 * FILTER_BUFFERS + 1):
                with self.subTest(call=call):
                    done = run_state_tool(
                        {**os.environ, "LD_PRELOAD": str(lib), "VMAFX_OCL_FAULT": str(call)}
                    )
                    marker = f"ocl_fault: injected clCreateBuffer failure (call {call})"
                    self.assertIn(marker, done.stderr)
                    self.assertEqual(
                        state_problems(done.returncode, done.stdout, "failed"),
                        [],
                        done.stderr[-2000:],
                    )


if __name__ == "__main__":
    unittest.main()
