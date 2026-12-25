# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Replay the fate-refs step on the FFmpeg pull 25724 shapes, its allow-list and literal reader."""

from __future__ import annotations

import tempfile
import unittest
import unittest.mock
from collections.abc import Callable, Mapping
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

MAK_A = "tests/fate/a.mak"
MAK_B = "tests/fate/b.mak"
MAKEFILE = "tests/Makefile"
CMD_RUN = "fate-t: CMD = run tests/x\n"
CMD_ARGS = "fate-t: CMD = run tests/x $(ARGS)\n"
LAVF_RUN = "fate-lavf-nut: CMD = run tests/x\n"


def check(files: Mapping[str, str]) -> list[str]:
    """Return the findings for the empty reference fate-t over the makefile texts."""
    return upstream_lint_fate_refs.findings(["t"], files, FUNCTIONS)


class AcceptedTest(unittest.TestCase):
    """Bound the allow-list of commands whose empty reference still proves something."""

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
        self.assertTrue(
            upstream_lint_fate_refs.accepted('ffmpeg "$$(echo x)" ; test $$? -ne 0', FUNCTIONS)
        )
        self.assertFalse(
            upstream_lint_fate_refs.accepted('ffmpeg "$$$(NAME)" ; test $$? -ne 0', FUNCTIONS)
        )
        self.assertFalse(
            upstream_lint_fate_refs.accepted("./$$(echo exit) ; test $$? -ne 0", FUNCTIONS)
        )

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
            "framemd5 tests/data/a.nut",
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

    def test_single_quote_is_rejected(self) -> None:
        """tests/Makefile passes CMD in single quotes, so a quote in it ends that argument."""
        for command in (
            "ffprobe -i /nonexistent 'x;true '; test $$? -ne 0",
            "ffprobe -i /nonexistent '||true '; test $$? -ne 0",
            "ffmpeg -i 'a;b' -f null -; test $$? -ne 0",
            'ffmpeg -i "it\'s" -f null -; test $$? -ne 0',
            "ffmpeg -i a\\'b -f null -; test $$? -ne 0",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

    def test_backslash_before_semicolon_or_hash_is_rejected(self) -> None:
        """Make removes that backslash, so the shell reads a separator or a comment."""
        for command in (
            "ffmpeg -metadata title=a\\;b -f null -; test $$? -ne 0",
            'ffmpeg -metadata "title=a\\;b" -f null -; test $$? -ne 0',
            "ffmpeg -i in -f null - \\# ; test $$? -ne 0",
            'ffmpeg -i in -f null - "\\#" \\#; test $$? -ne 0',
            "ffmpeg x \\\\; test $$? -eq 69",
            "ffmpeg x \\; tools/fail ; test $$? -ne 0",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_refs.accepted(command, FUNCTIONS))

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
    """Report each empty reference whose literal command is not accepted."""

    def test_rejected_command_is_a_finding_with_its_line(self) -> None:
        """An ffprobe CMD gives one finding naming the command, file and line."""
        found = check({MAK_A: "# note\nfate-t: CMD = ffprobe x\n"})
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].startswith("fate-t: empty reference, but `ffprobe` ("))
        self.assertIn(f"{MAK_A}:2)", found[0])
        self.assertIn(FINDING_TAIL, found[0])

    def test_hash_after_a_semicolon_is_part_of_the_command(self) -> None:
        """Make keeps a # that follows a ; on a target line and cuts at any earlier one."""
        for command, findings in (
            ("ffprobe -i x; test $$? -eq 1 #' ;true '", 1),
            ("ffprobe -i x; test $$? -eq 1 # note", 1),
            ("ffprobe -i x; test $$? -eq 1", 0),
            ("run libavutil/tests/ok # note; true", 0),
        ):
            with self.subTest(command=command):
                found = check({MAK_A: f"fate-t: CMD = {command}\n"})
                self.assertEqual(len(found), findings, found)

    def test_tab_line_after_a_rule_is_no_literal_command(self) -> None:
        """Make reads a line with a leading tab as recipe text, so it sets no CMD."""
        line = "fate-t: CMD = run tests/x\n"
        self.assertEqual(len(check({MAK_A: f"a.o: b.c\n\t@true\n\n\t{line}"})), 1)
        self.assertEqual(check({MAK_A: f"a.o: b.c\n\t@true\n\n  {line}"}), [])

    def test_blank_reference_inside_cmd_is_a_second_setter(self) -> None:
        """Make reads `$ ` as an empty reference, so `C$ MD` is CMD."""
        source = "fate-t: CMD = run tests/x\nfate-t: C$ MD = true\n"
        found = check({MAK_A: source})
        self.assertEqual(len(found), 1, found)
        self.assertIn(f"{MAK_A}:2 sets CMD in a form", found[0])

    def test_missing_command_is_reported(self) -> None:
        """A reference without any CMD line is reported instead of passed."""
        self.assertEqual(
            upstream_lint_fate_refs.findings(["templated"], {}, FUNCTIONS),
            ["fate-templated: empty reference and no CMD in tests/fate"],
        )

    def test_accepted_command_gives_no_finding(self) -> None:
        """One literal test program run gives no finding."""
        self.assertEqual(check({MAK_A: "fate-t: CMD = run libavutil/tests/ok\n"}), [])

    def test_findings_follow_sorted_unique_names(self) -> None:
        """Findings come out in sorted name order, one per name."""
        source = "fate-a: CMD = ffprobe a\nfate-b: CMD = ffprobe b\n"
        found = upstream_lint_fate_refs.findings(["b", "a", "b"], {MAK_A: source}, FUNCTIONS)
        self.assertEqual([line.split(":", 1)[0] for line in found], ["fate-a", "fate-b"])
        self.assertIn(f"({MAK_A}:2)", found[1])

    def test_foreign_reference_names_the_variable_and_line(self) -> None:
        """A CMD reading a non-harness variable is refused with that variable named."""
        found = check({MAK_A: "ARGS = -v\nfate-t: CMD = run tests/x $(ARGS)\n"})
        self.assertIn(f"{MAK_A}:2 reads $(ARGS), which this check never expands", found[0])


class EarlierRoundsTest(unittest.TestCase):
    """Refuse the make forms that the five earlier expander rounds each read differently."""

    def refused(self, source: str, where: str) -> None:
        """Require one refusal for fate-t that names the given line of a.mak."""
        found = check({MAK_A: source})
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].startswith("fate-t: empty reference, but "), found)
        self.assertIn(f"{MAK_A}:{where}", found[0])

    def test_reference_in_a_file_level_simple_value(self) -> None:
        """A $(X) or ${X} read by a file-level := value is refused."""
        for reference in ("$(X)", "${X}"):
            with self.subTest(reference=reference):
                self.refused(f"X = ; true\nARGS := {reference}\n{CMD_ARGS}", "3")

    def test_target_value_reading_an_earlier_target_value(self) -> None:
        """A target-scoped := reading an earlier target value is refused."""
        self.refused(f"fate-t: X = ; true\nfate-t: ARGS := $(X)\n{CMD_ARGS}", "3")

    def test_override_by_target_assignment(self) -> None:
        """A target assignment of ARGS after the CMD line is refused."""
        self.refused(f"ARGS = -v\n{CMD_ARGS}fate-t: ARGS = ; true\n", "2")

    def test_append_to_a_file_value(self) -> None:
        """An append to the file value of ARGS is refused."""
        self.refused(f"ARGS = -v\nARGS += ; true\n{CMD_ARGS}", "3")

    def test_assignment_inside_ifdef(self) -> None:
        """An assignment of ARGS inside ifdef is refused."""
        self.refused(f"ARGS = -v\nifdef X\nARGS = ; true\nendif\n{CMD_ARGS}", "5")

    def test_value_set_by_define(self) -> None:
        """A value of ARGS set by define is refused."""
        self.refused(f"define ARGS\n; true\nendef\n{CMD_ARGS}", "4")

    def test_nested_variable(self) -> None:
        """A chain of variables hiding shell syntax is refused."""
        self.refused(f"ARGS = $(A)\nA = $(B)\nB = ; true\n{CMD_ARGS}", "4")


class NearMissTest(unittest.TestCase):
    """Keep accepting makefile lines that cannot change the command of fate-t."""

    def accepted(self, source: str, **more: str) -> None:
        """Require no finding for fate-t over a.mak plus further files."""
        self.assertEqual(check({MAK_A: source, **more}), [])

    def test_pattern_that_cannot_match(self) -> None:
        """A % CMD line whose text cannot match fate-t is no concern."""
        self.accepted(f"fate-other-%: CMD = ; true\n{CMD_RUN}")

    def test_variable_target_that_does_not_name_it(self) -> None:
        """A variable target whose assignments never name fate-t is no concern."""
        self.accepted(f"FATE_OTHER = fate-other\n$(FATE_OTHER): CMD = ; true\n{CMD_RUN}")

    def test_commented_out_append(self) -> None:
        """A commented-out CMD append is cut before it is read."""
        self.accepted(f"# fate-t: CMD += ; true\n{CMD_RUN}")

    def test_longer_target_name_next_to_it(self) -> None:
        """A CMD append for fate-t2 does not concern fate-t."""
        self.accepted(f"fate-t2: CMD += ; true\n{CMD_RUN}")

    def test_assignment_of_an_unread_variable(self) -> None:
        """An ARGS assignment cannot matter when the CMD reads no variable."""
        self.accepted(f"fate-t: ARGS = ; true\n{CMD_RUN}")

    def test_continuation_inside_the_literal_command(self) -> None:
        """A backslash continuation inside the literal CMD joins into one command."""
        self.accepted("fate-t: CMD = run tests/x \\\n    -v \\\n    -n 3\n")

    def test_harness_file_level_assignment_in_tests_makefile(self) -> None:
        """tests/Makefile may set the harness variable FFMPEG at file level."""
        self.accepted(CMD_RUN, **{MAKEFILE: "FFMPEG=ffmpeg$(PROGSSUF)$(EXESUF)\n"})

    def test_other_literal_command_mentioning_the_target(self) -> None:
        """A literal CMD line of another target may name fate-t in its text."""
        self.accepted(f"fate-u: CMD = run tests/y fate-t\n{CMD_RUN}")

    def test_cmd_in_a_different_variable_name(self) -> None:
        """A variable that only ends in CMD is not CMD."""
        self.accepted(f"fate-t: FATE_CMD = ; true\n{CMD_RUN}")


class RefusalTest(unittest.TestCase):
    """Refuse every other form that can set CMD or a harness variable for fate-t."""

    def refused(self, files: Mapping[str, str], where: str, text: str = "") -> None:
        """Require one refusal for fate-t naming where and holding text."""
        found = check(files)
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].startswith("fate-t: empty reference, but "), found)
        self.assertIn(where, found[0])
        self.assertIn(text, found[0])

    def test_modifier_words_before_cmd(self) -> None:
        """An override, private or export CMD assignment is refused."""
        for modifier in ("override", "private", "export", "unexport"):
            with self.subTest(modifier=modifier):
                source = f"{CMD_RUN}fate-t: {modifier} CMD = ; true\n"
                self.refused({MAK_A: source}, f"{MAK_A}:2", "does not read")
        self.refused({MAK_A: f"{CMD_RUN}override fate-t: CMD = ; true\n"}, f"{MAK_A}:2")

    def test_every_other_assignment_operator(self) -> None:
        """Each of := ::= :::= += ?= != on CMD, and a double-colon rule, is refused."""
        for operator in (":=", "::=", ":::=", "+=", "?=", "!="):
            with self.subTest(operator=operator):
                self.refused({MAK_A: f"{CMD_RUN}fate-t: CMD {operator} ; true\n"}, f"{MAK_A}:2")
        self.refused({MAK_A: f"{CMD_RUN}fate-t:: CMD = ; true\n"}, f"{MAK_A}:2")

    def test_only_an_other_form_without_literal_line(self) -> None:
        """A ::= line alone is named as a form this check does not read."""
        self.refused({MAK_A: "fate-t: CMD ::= run tests/x\n"}, f"{MAK_A}:1", "literal line")

    def test_two_literal_lines_in_ifeq_and_else(self) -> None:
        """Two literal lines for one target are refused with both lines named."""
        source = (
            "ifeq ($(X),1)\nfate-t: CMD = run tests/x\nelse\nfate-t: CMD = run tests/y\nendif\n"
        )
        self.refused({MAK_A: source}, f"{MAK_A}:2, {MAK_A}:4", "2 literal lines")

    def test_literal_line_inside_define(self) -> None:
        """A literal-looking line inside define is not read and is named."""
        source = "define FATE_T\nfate-t: CMD = run tests/x\nendef\n"
        self.refused({MAK_A: source}, f"{MAK_A}:2", "does not read")
        self.refused(
            {MAK_A: f"{CMD_RUN}define FATE_T\nfate-t: CMD += ; true\nendef\n"}, f"{MAK_A}:3"
        )

    def test_define_that_names_cmd(self) -> None:
        """A define of a name ending in the word CMD with override is refused."""
        self.refused({MAK_A: f"{CMD_RUN}override define CMD\n; true\nendef\n"}, f"{MAK_A}:2")

    def test_two_target_line(self) -> None:
        """A line with two literal targets is refused for either target."""
        self.refused({MAK_A: "fate-a fate-t: CMD = run tests/x\n"}, f"{MAK_A}:1", "several targets")

    def test_pattern_target(self) -> None:
        """A fate-% CMD line is refused, alone or beside the literal line."""
        self.refused({MAK_A: "fate-%: CMD = run tests/x\n"}, f"{MAK_A}:1")
        self.refused({MAK_A: f"{CMD_RUN}fate-%: CMD += ; true\n"}, f"{MAK_A}:2")
        self.refused({MAK_A: f"{CMD_RUN}%: CMD += ; true\n"}, f"{MAK_A}:2")
        self.refused({MAK_A: f"{CMD_RUN}fate-t%: CMD += ; true\n"}, f"{MAK_A}:2")

    def test_variable_target_naming_it(self) -> None:
        """A variable target is refused when an assignment of the variable names fate-t."""
        source = f"FATE_T = fate-t\n$(FATE_T): CMD = ; true\n{CMD_RUN}"
        self.refused({MAK_A: source}, f"{MAK_A}:2")
        self.refused(
            {MAK_A: f"FATE_T += fate-a fate-t\n$(FATE_T): CMD += ; true\n{CMD_RUN}"}, f"{MAK_A}:2"
        )

    def test_variable_target_naming_it_through_another_variable_or_file(self) -> None:
        """A variable target is followed through nested variables and other files."""
        source = f"$(FATE_U): CMD = ; true\n{CMD_RUN}"
        files = {MAK_A: source, MAK_B: "FATE_U = $(FATE_T)\nFATE_T = fate-t\n"}
        self.refused(files, f"{MAK_A}:1")

    def test_cmd_append_in_a_second_file(self) -> None:
        """A CMD append in another tests/fate file is refused with that file named."""
        files = {MAK_A: CMD_RUN, MAK_B: "fate-t: CMD += ; true\n"}
        self.refused(files, f"{MAK_B}:1", "does not read")

    def test_variable_target_that_cannot_be_classified(self) -> None:
        """A function-call or parameter target is refused for every reference."""
        for target in ("$(addprefix fate-,t)", "$(1)", "$(FATE_T:%=fate-%)"):
            with self.subTest(target=target):
                self.refused({MAK_A: f"{target}: CMD = ; true\n{CMD_RUN}"}, f"{MAK_A}:1")

    def test_global_override_of_cmd(self) -> None:
        """A file-level override CMD assignment is refused, a plain one is not."""
        self.refused({MAK_A: f"override CMD = ; true\n{CMD_RUN}"}, f"{MAK_A}:1")
        self.assertEqual(check({MAK_A: f"CMD = ; true\n{CMD_RUN}"}), [])

    def test_eval_and_foreach_forms(self) -> None:
        """CMD set through eval or foreach is refused when its text can name fate-t."""
        self.refused({MAK_A: f"{CMD_RUN}$(eval fate-t: CMD += ; true)\n"}, f"{MAK_A}:2")
        loop = "$(foreach n,a b,$(eval fate-$(n): CMD = ; true))\n"
        self.refused({MAK_A: CMD_RUN + loop}, f"{MAK_A}:2")
        other = "$(foreach n,a b,$(eval fate-other-$(n): CMD = ; true))\n"
        self.assertEqual(check({MAK_A: CMD_RUN + other}), [])

    def test_harness_override_in_another_file(self) -> None:
        """A harness variable assigned in a second tests/fate file is refused."""
        source = "fate-t: CMD = run tests/x$(EXESUF)\n"
        for line in ("fate-u: EXESUF = ; true", "EXESUF := ; true", "override PROGSSUF = x"):
            with self.subTest(line=line):
                self.refused({MAK_A: source, MAK_B: f"{line}\n"}, f"{MAK_B}:1", "harness")
        self.refused({MAK_A: source, MAK_B: "define FFMPEG\nx\nendef\n"}, f"{MAK_B}:1")

    def test_harness_override_in_tests_makefile(self) -> None:
        """tests/Makefile may not set a harness variable per target or in define."""
        source = "fate-t: CMD = run tests/x$(EXESUF)\n"
        for line in ("fate-u: EXESUF = ; true", "fate-u: EXESUF = x", "$(eval EXESUF = x)"):
            with self.subTest(line=line):
                self.refused({MAK_A: source, MAKEFILE: f"FFMPEG=ffmpeg\n{line}\n"}, f"{MAKEFILE}:2")
        self.refused({MAK_A: source, MAKEFILE: "define EXESUF\nx\nendef\n"}, f"{MAKEFILE}:1")

    def test_literal_line_in_tests_makefile_counts(self) -> None:
        """A literal line in tests/Makefile is read, and a second one in tests/fate is refused."""
        self.assertEqual(check({MAKEFILE: CMD_RUN}), [])
        self.refused({MAK_A: CMD_RUN, MAKEFILE: CMD_RUN}, f"{MAKEFILE}:1", "2 literal lines")

    def test_missing_command_text_is_unchanged(self) -> None:
        """No CMD line and no other CMD line keeps the original finding."""
        self.assertEqual(
            check({MAK_A: "fate-u: CMD = run tests/x\n"}),
            ["fate-t: empty reference and no CMD in tests/fate"],
        )


def named(name: str, source: str) -> list[str]:
    """Return the findings for fate-<name> over one makefile text."""
    return upstream_lint_fate_refs.findings([name], {MAK_A: source}, FUNCTIONS)


def seek_shape(opener: str, closer: str) -> str:
    """Return the seek.mak filter-subst line and its variable target line."""
    body = f"{opener}filter {opener}subst fate-,fate-seek-,{opener}Y{closer}{closer}, "
    return f"X := {body}{opener}X{closer}{closer}\n{opener}X{closer}: CMD = true\n"


class ComputedNameTest(unittest.TestCase):
    """Follow a variable target through the literal fate- pieces that build its names."""

    def refused(self, name: str, source: str, line: int) -> None:
        """Require one finding for fate-<name> that names the given line of a.mak."""
        found = named(name, source)
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].startswith(f"fate-{name}: empty reference, but "), found)
        self.assertIn(f"{MAK_A}:{line} sets CMD in a form", found[0])

    def test_addprefix_piece_ending_before_a_comma(self) -> None:
        """A name built by addprefix concerns every target that starts with its piece."""
        source = (
            "FATE_P = $(addprefix fate-ffprobe_, compact csv)\n"
            "$(FATE_P): CMD = true\nfate-ffprobe_csv: CMD = run tests/x\n"
        )
        self.refused("ffprobe_csv", source, 2)

    def test_pattern_substitution_piece_ending_before_a_percent(self) -> None:
        """A $(X-yes:%=fate-lavf-%) name concerns fate-lavf-nut."""
        source = (
            "FATE_LAVF += $(FATE_LAVF-yes:%=fate-lavf-%)\n"
            "$(FATE_LAVF): CMD = true\nfate-lavf-nut: CMD = run tests/x\n"
        )
        self.refused("lavf-nut", source, 2)

    def test_piece_read_through_a_second_level_variable(self) -> None:
        """A piece in a variable read by the assignment of the target variable counts."""
        source = (
            "FATE_A = $(FATE_B)\nFATE_B = $(FATE_C:%=fate-lavf-%)\n"
            "$(FATE_A): CMD = true\nfate-lavf-nut: CMD = run tests/x\n"
        )
        self.refused("lavf-nut", source, 3)

    def test_bare_piece_concerns_every_target(self) -> None:
        """The bare piece fate- cannot exclude a target."""
        source = "FATE_T = $(addprefix fate-,t)\n$(FATE_T): CMD = true\n"
        for name in ("t", "other"):
            with self.subTest(name=name):
                self.refused(name, source + f"fate-{name}: CMD = run tests/x\n", 2)

    def test_pieces_ending_before_a_brace_or_dollar(self) -> None:
        """A piece may also end before a closing brace or a dollar."""
        for text in ("${X:%=fate-lavf-}", "$(foreach n,a,fate-lavf-$(n))"):
            with self.subTest(text=text):
                source = f"FATE_P = {text}\n$(FATE_P): CMD = true\n{LAVF_RUN}"
                self.refused("lavf-nut", source, 2)

    def test_piece_that_the_target_does_not_start(self) -> None:
        """The same lines stay accepted for a target the piece does not start."""
        for build in ("$(FATE_L:%=fate-lavf-%)", "$(addprefix fate-lavf-, nut)"):
            with self.subTest(build=build):
                source = f"FATE_P = {build}\n$(FATE_P): CMD = true\nfate-x: CMD = run tests/x\n"
                self.assertEqual(named("x", source), [])

    def test_piece_in_a_variable_no_cmd_line_uses(self) -> None:
        """A piece in a variable that no CMD line reads concerns nothing."""
        source = "FATE_P = $(addprefix fate-,t)\nFATE_Q = fate-q\n$(FATE_Q): CMD = true\n" + CMD_RUN
        self.assertEqual(named("t", source), [])

    def test_a_whole_word_or_inner_text_is_no_piece(self) -> None:
        """A word that ends at a space is no piece, and a piece must start at fate-."""
        for text in ("fate-x1", "fate-x1 fate-x3"):
            with self.subTest(text=text):
                source = f"FATE_U = {text}\n$(FATE_U): CMD = true\nfate-x12: CMD = run tests/x\n"
                self.assertEqual(named("x12", source), [])
        source = "FATE_U = $(addprefix myfate-,t)\n$(FATE_U): CMD = true\n" + CMD_RUN
        self.assertEqual(named("t", source), [])

    def test_seek_shape_outside_the_second_argument_prefix(self) -> None:
        """A subst of the seek.mak shape leaves a target outside fate-seek- accepted."""
        for opener, closer in (("$(", ")"), ("${", "}")):
            with self.subTest(opener=opener):
                self.assertEqual(named("t", seek_shape(opener, closer) + CMD_RUN), [])

    def test_seek_shape_inside_the_second_argument_prefix(self) -> None:
        """The second subst argument fate-seek- stays a piece for a fate-seek- target."""
        for opener, closer in (("$(", ")"), ("${", "}")):
            with self.subTest(opener=opener):
                source = seek_shape(opener, closer) + "fate-seek-a: CMD = run tests/x\n"
                self.refused("seek-a", source, 2)

    def test_subst_first_argument_with_extra_blanks_is_no_piece(self) -> None:
        """Blanks between the function name and its first argument change nothing."""
        source = "X := $(subst \tfate-,y,$(Y))\n$(X): CMD = true\n" + CMD_RUN
        self.assertEqual(named("t", source), [])

    def test_subst_other_arguments_are_pieces(self) -> None:
        """A fate- piece in the second or third subst argument concerns every target."""
        for text in ("$(subst a,fate-,$(Y))", "$(subst a,b,fate-)"):
            with self.subTest(text=text):
                source = f"X := {text}\n$(X): CMD = true\n{CMD_RUN}"
                self.refused("t", source, 2)

    def test_pieces_next_to_but_not_after_subst(self) -> None:
        """Only text directly after the function name subst is removed text."""
        for text in ("$(patsubst fate-%,x,$(Y))", "$(Y:fate-%=x)", "$(xsubst fate-,a,b)"):
            with self.subTest(text=text):
                source = f"X := {text}\n$(X): CMD = true\n{CMD_RUN}"
                self.refused("t", source, 2)

    def test_piece_ending_in_dash_before_a_blank_or_the_end(self) -> None:
        """A prefix word such as fate-id3v2-comm-sort- concerns names that start with it."""
        for tail in ("", " fate-x"):
            with self.subTest(tail=tail):
                head = f"PFX = fate-id3v2-comm-sort-{tail}\n"
                source = head + "F = $(addprefix $(PFX),t)\n$(F): CMD = true\n"
                self.refused(
                    "id3v2-comm-sort-t", source + "fate-id3v2-comm-sort-t: CMD = run tests/x\n", 3
                )
                self.assertEqual(
                    named("id3v2-other", source + "fate-id3v2-other: CMD = run tests/x\n"), []
                )

    def test_bare_prefix_before_the_end_of_the_line(self) -> None:
        """A bare PFX = fate- assignment concerns every target."""
        source = "PFX = fate-\nFATE_T = $(addprefix $(PFX),t)\n$(FATE_T): CMD = true\n"
        for name in ("t", "other"):
            with self.subTest(name=name):
                self.refused(name, source + f"fate-{name}: CMD = run tests/x\n", 3)

    def test_underscore_piece_before_a_blank(self) -> None:
        """A word that ends in an underscore is a piece before a blank too."""
        source = "PFX = fate-ffprobe_ fate-x\nF = $(addprefix $(PFX),csv)\n$(F): CMD = true\n"
        self.refused("ffprobe_csv", source + "fate-ffprobe_csv: CMD = run tests/x\n", 3)

    def test_whole_word_before_a_blank_is_no_piece(self) -> None:
        """A word that ends in another character stays a whole word."""
        for tail in ("", " fate-y"):
            with self.subTest(tail=tail):
                source = f"FATE_P = fate-lavf{tail}\n$(FATE_P): CMD = true\n"
                self.assertEqual(named("lavf-nut", source + LAVF_RUN), [])


class ReaderTest(unittest.TestCase):
    """Read logical lines and literal commands without expanding anything."""

    @staticmethod
    def lines(source: str) -> list[tuple[int, str]]:
        """Return the number and text of each logical line of one makefile."""
        scanned = upstream_lint_fate_refs._scan({MAK_A: source})
        return [(line.number, line.text) for line in scanned]

    def test_continuation_keeps_the_first_line_number(self) -> None:
        """A joined line carries the number of its first physical line."""
        lines = self.lines("a = 1\nb = 2 \\\n  3 \\\n  4\nc = 5\n")
        self.assertEqual(lines[:3], [(1, "a = 1"), (2, "b = 2 3 4"), (5, "c = 5")])

    def test_comments_escapes_and_double_backslash(self) -> None:
        """A # cuts the line unless a backslash precedes it; two backslashes do not continue."""
        lines = self.lines("a = 1 # c\nb = 2 \\# d\nc \\\\\nd\r\n")
        self.assertEqual(lines[:4], [(1, "a = 1"), (2, "b = 2 \\# d"), (3, "c \\\\"), (4, "d")])

    def test_literal_lines_keep_every_literal_target_and_line(self) -> None:
        """A two-target line gives its text to both targets; define and comments give none."""
        source = (
            "fate-a fate-b: CMD = run tests/x\n"
            "fate-a: CMD = run tests/y\n"
            "define D\nfate-c: CMD = run tests/z\nendef\n"
            "# fate-d: CMD = run tests/w\n"
            "fate-e:: CMD = run tests/v\n"
            "fate-f: CMD += run tests/u\n"
            "override fate-g: CMD = run tests/t\n"
        )
        literals = upstream_lint_fate_refs.read_files({MAK_A: source}).literals
        self.assertEqual(
            [(item.targets, item.text) for item in literals],
            [(("fate-a", "fate-b"), "run tests/x"), (("fate-a",), "run tests/y")],
        )

    def test_variables_are_never_expanded(self) -> None:
        """The CMD text keeps its references as written."""
        source = "ARGS = -v\nfate-t: CMD = run tests/x $(ARGS) ${ARGS}\n"
        literals = upstream_lint_fate_refs.read_files({MAK_A: source}).literals
        self.assertEqual(
            [(item.targets, item.text) for item in literals],
            [(("fate-t",), "run tests/x $(ARGS) ${ARGS}")],
        )

    def test_nested_define_blocks_end_at_the_matching_endef(self) -> None:
        """A line after a nested define block is read again as a literal line."""
        inner = "define A\ndefine B\nendef\nfate-x: CMD = run tests/x\nendef\n"
        source = inner + "fate-t: CMD = run tests/y\n"
        literals = upstream_lint_fate_refs.read_files({MAK_A: source}).literals
        self.assertEqual(
            [(item.targets, item.text) for item in literals], [(("fate-t",), "run tests/y")]
        )

    def test_reading_keeps_the_other_cmd_lines_with_their_prefixes(self) -> None:
        """Only non-literal lines that can set CMD are kept, each with its prefixes."""
        source = "A = 1\nfate-t: CMD = run tests/x\nfate-u fate-v: CMD += ; true\n$(X): CMD = a\n"
        reading = upstream_lint_fate_refs.read_files({MAK_A: source})
        self.assertEqual(
            [(item.line.number, item.prefixes) for item in reading.setters],
            [(3, ("fate-u fate-v: ",)), (4, ("$(X): ",))],
        )

    def test_prefixes_are_computed_once_whatever_the_reference_count(self) -> None:
        """Reading each line once keeps the prefix work independent of the references."""
        source = f"{CMD_RUN}fate-u: CMD += ; true\n"
        counts = []
        for names in (["t"], ["t", "u", "v"]):
            real = upstream_lint_fate_refs._cmd_prefixes
            with unittest.mock.patch.object(
                upstream_lint_fate_refs, "_cmd_prefixes", wraps=real
            ) as spy:
                upstream_lint_fate_refs.findings(names, {MAK_A: source}, FUNCTIONS)
            counts.append(spy.call_count)
        self.assertEqual(counts[0], counts[1])


class StepCase(unittest.TestCase):
    """Disposable Git tree with helpers to run the fate-refs step on it."""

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


class FateRefsStepTest(StepCase):
    """Run the fate-refs step on disposable Git trees shaped like pull 25724."""

    def test_planted_25724_probe_discard_refs_fail(self) -> None:
        """The submitted pull 25724 shape fails on exactly its three empty discard refs."""
        step = self.step(self.base, self.submit())
        self.assertEqual(step.rc, 1, step.output)
        self.assertEqual(
            self.finding_targets(step),
            [f"fate-filter-find_rect-{name}" for name in sorted(DROPS)],
        )
        self.assertIn("reads $(FILTER_METADATA_COMMAND)", step.output)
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
        """An exit-status test passes when fate-run.sh at head defines its first word."""
        self.write("tests/fate-run.sh", f"{FATE_RUN}only_here(){{\n    run ffmpeg\n}}\n")
        self.write("tests/fate/exit.mak", "fate-exit: CMD = only_here -i x; test $$? -eq 69\n")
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


class LiteralStepTest(StepCase):
    """Run the step on the make forms review 6336005343 found read differently from make."""

    def commit_files(self, files: dict[str, str]) -> upstream_lint.Step:
        """Add the files plus an empty tests/ref/fate/t and run the step on that commit."""
        for name, source in {**files, "tests/ref/fate/t": ""}.items():
            self.write(name, source)
        return self.step(self.base, self.commit("fate: add an empty reference"))

    def commit_executable(self, path: str, subject: str) -> str:
        """Commit all edits with the given path marked executable and return the head."""
        run_git(self.root, "add", "-A", ".")
        run_git(self.root, "update-index", "--chmod=+x", path)
        run_git(self.root, "commit", "-qm", subject)
        return run_git(self.root, "rev-parse", "HEAD")

    def assert_finding(self, step: upstream_lint.Step, where: str) -> None:
        """Require a failing step whose finding for fate-t names the given file and line."""
        self.assertEqual(step.rc, 1, step.output)
        self.assertEqual(self.finding_targets(step), ["fate-t"], step.output)
        self.assertIn(where, step.output)

    def test_double_colon_target_assignment_is_a_finding(self) -> None:
        """A double-colon override of ARGS reaches the command and is refused."""
        step = self.commit_files(
            {
                "tests/fate/a.mak": "ARGS = -v\nfate-t: CMD = run tests/x $(ARGS)\n"
                "fate-t:: ARGS = ; true\n"
            }
        )
        self.assert_finding(step, "tests/fate/a.mak:2")

    def test_harness_override_is_a_finding(self) -> None:
        """A target-scoped EXESUF override is refused and the line is named."""
        step = self.commit_files(
            {"tests/fate/a.mak": "fate-t: CMD = run tests/x$(EXESUF)\nfate-t: EXESUF = ; true\n"}
        )
        self.assert_finding(step, "tests/fate/a.mak:2")

    def test_cmd_append_is_a_finding(self) -> None:
        """An append to CMD after the literal line is refused and the line is named."""
        step = self.commit_files(
            {"tests/fate/a.mak": "fate-t: CMD = run tests/x\nfate-t: CMD += ; true\n"}
        )
        self.assert_finding(step, "tests/fate/a.mak:2")

    def test_override_in_a_second_file_is_a_finding(self) -> None:
        """An ARGS override in a second tests/fate file is refused."""
        step = self.commit_files(
            {
                "tests/fate/a.mak": "ARGS = -v\nfate-t: CMD = run tests/x $(ARGS)\n",
                "tests/fate/b.mak": "fate-t: ARGS = ; true\n",
            }
        )
        self.assert_finding(step, "tests/fate/a.mak:2")

    def test_control_literal_line_passes(self) -> None:
        """One literal CMD line with plain arguments passes."""
        step = self.commit_files({"tests/fate/a.mak": "fate-t: CMD = run tests/x -v\n"})
        self.assertEqual(step.rc, 0, step.output)

    def test_mode_change_of_empty_reference_is_skipped(self) -> None:
        """A path with status M whose blob was already empty is not checked."""
        self.write("tests/fate/a.mak", "fate-t: CMD = ffmpeg -i x -f null -\n")
        self.write("tests/ref/fate/t", "")
        before = self.commit("fate: add an empty reference")
        step = self.step(
            before, self.commit_executable("tests/ref/fate/t", "fate: mark it executable")
        )
        self.assertEqual(step.rc, 0, step.output)
        self.assertEqual(step.output, "no empty FATE reference added or changed")

    def test_nonempty_to_empty_with_mode_change_is_a_finding(self) -> None:
        """Emptying a nonempty reference while changing its mode is still checked."""
        self.write("tests/fate/a.mak", "fate-t: CMD = ffmpeg -i x -f null -\n")
        self.write("tests/ref/fate/t", "x\n")
        before = self.commit("fate: add a reference")
        self.write("tests/ref/fate/t", "")
        step = self.step(before, self.commit_executable("tests/ref/fate/t", "fate: empty it"))
        self.assertEqual(self.finding_targets(step), ["fate-t"], step.output)

    def test_symlink_replaced_by_empty_reference_is_checked(self) -> None:
        """A symlink that becomes an empty regular file has status T and is checked."""
        self.write("tests/fate/a.mak", "fate-t: CMD = ffmpeg -i x -f null -\n")
        reference = self.root / "tests/ref/fate/t"
        reference.parent.mkdir(parents=True, exist_ok=True)
        reference.symlink_to("other")
        before = self.commit("fate: add a linked reference")
        reference.unlink()
        self.write("tests/ref/fate/t", "")
        step = self.step(before, self.commit("fate: replace the link"))
        self.assertEqual(self.finding_targets(step), ["fate-t"], step.output)

    def test_added_empty_reference_is_checked(self) -> None:
        """A newly added empty reference with an unsafe command is a finding."""
        step = self.commit_files({"tests/fate/a.mak": "fate-t: CMD = ffmpeg -i x -f null -\n"})
        self.assert_finding(step, "tests/fate/a.mak:1")


if __name__ == "__main__":
    unittest.main()
