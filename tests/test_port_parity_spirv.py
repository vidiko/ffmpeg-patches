# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Check the compiled SPIR-V def-use slice behind the port-parity shader site."""

from __future__ import annotations

import subprocess  # nosec B404 - TimeoutExpired type only, no process started here.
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
                # Path.read_text takes newline only from Python 3.13; open() keeps 3.12 working.
                with path.open(encoding="utf-8", newline="") as stream:
                    source = stream.read()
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

    def test_comma_after_nested_conditional_discards_it(self) -> None:
        """An outer comma discards a whole unparenthesized nested conditional holding the read."""
        for call in ("av_clip", "clamp"):
            with self.subTest(call=call):
                line = f"x = {call}(c ? d ? src[i] : 1, 0 : 0, 0, 7);"
                self.assertEqual(sweep_port_parity.cpu_sites(line), [])

    def test_nested_conditional_without_comma_keeps_the_site(self) -> None:
        """Without the outer comma the nested conditional may select the read."""
        line = "x = av_clip(c ? d ? src[i] : 1 : 0, 0, 7);"
        self.assertEqual(sweep_port_parity.cpu_sites(line), [(1, "clip")])


class CpuSampleReadNameTest(unittest.TestCase):
    """A src array read matches only the whole identifier src."""

    def test_name_ending_in_src_is_no_sample_read(self) -> None:
        """A mask on flags_not_src[i] is no sample normalization."""
        self.assertEqual(sweep_port_parity.cpu_sites("x = flags_not_src[i] & 0xffu;"), [])

    def test_src_read_keeps_its_site(self) -> None:
        """Positive controls: a bare src read and a member src read keep their mask site."""
        for line in ("x = src[i] & 0xffu;", "x = s->src[i] & 0xffu;"):
            with self.subTest(line=line):
                self.assertEqual(sweep_port_parity.cpu_sites(line), [(1, "mask")])


FOR_BODY = "void f(void)\n{\n    %s\n}\n"


class CpuForInitOverwriteTest(unittest.TestCase):
    """A later plain assignment in the for-init clause ends the sample binding of its target."""

    def test_later_assignment_to_the_bound_name_drops_the_binding(self) -> None:
        """for (v = src[0], v = flags; v & 0xffu;) masks flags, not the sample."""
        source = FOR_BODY % "for (v = src[0], v = flags; v & 0xffu; ) {}"
        self.assertEqual(sweep_port_parity.cpu_sites(source), [])

    def test_later_initializers_of_other_targets_keep_the_binding(self) -> None:
        """Writes to another name, a member, or a compound update keep the sample binding."""
        for init in ("v = src[0], w = flags", "v = src[0], p->v = flags", "v = src[0], v += 1"):
            with self.subTest(init=init):
                source = FOR_BODY % f"for ({init}; v & 0xffu; ) {{}}"
                self.assertEqual(sweep_port_parity.cpu_sites(source), [(3, "mask")])

    def test_identity_assignment_keeps_the_binding(self) -> None:
        """v = v and v = (v) store the sample again, so the condition still masks it."""
        for init in ("v = src[0], v = v", "v = src[0], v = (v)", "v = src[0], (v) = ( v )"):
            with self.subTest(init=init):
                source = FOR_BODY % f"for ({init}; v & 0xffu; ) {{}}"
                self.assertEqual(sweep_port_parity.cpu_sites(source), [(3, "mask")])

    def test_assignment_that_may_not_run_keeps_the_binding(self) -> None:
        """An assignment in a ternary branch or after && or || may be skipped at run time."""
        inits = (
            "v = src[0], c ? v = flags : 0",
            "v = src[0], c ? 0 : (v = flags)",
            "v = src[0], c ? (w = 1, v = flags) : 0",
            "v = src[0], c && (v = flags)",
            "v = src[0], c || (v = flags)",
        )
        for init in inits:
            with self.subTest(init=init):
                source = FOR_BODY % f"for ({init}; v & 0xffu; ) {{}}"
                self.assertEqual(sweep_port_parity.cpu_sites(source), [(3, "mask")])

    def test_assignment_that_always_runs_still_drops_the_binding(self) -> None:
        """Boundary: each write here always runs and may store another value, so the binding
        ends: it follows a closed conditional, or its value is conditional, longer, or another
        name."""
        inits = (
            "v = src[0], c ? 1 : 0, v = flags",
            "v = src[0], (c ? 1 : 0), v = flags",
            "v = src[0], (c && d), v = flags",
            "v = src[0], g(c ? 1 : 0, v = flags)",
            "v = src[0], v = c ? flags : v",
            "v = src[0], v = v + flags",
            "v = src[0], v = vv",
        )
        for init in inits:
            with self.subTest(init=init):
                source = FOR_BODY % f"for ({init}; v & 0xffu; ) {{}}"
                self.assertEqual(sweep_port_parity.cpu_sites(source), [])

    def test_write_in_every_ternary_arm_drops_the_binding(self) -> None:
        """Every path through these ternaries replaces the sample before the condition masks:
        both arms write, or the ternary condition does."""
        inits = (
            "v = src[0], c ? (v = flags) : (v = other)",
            "v = src[0], (v = flags) ? 1 : 0",
            "v = src[0], c ? v = flags : (v = other)",
            "v = src[0], c ? (d ? (v = 1) : (v = 2)) : (v = 3)",
            "v = src[0], c ? d ? (v = 1) : (v = 2) : (v = 3)",
            "v = src[0], c && d ? (v = flags) : (v = other)",
            "v = src[0], g(c ? (v = flags) : (v = other))",
        )
        for init in inits:
            with self.subTest(init=init):
                source = FOR_BODY % f"for ({init}; v & 0xffu; ) {{}}"
                self.assertEqual(sweep_port_parity.cpu_sites(source), [])

    def test_ternary_arm_without_a_write_keeps_the_binding(self) -> None:
        """Boundary: one path keeps the sample, so the condition may still mask it."""
        inits = (
            "v = src[0], c ? (v = flags) : v",
            "v = src[0], c ? (v = flags) : (v = v)",
            "v = src[0], c ? (v = flags) : (w = other)",
            "v = src[0], c ? (v = flags) : d && (v = other)",
            "v = src[0], c ? d ? (v = 1) : 0 : (v = 3)",
            "v = src[0], e && (c ? (v = flags) : (v = other))",
        )
        for init in inits:
            with self.subTest(init=init):
                source = FOR_BODY % f"for ({init}; v & 0xffu; ) {{}}"
                self.assertEqual(sweep_port_parity.cpu_sites(source), [(3, "mask")])

    def test_write_in_an_unevaluated_operand_keeps_the_binding(self) -> None:
        """These sizeof, alignof and typeof operands have no variably modified type, so they
        are never evaluated, and _Generic never evaluates its controlling expression, so none
        of these writes runs."""
        inits = (
            "v = src[0], (void)sizeof(v = flags)",
            "v = src[0], (void)sizeof (v = flags)",
            "v = src[0], (void)sizeof((v) = flags)",
            "v = src[0], (void)__alignof__(v = flags)",
            "v = src[0], (void)sizeof(__typeof__(v = flags))",
            "v = src[0], (void)_Generic(v = flags, default: 0)",
        )
        for init in inits:
            with self.subTest(init=init):
                source = FOR_BODY % f"for ({init}; v & 0xffu; ) {{}}"
                self.assertEqual(sweep_port_parity.cpu_sites(source), [(3, "mask")])

    def test_write_in_an_unparenthesized_sizeof_operand_keeps_the_binding(self) -> None:
        """sizeof without grouping parentheses takes the whole unary expression after it as
        its operand (C11 6.5.3), postfix brackets and calls included, and none of these
        operands has variable length array type, so none of these writes runs."""
        inits = (
            "v = src[0], (void)sizeof _Generic(0, default: (v = flags))",
            "v = src[0], (void)sizeof arr[(v = flags)]",
            "v = src[0], (void)sizeof (arr)[(v = flags)]",
            "v = src[0], (void)sizeof (arr) [(v = flags)] ",
            "v = src[0], (void)sizeof *g((v = flags))",
        )
        for init in inits:
            with self.subTest(init=init):
                source = FOR_BODY % f"for ({init}; v & 0xffu; ) {{}}"
                self.assertEqual(sweep_port_parity.cpu_sites(source), [(3, "mask")])

    def test_write_beside_an_unevaluated_operand_still_drops_the_binding(self) -> None:
        """Boundary: the write runs outside the operand, or the callee only ends in sizeof."""
        inits = (
            "v = src[0], (void)sizeof(int), v = flags",
            "v = src[0], (void)sizeof x, v = flags",
            "v = src[0], g(sizeof x + (v = flags))",
            "v = src[0], g(sizeof x->y * (v = flags))",
            "v = src[0], g(sizeof(int), v = flags)",
            "v = src[0], my_sizeof(v = flags)",
        )
        for init in inits:
            with self.subTest(init=init):
                source = FOR_BODY % f"for ({init}; v & 0xffu; ) {{}}"
                self.assertEqual(sweep_port_parity.cpu_sites(source), [])

    def assert_init_sites(self, inits: tuple[str, ...], expected: list[tuple[int, str]]) -> None:
        """Check the CPU sites of a masked for loop under each for-init clause in inits."""
        for init in inits:
            with self.subTest(init=init):
                source = FOR_BODY % f"for ({init}; v & 0xffu; ) {{}}"
                self.assertEqual(sweep_port_parity.cpu_sites(source), expected)

    def test_write_in_the_chosen_generic_association_drops_the_binding(self) -> None:
        """_Generic evaluates the association it selects (C11 6.5.1.1p3), so a write in every
        association, or in a default association standing alone, always runs."""
        inits = (
            "v = src[0], (void)_Generic(0, default: (v = flags))",
            "v = src[0], (void)_Generic(0, default: v = flags)",
            "v = src[0], (void)_Generic(0, int: (v = flags), default: (v = other))",
            "v = src[0], (void)_Generic(0, default: c ? (v = flags), 0 : (v = other))",
            "v = src[0], (void)_Generic(c ? 0, 1 : 2, default: (v = flags))",
        )
        self.assert_init_sites(inits, [])

    def test_write_in_an_association_that_may_not_be_chosen_keeps_the_binding(self) -> None:
        """Boundary: the scan does not type the controlling expression, so an association
        without the write may be the one selected; the controlling expression never runs; a
        comma inside a then arm leaves the else arm without a write."""
        inits = (
            "v = src[0], (void)_Generic(x, int: (v = flags), default: 0)",
            "v = src[0], (void)_Generic(x, int: 0, default: (v = flags))",
            "v = src[0], (void)_Generic((v = flags), int: 0, default: 1)",
            "v = src[0], (void)_Generic(0, default: c ? (v = flags), 0 : 0)",
        )
        self.assert_init_sites(inits, [(3, "mask")])

    def test_unparenthesized_identity_in_a_ternary_arm_keeps_the_binding(self) -> None:
        """c ? v = v : (v = other) keeps the sample when c holds: the value of the identity
        assignment ends at the ':' that closes its arm."""
        inits = (
            "v = src[0], c ? v = v : (v = other)",
            "v = src[0], c ? v = (v) : (v = other)",
            "v = src[0], c ? (d ? v = v : (v = 1)) : (v = 2)",
        )
        self.assert_init_sites(inits, [(3, "mask")])

    def test_conditional_value_in_a_ternary_arm_still_drops_the_binding(self) -> None:
        """Boundary: the ':' of a conditional inside the value belongs to that value, so
        v = v ? flags : other replaces the sample."""
        self.assert_init_sites(("v = src[0], c ? v = v ? flags : other : (v = other)",), [])

    def test_write_in_a_variable_length_array_bound_drops_the_binding(self) -> None:
        """sizeof evaluates an operand of variable length array type (C11 6.5.3.4p2); a bound
        that holds an assignment is no integer constant expression (C11 6.6p3). Space after the
        group does not change its end."""
        inits = (
            "v = src[0], (void)sizeof(int[(v = flags)])",
            "v = src[0], (void)sizeof(int[(v = flags)]) ",
            "v = src[0], (void)sizeof(int[(v = flags)])\t",
            "v = src[0], (void)sizeof(unsigned char[(v = flags)])",
            "v = src[0], (void)sizeof (int[2][(v = flags)])",
            "v = src[0], (void)sizeof(struct s[(v = flags)])",
        )
        self.assert_init_sites(inits, [])

    def test_bound_that_may_not_run_keeps_the_binding(self) -> None:
        """Boundary: before the brackets an object or typedef name may make them a subscript, and
        before C23 bool is such a name unless stdbool.h defines it; a pointer declarator leaves
        the size unchanged, so evaluation is unspecified (C11 6.7.6.2p5); _Alignof never
        evaluates its operand (C11 6.5.3.4p3); && may skip. A typeof operand of variably
        modified type runs, but the scan still counts it as unevaluated."""
        inits = (
            "v = src[0], (void)sizeof(arr[(v = flags)])",
            "v = src[0], (void)sizeof(uint8_t[(v = flags)])",
            "v = src[0], (void)sizeof(bool[(v = flags)])",
            "v = src[0], (void)sizeof(int(*)[(v = flags)])",
            "v = src[0], (void)_Alignof(int[(v = flags)])",
            "v = src[0], (void)sizeof(__typeof__(int[(v = flags)]))",
            "v = src[0], (void)sizeof(int[1 + (c && (v = flags))])",
        )
        self.assert_init_sites(inits, [(3, "mask")])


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
        """Return the shift site line of a compute source, or its none or unknown verdict."""
        state = analyse("ret.comp", source, "shift", "comp").state
        return line_of(state.detail) if state.state == "site" else state.state

    def test_unknown_verdict_stays_unknown(self) -> None:
        """A slice that ends unknown is never read as none by the helper."""
        unknown = spirv_slice.Analysis(
            spirv_slice.SliceState("unknown", "spirv-opt timeout"), "", "0", "124", ""
        )
        with unittest.mock.patch.object(spirv_slice, "analyse_shader", return_value=unknown):
            self.assertEqual(self.shift_site(COMP_HEAD + HELPER_PLAIN + MAIN_ONCE), "unknown")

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


IMAGE_HEAD = (
    "#version 460\n"
    "layout(local_size_x = 8, local_size_y = 8) in;\n"
    "layout(set = 0, binding = 0, r32ui) uniform readonly uimage2D src;\n"
    "layout(set = 0, binding = 2, r32ui) uniform readonly uimage2D lut;\n"
    "layout(set = 0, binding = 1, r32ui) uniform writeonly uimage2D dst;\n"
    "void main()\n{\n"
    "    ivec2 p = ivec2(gl_GlobalInvocationID.xy);\n"
    "    uint m = imageLoad(src, p).x & 255u;\n"
)


class QuotedOperandTest(unittest.TestCase):
    """A quoted operand spanning lines is one record: its text is never an instruction."""

    TEXT = (
        '%1 = OpString "s.comp.glsl"\n'
        'OpSource GLSL 450 %1 "#version 450\n'
        "OpLine marks the source location.\n"
        '; quoted, not a comment, with an escaped \\" quote\n'
        'void main() {}\n"\n'
        "OpLine %1 7 0\n"
        "%5 = OpImageRead %uint %img %c\n"
    )

    def test_multiline_source_text_is_one_record(self) -> None:
        """Source lines inside the OpSource string neither parse nor move the current line."""
        try:
            insts = spirv_slice.parse(self.TEXT)
        except ValueError as exc:
            raise AssertionError(f"a quoted source line parsed as an instruction: {exc}") from exc
        else:
            self.assertEqual([i.op for i in insts], ["OpString", "OpSource", "OpImageRead"])
            self.assertEqual(insts[-1].line, 7)

    def test_unclosed_quote_keeps_the_rest_as_one_record(self) -> None:
        """An unclosed quote at the end of the text leaves one record, not a parse error."""
        records = spirv_slice.records(['OpSource GLSL 450 %1 "open', "OpLine a b c"])
        self.assertEqual(records, ['OpSource GLSL 450 %1 "open\nOpLine a b c'])

    def test_comment_line_reading_like_opline_keeps_the_site(self) -> None:
        """A -g build embeds a block comment line starting with OpLine; the site stays right."""
        source = (
            "#version 460\n/* Shift note.\nOpLine marks the source location.\n*/\n"
            "layout(local_size_x = 8, local_size_y = 8) in;\n"
            "layout(set = 0, binding = 0, r32ui) uniform readonly uimage2D src;\n"
            "layout(set = 0, binding = 1, r32ui) uniform writeonly uimage2D dst;\n"
            "void main()\n{\n"
            "    ivec2 p = ivec2(gl_GlobalInvocationID.xy);\n"
            "    uint v = imageLoad(src, p).x;\n"
            "    imageStore(dst, p, uvec4(v >> 2));\n}\n"
        )
        result = analyse("probe.comp.glsl", source, "shift", "comp")
        self.assertEqual(result.state, spirv_slice.SliceState("site", "probe.comp.glsl:11"))


class ImageReadOperandTest(unittest.TestCase):
    """A value used as an image-read coordinate is an address, not a data use."""

    def test_mask_as_lut_coordinate_is_address_only(self) -> None:
        """A masked value that only indexes a lookup image gives no site."""
        source = IMAGE_HEAD + (
            "    uint v = imageLoad(lut, ivec2(int(m), 0)).x;\n"
            "    imageStore(dst, p, uvec4(v));\n}\n"
        )
        result = analyse("addr.comp.glsl", source, "mask", "comp")
        self.assertEqual(result.state, spirv_slice.SliceState("none", ""))
        self.assertEqual(result.classes, "address-only:1")

    def test_mask_written_directly_is_a_site(self) -> None:
        """The same masked value stored as data is a site on its load line."""
        source = IMAGE_HEAD + "    imageStore(dst, p, uvec4(m));\n}\n"
        result = analyse("addr.comp.glsl", source, "mask", "comp")
        self.assertEqual(result.state, spirv_slice.SliceState("site", "addr.comp.glsl:9"))


ATOMIC_HEAD = (
    "#version 460\n"
    "layout(local_size_x = 8, local_size_y = 8) in;\n"
    "layout(set = 0, binding = 0, r32ui) uniform readonly uimage2D src;\n"
    "layout(set = 0, binding = 1, r32ui) uniform uimage2D acc;\n"
    "void main()\n{\n"
    "    ivec2 p = ivec2(gl_GlobalInvocationID.xy);\n"
    "    uint m = imageLoad(src, p).x & 255u;\n"
)


class AtomicCompareExchangeTest(unittest.TestCase):
    """A compare-exchange writes its Value operand; its Comparator is no write data."""

    def test_mask_only_in_the_comparator_is_no_site(self) -> None:
        """A masked comparator with a constant replacement value is a control dependence."""
        source = ATOMIC_HEAD + "    imageAtomicCompSwap(acc, p, m, 7u);\n}\n"
        result = analyse("swap.comp.glsl", source, "mask", "comp")
        self.assertEqual(result.state, spirv_slice.SliceState("unknown", "control-dependent only"))
        self.assertNotIn("contributing", result.classes)

    def test_mask_in_the_replacement_value_is_a_site(self) -> None:
        """The same mask as the replacement value is a site on its load line."""
        source = ATOMIC_HEAD + "    imageAtomicCompSwap(acc, p, 7u, m);\n}\n"
        result = analyse("swap.comp.glsl", source, "mask", "comp")
        self.assertEqual(result.state, spirv_slice.SliceState("site", "swap.comp.glsl:8"))


class VectorMaskTest(unittest.TestCase):
    """A mask by a composite constant such as uvec4(255u) is a mask normalization."""

    SOURCE = (
        "#version 460\n"
        "layout(local_size_x = 8, local_size_y = 8) in;\n"
        "layout(set = 0, binding = 0, rgba8ui) uniform readonly uimage2D src;\n"
        "layout(set = 0, binding = 1, rgba8ui) uniform writeonly uimage2D dst;\n"
        "void main()\n{\n"
        "    ivec2 p = ivec2(gl_GlobalInvocationID.xy);\n"
        "    uvec4 m = imageLoad(src, p) & uvec4(255u);\n"
        "    imageStore(dst, p, m);\n}\n"
    )

    def test_uvec4_mask_written_is_a_site(self) -> None:
        """The vector-masked texel stored as data is a site on its load line."""
        result = analyse("vec.comp.glsl", self.SOURCE, "mask", "comp")
        self.assertEqual(result.state, spirv_slice.SliceState("site", "vec.comp.glsl:8"))

    def test_uvec4_mask_written_unmasked_is_none(self) -> None:
        """Without the mask the same store gives no mask site."""
        source = self.SOURCE.replace(" & uvec4(255u)", "")
        result = analyse("vec.comp.glsl", source, "mask", "comp")
        self.assertEqual(result.state, spirv_slice.SliceState("none", ""))


DEADLINE_LOADS = 6
DEADLINE_TEXT = (
    "%uint = OpTypeInt 32 0\n"
    "%ptr = OpTypePointer Output %uint\n"
    "%out = OpVariable %ptr Output\n"
    "%c255 = OpConstant %uint 255\n"
    + "".join(
        f"%l{i} = OpImageRead %uint %img %c\nOpStore %out %l{i}\n" for i in range(DEADLINE_LOADS)
    )
    + "%m = OpBitwiseAnd %uint %x %c255\n"
)


class SharedDeadlineTest(unittest.TestCase):
    """The deadline is checked on work summed over every slice, not per slice."""

    def module(self, deadline: float) -> spirv_slice.Module:
        """Return the module of DEADLINE_TEXT under the given deadline."""
        return spirv_slice.Module(spirv_slice.parse(DEADLINE_TEXT), deadline)

    def test_short_slices_still_reach_the_deadline(self) -> None:
        """Many one-step slices exceed an expired deadline once their work sums to a stride."""
        live = spirv_slice.load_slices(self.module(time.monotonic() + DEADLINE_SECONDS))
        self.assertEqual(len(live), DEADLINE_LOADS)
        with (
            unittest.mock.patch.object(spirv_slice, "DEADLINE_STRIDE", 3),
            self.assertRaisesRegex(RuntimeError, "sweep deadline exceeded"),
        ):
            spirv_slice.load_slices(self.module(time.monotonic() - 1))

    def test_holder_scan_reaches_the_deadline(self) -> None:
        """The scan of a normalization against every slice checks the deadline too."""
        expired = self.module(time.monotonic() - 1)
        slices = spirv_slice.load_slices(expired)
        with (
            unittest.mock.patch.object(spirv_slice, "load_slices", return_value=slices),
            unittest.mock.patch.object(spirv_slice, "DEADLINE_STRIDE", 1),
            self.assertRaisesRegex(RuntimeError, "sweep deadline exceeded"),
        ):
            spirv_slice.classify_kind(expired, expired, "mask")


class ToolExceptionTest(unittest.TestCase):
    """A per-tool timeout or output limit leaves one shader unknown; the shared deadline stops."""

    def analyse_with(self, effects: list[object], deadline: float) -> spirv_slice.Analysis:
        """Run analyse_shader with run_tool returning or raising each effect in turn."""
        with (
            unittest.mock.patch.object(spirv_slice, "require_tool"),
            unittest.mock.patch.object(spirv_slice, "run_tool", side_effect=effects),
        ):
            return spirv_slice.analyse_shader(
                "t.comp", "void main() {}\n", "mask", "comp", deadline
            )

    def test_tool_timeout_is_unknown(self) -> None:
        """A spirv-opt run past its own cap is unknown on the opt step, not an escape."""
        timeout = subprocess.TimeoutExpired([str(spirv_slice.SPIRV_OPT)], 120)
        got = self.analyse_with(["", timeout], time.monotonic() + DEADLINE_SECONDS)
        reason = f"{spirv_slice.SPIRV_OPT.name} failed: timed out after 120 s"
        self.assertEqual(got, (spirv_slice.SliceState("unknown", reason), "", "0", "1", "na"))

    def test_output_limit_is_unknown(self) -> None:
        """A disassembly over the output limit is unknown on the dis step."""
        limit = RuntimeError("spirv-dis limit exceeded: 9 > 8")
        got = self.analyse_with(["", "", "", limit], time.monotonic() + DEADLINE_SECONDS)
        reason = f"{spirv_slice.SPIRV_DIS.name} failed: spirv-dis limit exceeded: 9 > 8"
        self.assertEqual(got, (spirv_slice.SliceState("unknown", reason), "", "0", "0", "0"))

    def test_exhausted_shared_deadline_still_stops(self) -> None:
        """With the shared deadline gone, a timeout or a limit stops the sweep instead."""
        for effect in (
            subprocess.TimeoutExpired([str(spirv_slice.GLSLANG)], 1),
            RuntimeError("spirv-dis limit exceeded: 9 > 8"),
        ):
            with (
                self.subTest(effect=type(effect).__name__),
                self.assertRaisesRegex(RuntimeError, "sweep deadline exceeded"),
            ):
                self.analyse_with([effect], time.monotonic() - 1)


if __name__ == "__main__":
    unittest.main()
