# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Check the compiled SPIR-V def-use slice behind the port-parity shader site."""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from scripts import spirv_slice, sweep_port_parity, sweep_vulkan_features
from tests.helpers import frag_site, skip_without_slice_tools

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "port_parity_spirv"
DEADLINE_SECONDS = 60
HEADER = (
    "#version 450\n"
    "layout(binding=0, r32ui) readonly uniform uimage2D img;\n"
    "layout(location=0) out uint color;\n"
)
LOAD = "imageLoad(img, ivec2(0)).r"

# (fixture, kind, expected site line or "none"); the oracle after the host overrides.
ORACLE = (
    ("r46e-review-0", "clamp", "7"),
    ("r46e-review-1", "clamp", "7"),
    ("r46e-review-2", "clamp", "7"),
    ("r46e-review-3", "clamp", "7"),
    ("r46-grouped", "clamp", "6"),
    ("r46-call", "clamp", "7"),
    ("r46-inert", "clamp", "6"),
    ("r45-reuse", "clamp", "6"),
    ("r44-used", "clamp", "5"),
    ("r45-unused", "clamp", "none"),
    ("r45-overwrite", "clamp", "none"),
    ("r44-discarded", "clamp", "none"),
    ("r43-discarded", "clamp", "none"),
    ("r43-right", "clamp", "5"),
    ("r43-selected", "clamp", "5"),
    ("r41-conditional", "clamp", "5"),
    ("r45-index", "clamp", "none"),
    ("r34-4716299787", "mask", "5"),
    ("r34-4716299799", "mask", "5"),
    ("r34-4716299805", "mask", "8"),
    ("r34-4716299810", "mask", "6"),
    ("r34-4716299813", "mask", "5"),
    ("r34-4716299820", "mask", "5"),
    ("r35-0", "mask", "none"),
    ("r35-1", "mask", "13"),
    ("r35-2", "mask", "none"),
    ("r35-3", "mask", "none"),
    ("r32-overload", "clamp", "none"),
    ("r32-overload", "mask", "none"),
    ("r33-bare-cr", "clamp", "none"),
    ("r33-bare-cr", "mask", "none"),
    ("r34-extra-0", "clamp", "none"),
    ("r34-extra-0", "mask", "none"),
    ("r34-extra-1", "clamp", "none"),
    ("r34-extra-1", "mask", "none"),
    ("r34-extra-2", "clamp", "none"),
    ("r34-extra-2", "mask", "none"),
    ("r34-extra-3", "clamp", "none"),
    ("r34-extra-3", "mask", "none"),
)

ADDRESS_HEADER = HEADER.replace(
    "layout(location",
    "layout(std430, binding=1) readonly buffer B { uint d[8]; } b;\nlayout(location",
)

# (name, kind, source, expected class substring, expected site line, expected unknown reason)
PLANTED = (
    (
        "contributing",
        "clamp",
        HEADER + "void main() {\n    color = clamp(" + LOAD + ", 0u, 7u);\n}\n",
        "contributing",
        "5",
        "",
    ),
    (
        "discarded",
        "clamp",
        HEADER + "void main() {\n    uint v = clamp(" + LOAD + ", 0u, 7u);\n    color = 1u;\n}\n",
        "discarded",
        "",
        "",
    ),
    (
        "address_only",
        "clamp",
        ADDRESS_HEADER + "void main() {\n    color = b.d[clamp(" + LOAD + ", 0u, 7u)];\n}\n",
        "address-only",
        "",
        "",
    ),
    (
        "unknown",
        "clamp",
        HEADER
        + "void main() {\n    uint a[4];\n    a[0] = clamp("
        + LOAD
        + ", 0u, 7u);\n"
        + "    a[1] = 0u;\n    a[2] = 0u;\n    a[3] = 0u;\n"
        + "    color = a[uint(gl_FragCoord.x) & 3u];\n}\n",
        "unknown",
        "",
        "slice passes surviving Function variable",
    ),
    (
        "lone_cr",
        "mask",
        HEADER + "void main() {\r    color = " + LOAD + " & 0xffu;\n}\n",
        "contributing",
        "5",
        "",
    ),
    (
        "switch_const",
        "mask",
        HEADER
        + "void main() {\n    uint px = "
        + LOAD
        + ";\n    switch (0) {\n    case 0:\n"
        + "        px = 0u;\n    case 1:\n        color = px & 0xffu;\n        break;\n    }\n}\n",
        "discarded",
        "",
        "",
    ),
)


def analyse(name: str, source: str, kind: str, stage: str = "frag") -> spirv_slice.Analysis:
    """Run the slice on one source, skipping when a SPIR-V tool is missing."""
    skip_without_slice_tools()
    return spirv_slice.analyse_shader(
        name, source, kind, stage, time.monotonic() + DEADLINE_SECONDS
    )


def line_of(site: str) -> str:
    """Reduce a site cell to its line number, or none."""
    return site.rpartition(":")[2] if site else "none"


class OracleTest(unittest.TestCase):
    """Compare the slice with the ground-truth rows of the review oracle."""

    def test_oracle_rows(self) -> None:
        """Every oracle fixture and kind yields the expected site line or none."""
        for fixture, kind, want in ORACLE:
            with self.subTest(fixture=fixture, kind=kind):
                path = FIXTURES / f"{fixture}.frag"
                source = path.read_text(encoding="utf-8", newline="")
                got = frag_site(path.name, source, kind)
                self.assertEqual(line_of(got or ""), want, got)

    def test_fixture_count(self) -> None:
        """The fixture directory holds the 33 oracle fixtures, each named by the oracle."""
        names = sorted(path.stem for path in FIXTURES.glob("*.frag"))
        self.assertEqual(len(names), 33)
        self.assertEqual(sorted({row[0] for row in ORACLE}), names)


class PlantedCaseTest(unittest.TestCase):
    """Run the six planted analyser cases as named tests."""

    def check(self, name: str) -> None:
        """Assert one planted case's class, site and unknown reason."""
        for case, kind, source, want_class, want_site, want_reason in PLANTED:
            if case != name:
                continue
            result = analyse(f"{case}.frag", source, kind)
            self.assertIn(want_class, result.classes, result)
            self.assertEqual(
                line_of(result.state.detail if result.state.state == "site" else ""),
                want_site or "none",
            )
            if want_reason:
                self.assertEqual(
                    (result.state.state, result.state.detail), ("unknown", want_reason)
                )
            else:
                self.assertNotEqual(result.state.state, "unknown", result)
            return
        self.fail(f"no planted case {name}")

    def test_contributing(self) -> None:
        """A clamp of the load stored to the output is a site on the load line."""
        self.check("contributing")

    def test_discarded(self) -> None:
        """A clamp whose result is overwritten is discarded and gives no site."""
        self.check("discarded")

    def test_address_only(self) -> None:
        """A clamp used only as an array index gives address-only and no site."""
        self.check("address_only")

    def test_unknown_function_variable(self) -> None:
        """A slice passing a surviving Function variable is unknown with that reason."""
        self.check("unknown")

    def test_lone_cr(self) -> None:
        """A lone carriage return does not hide the load line from OpLine."""
        self.check("lone_cr")

    def test_switch_const(self) -> None:
        """A constant switch selector folds, so the overwritten load is discarded."""
        self.check("switch_const")


class ReviewExampleTest(unittest.TestCase):
    """Cover the two examples of the comma-operator review thread."""

    def clamp_source(self, value: str) -> str:
        """Return a fragment shader that clamps the given value expression."""
        return HEADER + f"void main() {{\n    color = clamp(\n{value},\n0u, 7u);\n}}\n"

    def test_comma_operator_discards_load(self) -> None:
        """A load left of a comma in a conditional middle operand does not reach clamp."""
        value = "gl_FragCoord.x > 0.0\n? " + LOAD + ", 0u\n: 0u"
        got = frag_site("review.frag", self.clamp_source(value), "clamp")
        self.assertIsNone(got)

    def test_conditional_selected_load_credited(self) -> None:
        """A load that the conditional selects keeps its clamp site."""
        value = "gl_FragCoord.x > 0.0 ? " + LOAD + " : 0u"
        got = frag_site("review.frag", self.clamp_source(value), "clamp")
        self.assertEqual(line_of(got or ""), "6")

    def test_comma_right_operand_credited(self) -> None:
        """A load on the right of the comma operator is the selected value and counts."""
        value = "gl_FragCoord.x > 0.0 ? (0u, " + LOAD + ") : 0u"
        got = frag_site("review.frag", self.clamp_source(value), "clamp")
        self.assertEqual(line_of(got or ""), "6")


class ShiftOperandTest(unittest.TestCase):
    """A load holds a shift only as the shifted value, never as the shift amount."""

    def shift_site(self, expr: str) -> str | None:
        """Return the shift site of a fragment shader that stores the expression."""
        source = HEADER + f"void main() {{\n    color = {expr};\n}}\n"
        return frag_site("shift.frag", source, "shift")

    def test_load_as_shift_amount_is_not_a_site(self) -> None:
        """A load only in the shift amount is not the shifted value."""
        self.assertIsNone(self.shift_site(f"uint(gl_FragCoord.x) >> ({LOAD} & 7u)"))

    def test_load_as_shifted_value_is_a_site(self) -> None:
        """A load as the shifted value is a site on the load line."""
        self.assertEqual(line_of(self.shift_site(f"{LOAD} >> 4u") or ""), "5")


class ClipAndFailureTest(unittest.TestCase):
    """Check the clip rule and the tool-failure states."""

    def test_clip_without_call_is_none(self) -> None:
        """A shader with no CLIP or av_clip call token has no clip site."""
        source = HEADER + "void main() { color = " + LOAD + "; }\n"
        self.assertIsNone(frag_site("c.frag", source, "clip"))

    def test_clip_call_is_unknown(self) -> None:
        """A CLIP call has no SPIR-V form after inlining, so the state is unknown."""
        source = HEADER + "void main() { color = CLIP(" + LOAD + ", 0u, 7u); }\n"
        got = frag_site("c.frag", source, "clip")
        self.assertEqual(got, "unknown: clip has no SPIR-V form after inlining")

    def test_clip_call_in_comment_is_none(self) -> None:
        """A CLIP token inside a comment is not a call."""
        source = HEADER + "// CLIP(x)\nvoid main() { color = " + LOAD + "; }\n"
        self.assertIsNone(frag_site("c.frag", source, "clip"))

    def test_compile_failure_is_unknown_with_tool(self) -> None:
        """A shader that fails to compile is unknown and names glslangValidator."""
        got = frag_site("bad.frag", "#version 450\nvoid main() { not valid }\n", "mask")
        self.assertIsNotNone(got)
        self.assertTrue((got or "").startswith("unknown: glslangValidator failed:"), got)

    def test_failed_step_detail_names_shader_not_temp_path(self) -> None:
        """A compile failure detail is the first error line with the shader name and line."""
        source = "#version 450\nlayout(local_size_x = 1) in;\nvoid main() {\n  s = 1;\n}\n"
        got = frag_site("named.comp.glsl", source, "mask", "comp") or ""
        prefix = "unknown: glslangValidator failed: ERROR: "
        self.assertTrue(got.startswith(prefix), got)
        self.assertIn("named.comp.glsl:4", got)
        self.assertNotIn(tempfile.gettempdir(), got)
        self.assertNotIn("in.glsl", got)

    def test_first_line_falls_back_to_first_non_empty_line(self) -> None:
        """Tool output with no error line keeps its first non-empty line."""
        text = "\n  warning: odd  \nnote: more\n"
        self.assertEqual(spirv_slice.first_line(text), "warning: odd")
        self.assertEqual(spirv_slice.first_line("\n\n"), "no diagnostic")
        mixed = "/t/in.glsl\nERROR: /t/in.glsl:4: bad | x\n"
        scrub = (("/t/in.glsl", "s.glsl"),)
        self.assertEqual(spirv_slice.first_line(mixed, scrub), "ERROR: s.glsl:4: bad / x")

    def test_unsupported_kind_is_none(self) -> None:
        """A kind the slice does not know gives none, never a site."""
        source = HEADER + "void main() { color = " + LOAD + " & 0xffu; }\n"
        self.assertIsNone(frag_site("k.frag", source, "other"))

    def test_missing_tool_raises(self) -> None:
        """A missing tool stops the sweep instead of returning none."""
        skip_without_slice_tools()
        source = HEADER + "void main() { color = " + LOAD + " & 0xffu; }\n"
        absent = Path("/nonexistent/glslangValidator")
        with (
            unittest.mock.patch.object(spirv_slice, "TOOLS", (absent,)),
            self.assertRaises(sweep_vulkan_features.VulkanFeatureSweepError),
        ):
            spirv_slice.analyse_shader("m.frag", source, "mask", "frag", time.monotonic() + 60)

    def test_site_names_shader_path(self) -> None:
        """The site cell carries the shader path given by the caller."""
        source = HEADER + "void main() { color = " + LOAD + " & 0xffu; }\n"
        self.assertEqual(frag_site("dir/x.frag", source, "mask"), "dir/x.frag:4")

    def test_failed_tool_error_on_standard_output_is_reported(self) -> None:
        """A failed tool that writes its error only to standard output names it in the message."""
        program = "import sys; print('ERROR: out.glsl:2: on stdout'); sys.exit(2)"
        with self.assertRaises(sweep_vulkan_features.VulkanFeatureSweepError) as caught:
            sweep_vulkan_features.run_tool(
                [sys.executable, "-c", program], time.monotonic() + 60, 4096, "fake"
            )
        self.assertIn("fake failed: ERROR: out.glsl:2: on stdout", str(caught.exception))

    def test_failed_tool_error_on_standard_error_is_reported(self) -> None:
        """A failed tool that writes its error only to standard error names it in the message."""
        program = "import sys; sys.stderr.write('ERROR: err.glsl:2: on stderr\\n'); sys.exit(2)"
        with self.assertRaises(sweep_vulkan_features.VulkanFeatureSweepError) as caught:
            sweep_vulkan_features.run_tool(
                [sys.executable, "-c", program], time.monotonic() + 60, 4096, "fake"
            )
        self.assertIn("fake failed: ERROR: err.glsl:2: on stderr", str(caught.exception))

    def test_failed_step_detail_reads_error_line_from_standard_output(self) -> None:
        """A failed step keeps the error line printed after a file line on standard output."""
        program = "import sys; print('x.glsl'); print('ERROR: x.glsl:3: bad'); sys.exit(2)"
        with self.assertRaises(spirv_slice.ToolFailure) as caught:
            spirv_slice.run_step(
                "compile", Path(sys.executable), ["-c", program], time.monotonic() + 60
            )
        self.assertEqual(caught.exception.detail, "ERROR: x.glsl:3: bad")


class AnalysisLimitTest(unittest.TestCase):
    """Check that each analysis limit fails closed to unknown and names itself."""

    SOURCE = (
        HEADER + "void main() { uint t[2][2]; t[1][1] = " + LOAD + "; color = t[1][1] & 0xffu; }\n"
    )

    def analyse(self) -> spirv_slice.SliceState:
        """Return the verdict of SOURCE for the mask kind."""
        skip_without_slice_tools()
        deadline = time.monotonic() + DEADLINE_SECONDS
        return spirv_slice.analyse_shader("l.frag", self.SOURCE, "mask", "frag", deadline).state

    def measure(self, owner: object, name: str, probe) -> int:
        """Run SOURCE once with `owner.name` wrapped and return the largest probe value seen."""
        seen: list[int] = []
        original = getattr(owner, name)

        def wrapper(*args, **kwargs):
            """Call the original and record what the probe reads from its arguments."""
            result = original(*args, **kwargs)
            seen.append(probe(args, result))
            return result

        with unittest.mock.patch.object(owner, name, wrapper):
            self.analyse()
        return max(seen)

    def assert_limit(self, name: str, size: int, reason: str) -> None:
        """At `size` the verdict equals the unlimited one; one below it is unknown with reason."""
        baseline = self.analyse()
        self.assertEqual(baseline.state, "site", baseline)
        with unittest.mock.patch.object(spirv_slice, name, size):
            self.assertEqual(self.analyse(), baseline)
        with unittest.mock.patch.object(spirv_slice, name, size - 1):
            got = self.analyse()
        self.assertEqual(got, spirv_slice.SliceState("unknown", reason.format(size - 1)))

    def test_instruction_limit_boundary(self) -> None:
        """MAX_INSTR: the longest disassembly passes at its length and fails one below."""
        skip_without_slice_tools()
        deadline = time.monotonic() + DEADLINE_SECONDS
        raw, can = spirv_slice.build(self.SOURCE, "frag", deadline, "m.frag")
        size = max(len(raw.splitlines()), len(can.splitlines()))
        self.assert_limit("MAX_INSTR", size, "instruction limit {} exceeded")

    def test_step_limit_boundary(self) -> None:
        """MAX_STEPS: the longest slice passes at its step count and fails one below."""
        size = self.measure(spirv_slice, "propagate", lambda args, result: result.steps)
        self.assertGreater(size, 1)
        self.assert_limit("MAX_STEPS", size, "step limit {} exceeded")

    def test_pointer_chain_limit_boundary(self) -> None:
        """MAX_ROOT: the longest pointer chain passes at its length and fails one below."""

        def hops(args, result) -> int:
            """Count the parent hops from the queried id to its base."""
            module, pid = args
            count = 0
            while pid in module.parent:
                pid = module.parent[pid]
                count += 1
            return count

        size = self.measure(spirv_slice.Module, "root", hops)
        self.assertGreaterEqual(size, 1)
        self.assert_limit("MAX_ROOT", size, "pointer chain limit {} exceeded")


class CpuCommaOperatorTest(unittest.TestCase):
    """Check that a C comma operator discards a read inside a conditional operand."""

    def test_clip_and_clamp_negative(self) -> None:
        """A read left of a comma in the conditional middle gives no site."""
        for call in ("av_clip", "clamp"):
            with self.subTest(call=call):
                line = f"x = {call}(c ? src[i], 0 : 0, 0, 7);"
                self.assertEqual(sweep_port_parity.cpu_sites(line), [])

    def test_clip_and_clamp_positive(self) -> None:
        """A read the conditional selects keeps its site."""
        for call, kind in (("av_clip", "clip"), ("clamp", "clamp")):
            with self.subTest(call=call):
                line = f"x = {call}(c ? src[i] : 0, 0, 7);"
                self.assertEqual(sweep_port_parity.cpu_sites(line), [(1, kind)])

    def test_clip_and_clamp_boundary(self) -> None:
        """A read right of the comma operator is the selected value and keeps its site."""
        for call, kind in (("av_clip", "clip"), ("clamp", "clamp")):
            with self.subTest(call=call):
                line = f"x = {call}((c ? (j, src[i]) : 0), 0, 7);"
                self.assertEqual(sweep_port_parity.cpu_sites(line), [(1, kind)])

    def test_nested_conditional_negative(self) -> None:
        """A comma in a nested conditional middle also discards the left read."""
        line = "x = av_clip(c ? (d ? src[i], 0 : 1) : 0, 0, 7);"
        self.assertEqual(sweep_port_parity.cpu_sites(line), [])


COMP_HEAD = (
    "#version 450\n"
    "layout(local_size_x=1) in;\n"
    "layout(binding=0, r32ui) readonly uniform uimage2D img;\n"
    "layout(binding=1, r32ui) writeonly uniform uimage2D out_img;\n"
    "layout(push_constant) uniform P { int plane; uint value; } pc;\n"
)
HELPER_LOADS = (
    "uint helper() {\n"
    "    if (pc.plane == 0) {\n"
    "        return imageLoad(img, ivec2(0)).r;\n"
    "    } else if (pc.plane == 1) {\n"
    "        return imageLoad(img, ivec2(1)).r;\n"
    "    }\n"
    "    return imageLoad(img, ivec2(2)).r;\n"
    "}\n"
)
HELPER_PLAIN = (
    HELPER_LOADS.replace("imageLoad(img, ivec2(0)).r", "pc.value")
    .replace("imageLoad(img, ivec2(1)).r", "pc.value + 1u")
    .replace("imageLoad(img, ivec2(2)).r", "pc.value + 2u")
)
MAIN_ONCE = (
    "void main() {\n    uint v = helper() >> 2u;\n    imageStore(out_img, ivec2(0), uvec4(v));\n}\n"
)
MAIN_TWICE = (
    "void main() {\n"
    "    uint a = helper();\n"
    "    imageStore(out_img, ivec2(0), uvec4(a));\n"
    "    uint b = helper() >> 2u;\n"
    "    imageStore(out_img, ivec2(1), uvec4(b));\n"
    "}\n"
)


def first_load_line(source: str) -> str:
    """Return the 1-based line of the first imageLoad in the source."""
    for number, text in enumerate(source.splitlines(), start=1):
        if "imageLoad(" in text:
            return str(number)
    raise AssertionError("no imageLoad in source")


def canonical_text(source: str) -> str:
    """Return the canonical disassembly of a compute source from build()."""
    skip_without_slice_tools()
    deadline = time.monotonic() + DEADLINE_SECONDS
    return spirv_slice.build(source, "comp", deadline, "ret.comp")[1]


class ReturnFlowTest(unittest.TestCase):
    """A load returned from a helper function follows to the shift of the call result."""

    def shift_site(self, source: str) -> str:
        """Return the shift site line of a compute source, or none."""
        result = analyse("ret.comp", source, "shift", "comp")
        detail = result.state.detail if result.state.state == "site" else ""
        return line_of(detail)

    def test_returned_load_is_a_site_after_merge_return(self) -> None:
        """A load returned from each branch of a helper is a site and the call is inlined."""
        source = COMP_HEAD + HELPER_LOADS + MAIN_ONCE
        self.assertEqual(self.shift_site(source), first_load_line(source))
        self.assertEqual(canonical_text(source).count("OpFunctionCall"), 0)

    def test_returned_load_follows_surviving_call(self) -> None:
        """Without merge-return the call survives and the return still reaches the shift."""
        source = COMP_HEAD + HELPER_LOADS + MAIN_TWICE
        passes = tuple(p for p in spirv_slice.OPT_PASSES if p != "--merge-return")
        with unittest.mock.patch.object(spirv_slice, "OPT_PASSES", passes):
            self.assertGreater(canonical_text(source).count("OpFunctionCall"), 0)
            self.assertEqual(self.shift_site(source), first_load_line(source))

    def test_returned_push_constant_is_not_a_site(self) -> None:
        """A helper returning push-constant values, shifted by main, gives no site."""
        source = COMP_HEAD + HELPER_PLAIN + MAIN_ONCE
        self.assertEqual(self.shift_site(source), "none")


if __name__ == "__main__":
    unittest.main()
