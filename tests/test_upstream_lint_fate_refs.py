# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Replay the fate-refs step on the FFmpeg pull 25724 FATE shapes and its allow-list bounds."""

from __future__ import annotations

import tempfile
import unittest
import unittest.mock
from collections.abc import Callable
from pathlib import Path

from scripts import upstream_lint, upstream_lint_fate_refs
from tests.helpers import run_git

MAK = "tests/fate/filter-video.mak"
REF = "tests/ref/fate/filter-find_rect-"
METADATA = (
    "FILTER_METADATA_COMMAND = ffprobe$(PROGSSUF)$(EXESUF) -of compact=p=0 "
    "-show_entries frame=pts:frame_tags -bitexact -f lavfi\n"
)
OBJECT = "find_rect=object='$(TARGET_PATH)/tests/data/fate/find_rect_obj.pgm'"
PADDED = "color=black:s=4x4:d=2:r=1,pad=8:8:0:0:white,pad=64:64:16:16:black,format=yuv420p"
LARGE = "color=black:s=4x4:d=2:r=1,format=yuv420p"
# Test name -> (graph source, find_rect options) of the eight pull 25724 tests.
CASES = {
    "found": (PADDED, ""),
    "found-discard": (PADDED, ":discard=1"),
    "xmin-nodiscard": (PADDED, ":xmin=30:xmax=10:discard=0"),
    "xmin-discard": (PADDED, ":xmin=30:xmax=10:discard=1"),
    "ymin-nodiscard": (PADDED, ":ymin=30:ymax=10:discard=0"),
    "ymin-discard": (PADDED, ":ymin=30:ymax=10:discard=1"),
    "largeobj-nodiscard": (LARGE, ":discard=0"),
    "largeobj-discard": (LARGE, ":discard=1"),
}
DROPS = ("xmin-discard", "ymin-discard", "largeobj-discard")
PROBE_REF = "pts=0|tag:lavfi.rect.w=4\n"
HEADER_REF = "#tb 0: 1/1\n#media_type 0: video\n#codec_id 0: rawvideo\n#dimensions 0: 64x64\n"
FINDING_TAIL = "can exit 0 after an error"
# Synthetic tests/fate-run.sh: real FATE defines no ffprobe(), here it stands in for any function.
FATE_RUN = """#! /bin/sh

run(){
    $target_exec $target_path/"$@"
}

ffprobe(){
    run ffprobe "$@"
}

ffmpeg (){
    run ffmpeg "$@"
}

run_with_patched_temp(){
    create_tmp=$1
}

# helper(){ is a comment
    nested(){
        run "$@"
    }
x=$(target_path a)
"""
FUNCTIONS = frozenset({"run", "ffprobe", "ffmpeg", "run_with_patched_temp"})


def probe_cmd(name: str) -> str:
    """Return the submitted ffprobe CMD line of one find_rect test."""
    graph, options = CASES[name]
    return (
        f"fate-filter-find_rect-{name}: CMD = run $(FILTER_METADATA_COMMAND) "
        f'"{graph},{OBJECT}{options}"\n'
    )


def framecrc_cmd(name: str) -> str:
    """Return the framecrc -xerror CMD line the review asked for."""
    graph, options = CASES[name]
    return (
        f"fate-filter-find_rect-{name}: CMD = framecrc -xerror -filter_complex "
        f'"{graph},{OBJECT}{options}" -c:v rawvideo\n'
    )


SUBMITTED = METADATA + "".join(probe_cmd(name) for name in CASES)
REVIEWED = METADATA + "".join(
    framecrc_cmd(name) if name in DROPS else probe_cmd(name) for name in CASES
)


class CommandExpansionTest(unittest.TestCase):
    """Check make expansion before the empty-reference classifier runs."""

    def test_target_assignment_exposes_shell_syntax(self) -> None:
        """Expand a target assignment before checking for shell syntax."""
        commands = _expand_commands("fate-a: ARGS = ; true", "fate-a")
        self.assertEqual(commands["fate-a"], ["run tests/api/x$(EXESUF) ; true"])
        self.assertFalse(upstream_lint_fate_refs.accepted(commands["fate-a"][0], FUNCTIONS))

    def test_braced_target_assignment_expands(self) -> None:
        """Check the expanded brace form for both shell syntax and plain arguments."""
        for value, accepted in (("; true", False), ("-n 3", True)):
            with self.subTest(value=value):
                commands = _expand_commands(
                    f"fate-a: ARGS = {value}", "fate-a", reference="${ARGS}"
                )
                self.assertEqual(commands["fate-a"], [f"run tests/api/x$(EXESUF) {value}"])
                self.assertEqual(
                    upstream_lint_fate_refs.accepted(commands["fate-a"][0], FUNCTIONS), accepted
                )

    def test_target_assignment_overrides_file_value_locally(self) -> None:
        """Use the target assignment for its target and the file assignment elsewhere."""
        assignments = "ARGS = -n 3\nTARGETS = fate-a fate-b\n$(TARGETS): ARGS := -n 7"
        commands = _expand_commands(assignments, "fate-a", "fate-b", "fate-c")
        self.assertEqual(
            commands,
            {
                "fate-a": ["run tests/api/x$(EXESUF) -n 7"],
                "fate-b": ["run tests/api/x$(EXESUF) -n 7"],
                "fate-c": ["run tests/api/x$(EXESUF) -n 3"],
            },
        )

    def test_target_assignment_appends(self) -> None:
        """Join appended target values with one space."""
        commands = _expand_commands("fate-a: ARGS = -n\nfate-a: ARGS += 3", "fate-a")
        self.assertEqual(commands["fate-a"], ["run tests/api/x$(EXESUF) -n 3"])

    def test_target_append_starts_from_file_value(self) -> None:
        """Include shell syntax inherited from the file value in the check."""
        commands = _expand_commands("ARGS = ; true\nfate-t: ARGS += -n 3", "fate-t")
        self.assertEqual(commands["fate-t"], ["run tests/api/x$(EXESUF) ; true -n 3"])
        self.assertFalse(upstream_lint_fate_refs.accepted(commands["fate-t"][0], FUNCTIONS))

    def test_target_append_without_earlier_value(self) -> None:
        """Use the appended value alone when the variable has no earlier value."""
        commands = _expand_commands("fate-t: ARGS += -n 3", "fate-t")
        self.assertEqual(commands["fate-t"], ["run tests/api/x$(EXESUF) -n 3"])

    def test_target_append_uses_final_file_value(self) -> None:
        """Append to the final file value even when it comes later."""
        command = _expand_args("fate-t: ARGS += -n 3\nARGS = ; true")
        self.assertEqual(command, "run tests/x ; true -n 3")
        self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_simple_target_assignment_uses_current_file_values(self) -> None:
        """Freeze simple assignments and their appends at their own lines."""
        for before, after, accepted in (("; true", "-n 3", False), ("-n 3", "; true", True)):
            for assignment in ("ARGS := $(X)", "ARGS :=\nfate-t: ARGS += $(X)"):
                with self.subTest(before=before, assignment=assignment):
                    command = _expand_args(f"X = {before}\nfate-t: {assignment}\nX = {after}")
                    self.assertEqual(command, f"run tests/x {before}")
                    self.assertEqual(upstream_lint_fate_refs.accepted(command, FUNCTIONS), accepted)

    def test_simple_file_assignment_freezes_both_reference_spellings(self) -> None:
        """Freeze a simple file value at its line; a recursive one follows later values."""
        for reference in ("$(X)", "${X}"):
            for operator, value, accepted in ((":=", "; true", False), ("=", "-n 3", True)):
                with self.subTest(reference=reference, operator=operator):
                    command = _expand_args(f"X = ; true\nARGS {operator} {reference}\nX = -n 3")
                    self.assertEqual(command, f"run tests/x {value}")
                    self.assertEqual(upstream_lint_fate_refs.accepted(command, FUNCTIONS), accepted)

    def test_simple_target_assignment_reads_earlier_target_values(self) -> None:
        """Expand a simple target value from the target's earlier assignments."""
        cases = (
            ("X = -n 3\nfate-t: X = ; true\nfate-t: ARGS := $(X)", "; true"),
            ("X = -n 3\nfate-t: ARGS := $(X)\nfate-t: X = ; true", "-n 3"),
            ("X = -n 3\nfate-u: X = ; true\nfate-t: ARGS := $(X)", "-n 3"),
            ("X = -n\nfate-t: X += 3\nfate-t: ARGS := $(X)", "-n 3"),
            ("X = -n 3\nfate-t: X = ; true\nfate-t: ARGS := -v\nfate-t: ARGS += ${X}", "-v ; true"),
        )
        for assignments, value in cases:
            with self.subTest(assignments=assignments):
                self.assertEqual(_expand_args(assignments), f"run tests/x {value}")

    def test_simple_target_assignment_keeps_target_dependencies(self) -> None:
        """Reject a simple value whose target or inherited file value reads an unread name."""
        for middle in (
            "fate-t: ALIAS := $(X)",
            "ALIAS := $(X)\nfate-t: ALIAS += -v",
        ):
            with self.subTest(middle=middle):
                command = _expand_args(
                    f"X = -n 3\noverride X = ; true\n{middle}\nfate-t: ARGS := $(ALIAS)"
                )
                self.assertEqual(command, "run tests/x $(ARGS)")
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_unread_assignments_leave_references_unknown(self) -> None:
        """Reject references to names assigned outside the parser's allow-list."""
        assignments = (
            "ARGS ?= x",
            "ARGS != printf x",
            "ARGS ::= x",
            "ARGS :::= x",
            "override ARGS = x",
            "export ARGS = x",
            "fate-t: ARGS ?= x",
            "fate-t: ARGS != printf x",
            "fate-t: private ARGS = x",
            "fate-t: override ARGS = x",
            "fate-t%: ARGS = x",
            "$(TARGET): ARGS = x",
            "define ARGS\nx\nendef",
            "define OTHER\nARGS = x\nendef",
            "ifdef CONFIG_X\nARGS = x\nendif",
            "ifdef CONFIG_X\nfate-t: ARGS = x\nendif",
        )
        for assignment in assignments:
            with self.subTest(assignment=assignment):
                command = _expand_args(assignment)
                self.assertEqual(command, "run tests/x $(ARGS)")
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_plain_assignment_and_registration_keep_value_known(self) -> None:
        """Expand a supported file assignment with or without a registration."""
        for registration in ("", "FATE_T-yes += fate-t"):
            with self.subTest(registration=registration):
                command = _expand_args(registration)
                self.assertEqual(command, "run tests/x -n 3")
                self.assertTrue(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_simple_target_assignment_freezes_undefined_references(self) -> None:
        """Keep unresolved references fixed when a simple target value is read."""
        for reference in ("$(X)", "${X}"):
            with self.subTest(reference=reference):
                command = _expand_args(f"fate-t: ARGS := {reference}\nX = -n 3")
                self.assertEqual(command, "run tests/x $(:=X)")
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_simple_assignments_do_not_hide_unread_references(self) -> None:
        """Reject unread values consumed while expanding simple assignments."""
        for assignment in ("ARGS := $(ALIAS)", "fate-t: ARGS := $(ALIAS)"):
            with self.subTest(assignment=assignment):
                command = _expand_args(
                    f"X = -n 3\noverride X = ; true\nALIAS := $(X)\n{assignment}"
                )
                self.assertEqual(command, "run tests/x $(ARGS)")
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_real_utvideo_brace_reference_expands(self) -> None:
        """Expand the real utvideo options when the command has a literal target."""
        command = (
            "framemd5 -f image2 -c:v pgmyuv -i $(TARGET_PATH)/tests/vsynth1/%02d.pgm -c:v utvideo "
            "-slices 1 -sws_flags +accurate_rnd+bitexact ${OPTS} -vf scale"
        )
        source = f"fate-utvideoenc_x: OPTS = -pred left\nfate-utvideoenc_x: CMD = {command}\n"
        commands = upstream_lint._fate_file_commands(upstream_lint._fate_parse(source))
        self.assertEqual(commands["fate-utvideoenc_x"], [command.replace("${OPTS}", "-pred left")])

    def test_nested_assignment_resolves(self) -> None:
        """Resolve a chain of make references before accepting plain arguments."""
        commands = _expand_commands("ARGS = $(A)\nA = $(B)\nB = -n 3", "fate-a")
        self.assertEqual(commands["fate-a"], ["run tests/api/x$(EXESUF) -n 3"])
        self.assertTrue(upstream_lint_fate_refs.accepted(commands["fate-a"][0], FUNCTIONS))

    def test_self_referencing_assignment_stays_bounded(self) -> None:
        """Reject a self-referencing value that remains after the bounded passes."""
        commands = _expand_commands("ARGS = $(A)\nA = x $(A)", "fate-a")
        command = commands["fate-a"][0]
        self.assertIn(" x $(A)", command)
        self.assertLessEqual(command.split().count("x"), 8)
        self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_only_harness_references_are_accepted(self) -> None:
        """Reject residual make references and keep the five harness placeholders."""
        residuals = ("$(UNRESOLVED)", "$(:=NAME)", "$(EXPANSION_OVER_BUDGET)")
        for reference in residuals:
            with self.subTest(reference=reference):
                self.assertFalse(
                    upstream_lint_fate_refs.accepted(f"run tests/api/x {reference}", FUNCTIONS)
                )
                self.assertFalse(
                    upstream_lint_fate_refs.accepted(
                        f"""ffmpeg '{reference}' ; test $$? -ne 0""", FUNCTIONS
                    )
                )
        for name in ("TARGET_PATH", "TARGET_SAMPLES", "EXESUF", "PROGSSUF", "FFMPEG"):
            with self.subTest(harness=name):
                self.assertTrue(
                    upstream_lint_fate_refs.accepted(f"run tests/api/x $({name})", FUNCTIONS)
                )

    def test_double_dollar_preserves_shell_substitution(self) -> None:
        """Skip a shell substitution but inspect a make reference after an escaped dollar."""
        command = 'ffmpeg "$$(ECHO)" ; test $$? -ne 0'
        source = f"ECHO = false\nfate-a: CMD = {command}\n"
        commands = upstream_lint._fate_file_commands(upstream_lint._fate_parse(source))
        self.assertEqual(commands["fate-a"], [command])
        self.assertTrue(
            upstream_lint_fate_refs.accepted('ffmpeg "$$(echo x)" ; test $$? -ne 0', FUNCTIONS)
        )
        self.assertFalse(
            upstream_lint_fate_refs.accepted('ffmpeg "$$$(NAME)" ; test $$? -ne 0', FUNCTIONS)
        )
        self.assertFalse(
            upstream_lint_fate_refs.accepted("./$$(echo exit) ; test $$? -ne 0", FUNCTIONS)
        )


def _expand_commands(
    assignments: str, *targets: str, reference: str = "$(ARGS)"
) -> dict[str, list[str]]:
    """Parse assignments and one test-program command per target."""
    commands = "".join(
        f"{target}: CMD = run tests/api/x$(EXESUF) {reference}\n" for target in targets
    )
    parsed = upstream_lint._fate_parse(f"{assignments}\n{commands}")
    return upstream_lint._fate_file_commands(parsed)


def _expand_args(assignments: str) -> str:
    """Expand a test program command with a default file argument value."""
    source = f"ARGS = -n 3\n{assignments}\nfate-t: CMD = run tests/x $(ARGS)\n"
    return upstream_lint._fate_file_commands(upstream_lint._fate_parse(source))["fate-t"][0]


class AcceptedTest(unittest.TestCase):
    """Bound the allow-list of commands whose empty reference still proves something."""

    def test_residual_brace_and_single_character_references_are_rejected(self) -> None:
        """Reject unresolved make syntax before accepting an exit-status test."""
        for reference in ("${UNKNOWN}", "${X", "$A", "$@"):
            with self.subTest(reference=reference):
                command = f"ffprobe -i x {reference}; test $$? -ne 0"
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_braced_harness_paths_and_suffixes_are_accepted(self) -> None:
        """Accept harness path and suffix placeholders in brace form."""
        for command in (
            "run ${TARGET_PATH}/tests/x",
            "run tests/x${EXESUF}",
            "${TARGET_PATH}/ffprobe${EXESUF} -i x; test $$? -ne 0",
        ):
            with self.subTest(command=command):
                self.assertTrue(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_escaped_one_character_reference_keeps_shell_verdict(self) -> None:
        """Keep the exit-status verdict for a dollar escaped for the shell."""
        self.assertTrue(
            upstream_lint_fate_refs.accepted("ffprobe -i x $$A; test $$? -ne 0", FUNCTIONS)
        )

    def test_test_programs_run_by_path_are_accepted(self) -> None:
        """A C test program run by path fails FATE through its exit status."""
        for command in (
            "run libswresample/tests/swresample_resample_realloc$(EXESUF)",
            "run $(TARGET_PATH)/tests/api/api-h264-test$(EXESUF) x",
            "run tools/venc_data_dump$(EXESUF) a b",
        ):
            with self.subTest(command=command):
                self.assertTrue(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_explicit_exit_status_tests_are_accepted(self) -> None:
        """A command that tests $$? decides on the exit status it names."""
        for command in (
            "ffmpeg -i a.mkv -c:v copy -f null -; test $$? -eq 69",
            "ffprobe -i x; test $$? -ne 0",
        ):
            with self.subTest(command=command):
                self.assertTrue(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_forms_that_exit_0_after_an_error_are_rejected(self) -> None:
        """Probe, null-muxer, framecrc, program-name and empty forms are not on the list."""
        for command in (
            'run $(FILTER_METADATA_COMMAND) "color"',
            'framecrc -xerror -filter_complex "color"',
            "ffprobe -show_frames x",
            "run ffprobe$(PROGSSUF)$(EXESUF) x",
            "ffmpeg -i a.mkv -f null - -max_error_rate 1",
            "run",
            "",
            "ffmpeg -i a.mkv -f null -; nottest $$? -eq 69",
            "ffmpeg -i a.mkv -f null -; test $$? -eq 69x",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_run_with_shell_text_or_quoted_arguments_is_rejected(self) -> None:
        """A test program run passes only with plain arguments, no operator or quote."""
        for command in (
            "run libavutil/tests/x$(EXESUF) || true",
            "run libavutil/tests/x$(EXESUF)||true",
            "run libavutil/tests/x$(EXESUF) a; true",
            "run libavutil/tests/x$(EXESUF) &",
            "run libswscale/tests/sws_ops$(EXESUF) | do_md5sum",
            "run tools/qt-faststart$(EXESUF) a b > /dev/null",
            'run libavutil/tests/x$(EXESUF) "a b"',
            "run libavutil/tests/x$(EXESUF) $$(cat f)",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_exit_status_test_must_end_the_command_and_expect_failure(self) -> None:
        """Only one command then a last `; test $$? -eq N` (N not 0) or `-ne 0` counts."""
        for command in (
            "ffprobe -i x; printf '%s' ' test $$? -eq 0' >/dev/null",
            "ffprobe -i x; printf '%s' ' test $$? -eq 1' >/dev/null",
            'ffprobe x; echo "; test $$? -eq 1"',
            "ffprobe x; echo \\; test $$? -eq 1",
            "ffprobe x; test $$? -eq 1 || true",
            "ffprobe x; test $$? -eq 1 # note",
            "ffprobe x # ; test $$? -eq 1",
            "ffprobe 'x; test $$? -eq 1",
            "ffprobe x; test $$? -ne 0 \\",
            "ffprobe x && test $$? -eq 1",
            "ffprobe x | cat; test $$? -eq 1",
            "ffprobe x; true; test $$? -eq 1",
            "; test $$? -ne 0",
            "ffprobe x; test $$? -eq 0",
            "ffprobe x; test $$? -ne 1",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_shell_builtin_heads_before_exit_status_test_are_rejected(self) -> None:
        """A builtin that replaces or ends the shell skips the status test after it."""
        for command in (
            "exec ffprobe -i x; test $$? -ne 0",
            "exec ffmpeg -i a.mkv -f null -; test $$? -eq 1",
            "exit 1; test $$? -ne 0",
            "return 1; test $$? -ne 0",
            "eval ffprobe -i x; test $$? -ne 0",
            "kill $$$$; test $$? -ne 0",
            ". ./x.sh; test $$? -ne 0",
            "source x.sh; test $$? -ne 0",
            "command ffprobe -i x; test $$? -ne 0",
            "builtin exit 1; test $$? -ne 0",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_heads_fate_run_sh_does_not_define_are_rejected(self) -> None:
        """A bare name or make reference that is no fate-run.sh function and no path is refused."""
        for command in (
            "ffprobe$(PROGSSUF)$(EXESUF) -i x; test $$? -ne 0",
            "probe -i x; test $$? -ne 0",
            'x 489 "\\0177\\0370\\0000" ; test $$? -ne 0',
            "$(FFPROBE) -i x; test $$? -ne 0",
            "nested -i x; test $$? -ne 0",
            "helper -i x; test $$? -ne 0",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_without_fate_run_sh_only_program_paths_keep_the_exit_form(self) -> None:
        """With no function set the exit form fails closed for names and stays open for paths."""
        self.assertFalse(
            upstream_lint_fate_refs.accepted(
                "ffmpeg -i a.mkv -f null -; test $$? -eq 69", frozenset()
            )
        )
        self.assertTrue(
            upstream_lint_fate_refs.accepted(
                "$(TARGET_PATH)/ffprobe -i x; test $$? -ne 0", frozenset()
            )
        )

    def test_program_path_heads_must_be_plain_words(self) -> None:
        """A path head passes only as one plain word, without quotes or command substitution."""
        for command in (
            '"$(TARGET_PATH)/ffprobe" -i x; test $$? -ne 0',
            "./$$(echo exit) -i x; test $$? -ne 0",
            "$(TARGET_PATH)/ffprobe' -i x; test $$? -ne 0",
            "X=a/b exec -i x; test $$? -ne 0",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_status_negation_before_exit_status_test_is_rejected(self) -> None:
        """A negated command turns exit 0 after an error into the failure the test expects."""
        for command in (
            "! ffprobe -i x; test $$? -ne 0",
            "  ! ffprobe -i x; test $$? -ne 0",
            "!ffprobe -i x; test $$? -ne 0",
            "! ffmpeg -i a.mkv -f null -; test $$? -eq 1",
            "( ! ffprobe -i x ); test $$? -ne 0",
            "time ! ffprobe -i x; test $$? -ne 0",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_exit_status_head_must_start_with_a_plain_command_word(self) -> None:
        """Reserved words, assignments and quoted or substituted names cannot start the command."""
        for command in (
            "if ffprobe -i x; test $$? -ne 0",
            "while ffprobe -i x; test $$? -ne 0",
            "A=1 ffprobe -i x; test $$? -ne 0",
            '"ffprobe" -i x; test $$? -ne 0',
            "$$(false) -i x; test $$? -ne 0",
            "\\! ffprobe -i x; test $$? -ne 0",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_plain_command_heads_stay_accepted(self) -> None:
        """Defined function names and program paths, with leading spaces, keep the exit form."""
        for command in (
            "ffprobe -i x; test $$? -ne 0",
            "  ffmpeg -i $(TARGET_SAMPLES)/a.mkv -c:v copy -f null -; test $$? -eq 69",
            "$(TARGET_PATH)/ffprobe -i x; test $$? -ne 0",
            'run_with_patched_temp "$(FFMPEG) -y" "ffprobe$(EXESUF)" mov; test $$? -ne 0',
            "tools/x$(EXESUF) a; test $$? -ne 0",
        ):
            with self.subTest(command=command):
                self.assertTrue(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_real_exit_status_and_run_shapes_stay_accepted(self) -> None:
        """FFmpeg master shapes, joined continuations and quoted separators stay accepted."""
        for command in (
            "run libswresample/tests/swresample_resample_realloc$(EXESUF)",
            "run libavutil/tests/x$(EXESUF) -n 3 a=b $(TARGET_SAMPLES)/f.mkv",
            "run libavutil/tests/x$(EXESUF) a; test $$? -ne 0",
            "ffmpeg -i $(TARGET_SAMPLES)/mkv/tta.mkv -c:v copy -f null -; test $$? -eq 69",
            "ffmpeg -threads 1 -c:v libastcenc -f ktx - ;  test $$? -ne 0",
            'ffmpeg -bsf:v "jpegapp=sidecar=00000000" -f null -;  test $$? -ne 0',
            (
                'run_with_patched_temp "$(FFMPEG) -y" "ffprobe$(EXESUF) -v error" '
                'mov 489 "\\0177\\0370\\0000" ; test $$? -ne 0'
            ),
            "ffmpeg -i 'a;b' -f null -; test $$? -ne 0",
            "ffmpeg -metadata title=a\\;b -f null -; test $$? -ne 0",
            'ffmpeg -metadata "title=a\\"b;c" -f null -; test $$? -ne 0',
        ):
            with self.subTest(command=command):
                self.assertTrue(upstream_lint_fate_refs.accepted(command, FUNCTIONS))


class FateFunctionsTest(unittest.TestCase):
    """Read the function names a tests/fate-run.sh text defines."""

    def test_top_level_definitions_are_read(self) -> None:
        """Definitions at line start count, with or without a space before the parentheses."""
        self.assertEqual(upstream_lint_fate_refs.fate_functions(FATE_RUN), FUNCTIONS)

    def test_comments_nested_definitions_and_calls_are_not_definitions(self) -> None:
        """Comments, indented definitions, calls and assignments add no name."""
        names = upstream_lint_fate_refs.fate_functions(FATE_RUN)
        for name in ("helper", "nested", "x", "target_path"):
            with self.subTest(name=name):
                self.assertNotIn(name, names)

    def test_empty_text_defines_nothing(self) -> None:
        """An empty fate-run.sh text gives an empty set."""
        self.assertEqual(upstream_lint_fate_refs.fate_functions(""), frozenset())


class FindingsTest(unittest.TestCase):
    """Report each empty reference whose command variants are not all accepted."""

    def test_one_rejected_variant_is_a_finding(self) -> None:
        """A test with one accepted and one rejected CMD variant is reported once."""
        found = upstream_lint_fate_refs.findings(
            ["mixed"], {"fate-mixed": ["run libavutil/tests/x", "ffprobe x"]}, FUNCTIONS
        )
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].startswith("fate-mixed: empty reference, but `ffprobe`"))
        self.assertIn(FINDING_TAIL, found[0])

    def test_missing_command_is_reported(self) -> None:
        """A reference without a direct CMD line is reported instead of passed."""
        self.assertEqual(
            upstream_lint_fate_refs.findings(["templated"], {}, FUNCTIONS),
            ["fate-templated: empty reference and no CMD in tests/fate"],
        )

    def test_accepted_commands_give_no_finding(self) -> None:
        """Only accepted variants give no finding."""
        self.assertEqual(
            upstream_lint_fate_refs.findings(
                ["ok"], {"fate-ok": ["run libavutil/tests/ok"]}, FUNCTIONS
            ),
            [],
        )

    def test_findings_follow_sorted_unique_names(self) -> None:
        """Findings come out in sorted name order, one per name."""
        commands = {"fate-a": ["ffprobe a"], "fate-b": ["run b"]}
        found = upstream_lint_fate_refs.findings(["b", "a", "b"], commands, FUNCTIONS)
        self.assertEqual([line.split(":", 1)[0] for line in found], ["fate-a", "fate-b"])
        self.assertIn("`run b`", found[1])


class FateRefsStepTest(unittest.TestCase):
    """Run the fate-refs step on disposable Git trees shaped like pull 25724."""

    def setUp(self) -> None:
        """Create a disposable Git repository holding the probe command line."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        run_git(self.root, "init", "-q")
        self.write(MAK, METADATA)
        self.base = self.commit("fate: initial fixture")

    def write(self, name: str, source: str) -> None:
        """Write one UTF-8 file inside the disposable repository."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    def commit(self, subject: str) -> str:
        """Stage and commit all fixture edits and return the head revision."""
        run_git(self.root, "add", "-A", ".")
        run_git(self.root, "commit", "-qm", subject)
        return run_git(self.root, "rev-parse", "HEAD")

    def submit(self) -> str:
        """Commit the submitted pull 25724 shape: ffprobe CMDs, discard refs empty."""
        self.write(MAK, SUBMITTED)
        for name in CASES:
            self.write(f"{REF}{name}", "" if name in DROPS else PROBE_REF)
        return self.commit("fate/filter-video: add find_rect tests")

    def review(self) -> str:
        """Commit the reviewed shape: framecrc -xerror CMDs with header references."""
        self.write(MAK, REVIEWED)
        for name in CASES:
            self.write(f"{REF}{name}", HEADER_REF if name in DROPS else PROBE_REF)
        return self.commit("fate/filter-video: distinguish find_rect discards from errors")

    def step(self, base: str, head: str) -> upstream_lint.Step:
        """Run the fate-refs step through the same error collector as the CLI."""
        return upstream_lint._collect(
            "fate-refs", lambda: upstream_lint._fate_refs(self.root, base, head)
        )

    def finding_targets(self, step: upstream_lint.Step) -> list[str]:
        """Return the targets the step output reports as findings."""
        return [line.split(":", 1)[0] for line in step.output.splitlines() if ": empty " in line]

    def test_planted_25724_probe_discard_refs_fail(self) -> None:
        """The submitted pull 25724 shape fails on exactly its three empty discard refs."""
        step = self.step(self.base, self.submit())
        self.assertEqual(step.rc, 1, step.output)
        self.assertEqual(
            self.finding_targets(step),
            [f"fate-filter-find_rect-{name}" for name in sorted(DROPS)],
        )
        self.assertIn("`run ffprobe$(PROGSSUF)$(EXESUF)`", step.output)
        self.assertIn("3 empty reference(s) checked, 3 finding(s)", step.output)

    def test_framecrc_xerror_shape_passes(self) -> None:
        """The reviewed framecrc -xerror shape adds no empty reference and passes."""
        step = self.step(self.base, self.review())
        self.assertEqual(step.rc, 0, step.output)
        self.assertEqual(step.output, "no empty FATE reference added or changed")

    def test_review_commit_on_submitted_head_passes(self) -> None:
        """Filling the three discard refs on top of the submitted head passes."""
        submitted = self.submit()
        step = self.step(submitted, self.review())
        self.assertEqual(step.rc, 0, step.output)

    def test_emptied_reference_fails(self) -> None:
        """Truncating an existing probe reference to empty is a finding."""
        submitted = self.submit()
        self.write(f"{REF}found", "")
        step = self.step(submitted, self.commit("fate: empty a probe reference"))
        self.assertEqual(step.rc, 1, step.output)
        self.assertEqual(self.finding_targets(step), ["fate-filter-find_rect-found"])

    def test_deleted_empty_reference_is_out_of_scope(self) -> None:
        """Deleting an empty reference adds nothing to check."""
        submitted = self.submit()
        (self.root / f"{REF}xmin-discard").unlink()
        step = self.step(submitted, self.commit("fate: drop a discard test reference"))
        self.assertEqual(step.rc, 0, step.output)
        self.assertEqual(step.output, "no empty FATE reference added or changed")

    def test_nonempty_reference_beside_probe_command_passes(self) -> None:
        """A non-empty reference with a probe command is compared output and passes."""
        self.write(MAK, METADATA + probe_cmd("found"))
        self.write(f"{REF}found", PROBE_REF)
        step = self.step(self.base, self.commit("fate: add one probe test"))
        self.assertEqual(step.rc, 0, step.output)

    def test_test_program_empty_reference_passes(self) -> None:
        """An empty reference of a test program run by path passes and is counted."""
        self.write("tests/fate/libavutil.mak", "fate-x: CMD = run libavutil/tests/x$(EXESUF)\n")
        self.write("tests/ref/fate/x", "")
        step = self.step(self.base, self.commit("fate: add a test program"))
        self.assertEqual(step.rc, 0, step.output)
        self.assertEqual(step.output, "1 empty reference(s) checked, 0 finding(s)")

    def test_reference_without_command_fails(self) -> None:
        """An empty reference with no direct CMD in tests/fate is reported."""
        self.write("tests/ref/fate/templated", "")
        step = self.step(self.base, self.commit("fate: add a template test reference"))
        self.assertEqual(step.rc, 1, step.output)
        self.assertIn("fate-templated: empty reference and no CMD in tests/fate", step.output)

    def test_exit_status_head_defined_in_fate_run_sh_passes(self) -> None:
        """An ffmpeg exit-status test passes when fate-run.sh at head defines ffmpeg()."""
        self.write("tests/fate-run.sh", FATE_RUN)
        self.write(
            "tests/fate/exit.mak", "fate-exit: CMD = ffmpeg -i x -f null -; test $$? -eq 69\n"
        )
        self.write("tests/ref/fate/exit", "")
        step = self.step(self.base, self.commit("fate: add an exit-status test"))
        self.assertEqual(step.rc, 0, step.output)
        self.assertEqual(step.output, "1 empty reference(s) checked, 0 finding(s)")

    def test_exec_head_before_exit_status_test_fails(self) -> None:
        """An exec head fails even when fate-run.sh at head defines the program after it."""
        self.write("tests/fate-run.sh", FATE_RUN)
        self.write(
            "tests/fate/exit.mak", "fate-exit: CMD = exec ffmpeg -i x -f null -; test $$? -eq 69\n"
        )
        self.write("tests/ref/fate/exit", "")
        step = self.step(self.base, self.commit("fate: add an exec exit-status test"))
        self.assertEqual(step.rc, 1, step.output)
        self.assertEqual(self.finding_targets(step), ["fate-exit"])
        self.assertIn("`exec`", step.output)

    def test_exit_status_head_without_fate_run_sh_fails_closed(self) -> None:
        """Without tests/fate-run.sh at head no function name keeps the exit form."""
        self.write(
            "tests/fate/exit.mak", "fate-exit: CMD = ffmpeg -i x -f null -; test $$? -eq 69\n"
        )
        self.write("tests/ref/fate/exit", "")
        step = self.step(self.base, self.commit("fate: add an exit-status test"))
        self.assertEqual(step.rc, 1, step.output)
        self.assertEqual(self.finding_targets(step), ["fate-exit"])

    def test_checks_run_fate_refs_after_fate_deps(self) -> None:
        """The upstream checks list runs fate-refs right after fate-deps on the head."""
        head = self.submit()
        names: list[str] = []
        collect = upstream_lint._collect

        def only_fate_refs(
            name: str, action: Callable[[], upstream_lint.Step]
        ) -> upstream_lint.Step:
            """Record each step name and run only fate-refs."""
            names.append(name)
            if name == "fate-refs":
                return collect(name, action)
            return upstream_lint.Step(name, 0, "")

        with unittest.mock.patch.object(upstream_lint, "_collect", side_effect=only_fate_refs):
            steps = upstream_lint._checks(self.root, self.base, head, upstream_lint.Waivers())
        self.assertEqual(names[names.index("fate-deps") + 1], "fate-refs")
        result = next(step for step in steps if step.name == "fate-refs")
        self.assertEqual(result.rc, 1, result.output)


if __name__ == "__main__":
    unittest.main()
