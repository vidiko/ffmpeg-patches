# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Tests for scripts/filter_lib_deps.py."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from scripts import filter_lib_deps
from tests.helpers import capture_main

AVFORMAT_HEADER = """int avio_open(void);
int avio_write(void);
int avio_closep(void);
"""


class FilterLibDepsTest(unittest.TestCase):
    """Cover configure declarations, link edges, guards and exceptions."""

    def setUp(self) -> None:
        """Create one temporary FFmpeg-like source tree."""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.tree = Path(self.directory.name)
        (self.tree / "libavfilter").mkdir()
        (self.tree / "libavformat").mkdir()
        (self.tree / "libavformat" / "avformat.h").write_text(AVFORMAT_HEADER, encoding="utf-8")
        self.exceptions = self.tree / "exceptions.toml"
        self.exceptions.write_text("", encoding="utf-8")

    def write_tree(
        self,
        configure: str,
        sources: dict[str, str],
        objects: dict[str, list[str]],
        *,
        registered: tuple[str, ...] | None = None,
    ) -> None:
        """Write the minimal configure, Makefiles, registry and sources."""
        defaults = 'avformat_deps="avcodec avutil"\navcodec_deps="avutil"\n'
        defaults += 'swscale_deps="avutil"\nswresample_deps="avutil"\n'
        (self.tree / "configure").write_text(defaults + configure, encoding="utf-8")
        make_lines = []
        for name, paths in objects.items():
            make_lines.append(f"OBJS-$(CONFIG_{name.upper()}_FILTER) += {' '.join(paths)}")
        (self.tree / "libavfilter" / "Makefile").write_text(
            "\n".join(make_lines) + "\n", encoding="utf-8"
        )
        names = tuple(objects) if registered is None else registered
        registry = "".join(f"extern const FFFilter ff_vf_{name};\n" for name in names)
        (self.tree / "libavfilter" / "allfilters.c").write_text(registry, encoding="utf-8")
        for name, source in sources.items():
            path = self.tree / "libavfilter" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")

    def run_check(self, *extra: str) -> tuple[int, str, str]:
        """Run the public entry point with an empty exception list."""
        return capture_main(
            filter_lib_deps.main,
            "--exceptions",
            str(self.exceptions),
            *extra,
            str(self.tree),
        )

    def test_declared_and_linked_avformat_call_passes(self) -> None:
        """A declared avformat dependency with a conditional edge has no gap."""
        self.write_tree(
            'reader_filter_deps="avformat"\n'
            'enabled reader_filter && prepend avfilter_deps "avformat"\n',
            {"vf_reader.c": ("int run(void) { avcodec_send_packet(); return avio_open(); }\n")},
            {"reader": ["vf_reader.o"]},
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 0)
        self.assertIn("gaps=0 excepted=0", out)

    def test_planted_whisper_gap_reports_first_call(self) -> None:
        """Whisper fails without both edges and passes after both are declared."""
        self.write_tree(
            'whisper_filter_deps="whisper"\n',
            {
                "af_whisper.c": (
                    "int run(void) {\n"
                    "    avio_open();\n"
                    "    avio_write();\n"
                    "    return avio_closep();\n"
                    "}\n"
                )
            },
            {"whisper": ["af_whisper.o"]},
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn("| whisper | libavfilter/af_whisper.c:2 (avio_open) | libavformat |", out)
        configure = self.tree / "configure"
        configure.write_text(
            configure.read_text(encoding="utf-8").replace(
                'whisper_filter_deps="whisper"\n',
                'whisper_filter_deps="avformat whisper"\n'
                'enabled whisper_filter && prepend avfilter_deps "avformat"\n',
            ),
            encoding="utf-8",
        )
        self.assertEqual(self.run_check()[0], 0)

    def test_declared_without_conditional_edge_fails(self) -> None:
        """A declared library without its link edge remains a gap."""
        self.write_tree(
            'metadata_filter_deps="avformat"\n',
            {"f_metadata.c": "int run(void) { return avio_open(); }\n"},
            {"metadata": ["f_metadata.o"]},
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn("| metadata |", out)
        self.assertIn("| yes | no | gap |", out)

    def test_conditional_edge_without_declaration_fails(self) -> None:
        """A conditional swscale edge without a declaration remains a gap."""
        self.write_tree(
            'qrencode_filter_deps="libqrencode"\n'
            'enabled qrencode_filter && prepend avfilter_deps "swscale"\n',
            {"vf_qrencode.c": "int run(void) { return sws_scale(); }\n"},
            {"qrencode": ["vf_qrencode.o"]},
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn("| no | yes | gap |", out)

    def test_select_adds_subsystem_objects_and_dependencies(self) -> None:
        """A selected subsystem contributes its objects and library dependencies."""
        self.write_tree(
            'detect_filter_select="dnn"\n'
            'dnn_deps="swscale"\n'
            'enabled detect_filter && prepend avfilter_deps "swscale"\n',
            {
                "vf_detect.c": "int run(void) { return 0; }\n",
                "dnn/dnn_io_proc.c": "int run(void) { return sws_scale(); }\n",
            },
            {"detect": ["vf_detect.o"]},
        )
        (self.tree / "libavfilter" / "dnn" / "Makefile").write_text(
            "OBJS-$(CONFIG_DNN) += dnn/dnn_io_proc.o\n", encoding="utf-8"
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 0)
        self.assertIn("calls=1 gaps=0", out)

    def test_select_expands_conditional_object_group(self) -> None:
        """A selected subsystem includes objects from a referenced conditional group."""
        self.write_tree(
            'detect_filter_select="dnn"\ndnn_deps="avformat"\n',
            {
                "vf_detect.c": "int run(void) { return 0; }\n",
                "dnn/dnn_io_proc.c": "int run(void) { return 0; }\n",
                "dnn/dnn_backend_x.c": "int run(void) { return avio_open(); }\n",
            },
            {"detect": ["vf_detect.o"]},
        )
        (self.tree / "libavfilter" / "dnn" / "Makefile").write_text(
            "OBJS-$(CONFIG_DNN) += dnn/dnn_io_proc.o\n"
            "OBJS-$(CONFIG_DNN) += $(DNN-OBJS-yes)\n"
            "DNN-OBJS-$(CONFIG_LIBX) += dnn/dnn_backend_x.o\n",
            encoding="utf-8",
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn(
            "| detect | libavfilter/dnn/dnn_backend_x.c:1 (avio_open) | libavformat |",
            out,
        )

    def write_dnn_tree(self, edge: str, body: str = "return avio_open();") -> None:
        """Write a detect filter that selects dnn, plus one extra configure line."""
        self.write_tree(
            'detect_filter_select="dnn"\ndnn_deps="avformat swscale"\n' + edge,
            {"vf_detect.c": f"int run(void) {{ {body} }}\n"},
            {"detect": ["vf_detect.o"]},
        )

    def test_selected_subsystem_edge_links_filter(self) -> None:
        """An edge on a selected subsystem alone closes the filter's gap."""
        self.write_dnn_tree('enabled dnn && prepend avfilter_deps "avformat"\n')
        status, out, _ = self.run_check()
        self.assertEqual(status, 0)
        self.assertIn("calls=1 gaps=0", out)

    def test_unselected_subsystem_edge_does_not_link_filter(self) -> None:
        """An edge on a subsystem outside the closure leaves the filter unlinked."""
        self.write_dnn_tree('enabled other && prepend avfilter_deps "avformat"\n')
        status, out, _ = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn("| libavformat | yes | no | gap |", out)

    def test_subsystem_edge_links_only_the_named_library(self) -> None:
        """A subsystem edge naming one of two called libraries leaves the other a gap."""
        self.write_dnn_tree(
            'enabled dnn && prepend avfilter_deps "avformat"\n',
            "sws_scale(); return avio_open();",
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn("| libswscale | yes | no | gap |", out)
        self.assertIn("calls=2 gaps=1", out)

    def assert_dnn_unlinked(self, edge: str) -> None:
        """Assert that the extra configure text leaves the avformat call unlinked."""
        self.write_dnn_tree(edge)
        status, out, _ = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn("| libavformat | yes | no | gap |", out)

    def test_compound_edge_with_all_conditions_selected_links_filter(self) -> None:
        """A line whose conditions are all in the closure links in either order."""
        for first, second in (("dnn", "detect_filter"), ("detect_filter", "dnn")):
            with self.subTest(first=first):
                self.write_dnn_tree(
                    f'enabled {first} && enabled {second} && prepend avfilter_deps "avformat"\n'
                )
                status, out, _ = self.run_check()
                self.assertEqual(status, 0)
                self.assertIn("calls=1 gaps=0", out)

    def test_compound_edge_with_one_unselected_condition_is_not_credited(self) -> None:
        """One condition outside the closure voids the edge, whatever the order."""
        for selected in ("dnn", "detect_filter"):
            for first, second in ((selected, "other"), ("other", selected)):
                with self.subTest(first=first, second=second):
                    self.assert_dnn_unlinked(
                        f'enabled {first} && enabled {second} && prepend avfilter_deps "avformat"\n'
                    )

    def test_commented_edge_is_not_credited(self) -> None:
        """A commented-out edge leaves the gap visible."""
        for prefix in ("# ", "    #", ": # "):
            with self.subTest(prefix=prefix):
                self.assert_dnn_unlinked(
                    f'{prefix}enabled dnn && prepend avfilter_deps "avformat"\n'
                )

    def test_negated_edge_is_not_credited(self) -> None:
        """A `!` negation leaves the gap visible."""
        for condition in ("! enabled dnn", "enabled dnn && ! enabled other"):
            with self.subTest(condition=condition):
                self.assert_dnn_unlinked(f'{condition} && prepend avfilter_deps "avformat"\n')

    def test_disabled_edge_is_not_credited(self) -> None:
        """A `disabled` condition leaves the gap visible."""
        for condition in ("disabled dnn", "enabled dnn && disabled other"):
            with self.subTest(condition=condition):
                self.assert_dnn_unlinked(f'{condition} && prepend avfilter_deps "avformat"\n')

    def test_alternative_edge_is_not_credited(self) -> None:
        """An `||` alternative leaves the gap visible."""
        for head in (
            "enabled dnn || enabled other &&",
            "enabled other || enabled dnn &&",
            "enabled dnn || enabled detect_filter &&",
            "enabled detect_filter && enabled dnn ||",
            "enabled dnn ||",
        ):
            with self.subTest(head=head):
                self.assert_dnn_unlinked(f'{head} prepend avfilter_deps "avformat"\n')

    def test_continued_condition_is_not_credited(self) -> None:
        """A line continuing an earlier condition is not read as a chain of its own."""
        for head in ("enabled other ||", "enabled other &&", "! \\"):
            with self.subTest(head=head):
                self.assert_dnn_unlinked(
                    f'{head}\n    enabled dnn && prepend avfilter_deps "avformat"\n'
                )

    def test_long_unmatched_line_is_read_in_linear_time(self) -> None:
        """A long line without a prepend is read quickly and earns no edge."""
        started = time.monotonic()
        self.assert_dnn_unlinked("enabled dnn && " * 40_000 + ":\n")
        self.assertLess(time.monotonic() - started, 10)

    def test_exception_closed_by_subsystem_edge_is_stale(self) -> None:
        """An exception for a gap the subsystem edge closes is stale and fails."""
        self.write_dnn_tree('enabled dnn && prepend avfilter_deps "avformat"\n')
        self.exceptions.write_text(
            "[[exceptions]]\n"
            'filter = "detect"\n'
            'library = "avformat"\n'
            'reason = "temporary configure edge"\n'
            'category = "C"\n'
            "entered = 2026-11-08\n",
            encoding="utf-8",
        )
        status, _, err = self.run_check("--today", "2026-11-09")
        self.assertEqual(status, 1)
        self.assertIn("stale exception: detect libavformat", err)

    def test_missing_conditional_object_group_adds_nothing(self) -> None:
        """A referenced object group without definitions adds no objects or failures."""
        self.write_tree(
            'detect_filter_select="dnn"\n',
            {
                "vf_detect.c": "int run(void) { return 0; }\n",
                "dnn/dnn_backend_x.c": "int run(void) { return avio_open(); }\n",
            },
            {"detect": ["vf_detect.o"]},
        )
        (self.tree / "libavfilter" / "dnn" / "Makefile").write_text(
            "OBJS-$(CONFIG_DNN) += $(MISSING-yes)\n", encoding="utf-8"
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 0)
        self.assertIn("calls=0 gaps=0", out)

    def test_exact_library_guard_excuses_call(self) -> None:
        """An exact CONFIG_SWRESAMPLE branch makes its swr call optional."""
        self.write_tree(
            "",
            {
                "af_meter.c": (
                    "#if CONFIG_SWRESAMPLE\nint run(void) { return swr_convert(); }\n#endif\n"
                )
            },
            {"meter": ["af_meter.o"]},
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 0)
        self.assertIn("calls=0 gaps=0", out)

    def test_other_filter_guard_excuses_only_its_first_branch(self) -> None:
        """Another filter guard is excused while its else branch still counts."""
        self.write_tree(
            "",
            {
                "vf_shared.c": (
                    "#if CONFIG_OTHER_FILTER\n"
                    "int guarded(void) { return avio_open(); }\n"
                    "#else\n"
                    "int fallback(void) { return avio_write(); }\n"
                    "#endif\n"
                )
            },
            {"owner": ["vf_shared.o"]},
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn("libavfilter/vf_shared.c:4 (avio_write)", out)
        self.assertNotIn("libavfilter/vf_shared.c:2 (avio_open)", out)

    def test_dependency_cycle_terminates(self) -> None:
        """A _deps and _select cycle terminates through the visited set."""
        self.write_tree(
            'cycle_filter_select="first"\nfirst_deps="second"\nsecond_select="first"\n',
            {"vf_cycle.c": "int run(void) { return 0; }\n"},
            {"cycle": ["vf_cycle.o"]},
        )
        self.assertEqual(self.run_check()[0], 0)

    def test_matching_exception_allows_gap(self) -> None:
        """A live matching exception converts a gap into an excepted row."""
        self.write_tree(
            "",
            {"vf_detect.c": "int run(void) { return sws_scale(); }\n"},
            {"detect": ["vf_detect.o"]},
        )
        self.exceptions.write_text(
            "[[exceptions]]\n"
            'filter = "detect"\n'
            'library = "swscale"\n'
            'reason = "upstream tracker 25638"\n'
            'category = "D"\n'
            "entered = 2026-11-08\n",
            encoding="utf-8",
        )
        status, out, _ = self.run_check("--today", "2026-11-09")
        self.assertEqual(status, 0)
        self.assertIn("excepted (D, expires 2027-03-08)", out)
        self.assertIn("excepted=1", out)

    def test_expired_exception_fails(self) -> None:
        """An expired matching exception names itself and no longer excuses a gap."""
        self.write_tree(
            "",
            {"vf_detect.c": "int run(void) { return sws_scale(); }\n"},
            {"detect": ["vf_detect.o"]},
        )
        self.exceptions.write_text(
            "[[exceptions]]\n"
            'filter = "detect"\n'
            'library = "swscale"\n'
            'reason = "temporary configure edge"\n'
            'category = "B"\n'
            "entered = 2026-11-01\n",
            encoding="utf-8",
        )
        status, out, err = self.run_check("--today", "2026-11-08")
        self.assertEqual(status, 1)
        self.assertIn("| gap |", out)
        self.assertIn("expired exception: detect libswscale", err)

    def test_stale_exception_fails(self) -> None:
        """An exception with no corresponding gap is stale and fails."""
        self.write_tree(
            "",
            {"vf_clean.c": "int run(void) { return 0; }\n"},
            {"clean": ["vf_clean.o"]},
        )
        self.exceptions.write_text(
            "[[exceptions]]\n"
            'filter = "clean"\n'
            'library = "avformat"\n'
            'reason = "temporary configure edge"\n'
            'category = "C"\n'
            "entered = 2026-11-08\n",
            encoding="utf-8",
        )
        status, _, err = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn("stale exception: clean libavformat", err)

    def write_warn_fixture(self) -> Path:
        """Write one gap, one expired and one stale exception; return a new warn path."""
        self.write_tree(
            "",
            {
                "vf_gap.c": "int run(void) {\n    return avio_open();\n}\n",
                "vf_old.c": "\nint run(void) { return sws_scale(); }\n",
            },
            {"gap": ["vf_gap.o"], "old": ["vf_old.o"]},
        )
        row = '[[exceptions]]\nfilter = "{}"\nlibrary = "swscale"\nreason = "x"\n'
        row += 'category = "B"\nentered = 2026-11-01\n'
        self.exceptions.write_text(row.format("old") + row.format("gone"), encoding="utf-8")
        return self.tree / "warn.txt"

    def test_warn_file_lists_each_finding_and_passes(self) -> None:
        """A gap, an expired and a stale exception give one line each and exit 0."""
        warn = self.write_warn_fixture()
        status, out, _ = self.run_check("--today", "2026-11-08", "--warn-file", str(warn))
        self.assertEqual(status, 0)
        self.assertIn("gaps=2 excepted=0", out)
        self.assertEqual(
            warn.read_text(encoding="utf-8").splitlines(),
            [
                "gap libavformat: new gap, libavfilter/vf_gap.c:2 (avio_open)",
                "old libswscale: exception expired 2026-11-04, libavfilter/vf_old.c:2 (sws_scale)",
                "gone libswscale: stale exception, no such gap",
            ],
        )

    def test_warn_file_omits_live_exceptions(self) -> None:
        """On its last valid day an exception stays out of the warnings."""
        warn = self.write_warn_fixture()
        status, _, _ = self.run_check("--today", "2026-11-04", "--warn-file", str(warn))
        self.assertEqual(status, 0)
        self.assertNotIn("old", warn.read_text(encoding="utf-8"))

    def test_clean_tree_creates_no_warn_file(self) -> None:
        """Without findings the warn file is not created."""
        self.write_tree(
            "", {"vf_clean.c": "int run(void) { return 0; }\n"}, {"clean": ["vf_clean.o"]}
        )
        warn = self.tree / "warn.txt"
        self.assertEqual(self.run_check("--warn-file", str(warn))[0], 0)
        self.assertFalse(warn.exists())
        warn.write_text("old finding\n", encoding="utf-8")
        self.assertEqual(self.run_check("--warn-file", str(warn))[0], 2)

    def test_tree_without_filters_is_input_error(self) -> None:
        """A scan that finds no filter at all is no clean result."""
        self.write_tree("", {}, {})
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("no filters found", err)

    def test_warn_file_never_hides_an_input_error(self) -> None:
        """A missing input and an existing warn file both exit 2."""
        warn = self.write_warn_fixture()
        warn.write_text("kept\n", encoding="utf-8")
        status, _, err = self.run_check("--warn-file", str(warn))
        self.assertEqual(status, 2)
        self.assertIn("already exists", err)
        self.assertEqual(warn.read_text(encoding="utf-8"), "kept\n")
        missing = self.tree / "missing" / "warn.txt"
        status, _, err = self.run_check("--today", "2026-11-08", "--warn-file", str(missing))
        self.assertEqual(status, 2)
        self.assertIn("cannot write --warn-file", err)
        (self.tree / "configure").unlink()
        self.assertEqual(self.run_check("--warn-file", str(self.tree / "other.txt"))[0], 2)

    def test_malformed_exception_is_input_error(self) -> None:
        """An unknown exception field is rejected as malformed input."""
        self.write_tree(
            "",
            {"vf_clean.c": "int run(void) { return 0; }\n"},
            {"clean": ["vf_clean.o"]},
        )
        self.exceptions.write_text(
            "[[exceptions]]\n"
            'filter = "clean"\n'
            'library = "avformat"\n'
            'reason = "temporary configure edge"\n'
            'category = "C"\n'
            "entered = 2026-11-08\n"
            'unknown = "no"\n',
            encoding="utf-8",
        )
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("unknown field", err)

    def test_missing_configure_is_input_error(self) -> None:
        """A missing configure file returns the input-error status."""
        self.write_tree(
            "",
            {"vf_clean.c": "int run(void) { return 0; }\n"},
            {"clean": ["vf_clean.o"]},
        )
        (self.tree / "configure").unlink()
        self.assertEqual(self.run_check()[0], 2)

    def test_source_over_byte_bound_is_input_error(self) -> None:
        """A source larger than the named per-file bound is rejected."""
        self.write_tree(
            "",
            {"vf_large.c": "x" * 129},
            {"large": ["vf_large.o"]},
        )
        with unittest.mock.patch.object(filter_lib_deps, "MAX_BYTES_PER_FILE", 128):
            self.assertEqual(self.run_check()[0], 2)

    def test_registered_filter_without_makefile_uses_definition(self) -> None:
        """A registered filter falls back to the source defining its symbol."""
        self.write_tree(
            "",
            {
                "vf_fallback.c": (
                    "const FFFilter ff_vf_fallback = {0};\nint run(void) { return avio_open(); }\n"
                )
            },
            {},
            registered=("fallback",),
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn("| fallback | libavfilter/vf_fallback.c:2 (avio_open) |", out)

    def test_unmatched_endif_is_input_error(self) -> None:
        """An unmatched #endif directive is rejected as an input error."""
        self.write_tree(
            "",
            {"vf_bad.c": "#endif\n"},
            {"bad": ["vf_bad.o"]},
        )
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("unmatched preprocessor endif", err)

    def test_unmatched_else_is_input_error(self) -> None:
        """An unmatched #else directive is rejected as an input error."""
        self.write_tree(
            "",
            {"vf_bad.c": "#else\n#endif\n"},
            {"bad": ["vf_bad.o"]},
        )
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("unmatched preprocessor else", err)

    def test_unterminated_if_is_input_error(self) -> None:
        """An unterminated #if branch is rejected as an input error."""
        self.write_tree(
            "",
            {"vf_bad.c": "#if CONFIG_AVFORMAT\nint x;\n"},
            {"bad": ["vf_bad.o"]},
        )
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("unterminated preprocessor branch", err)

    def test_source_count_over_bound_is_input_error(self) -> None:
        """Source file counts exceeding MAX_SOURCE_FILES raise an input error."""
        self.write_tree(
            "",
            {"vf_a.c": "int a;\n", "vf_b.c": "int b;\n"},
            {"a": ["vf_a.o"], "b": ["vf_b.o"]},
        )
        with unittest.mock.patch.object(filter_lib_deps, "MAX_SOURCE_FILES", 1):
            status, _, err = self.run_check()
            self.assertEqual(status, 2)
            self.assertIn("source count exceeds 1", err)

    def test_total_bytes_over_bound_is_input_error(self) -> None:
        """Total bytes exceeding MAX_TOTAL_BYTES raise an input error."""
        self.write_tree(
            "",
            {"vf_a.c": "x" * 40, "vf_b.c": "y" * 40},
            {"a": ["vf_a.o"], "b": ["vf_b.o"]},
        )
        with unittest.mock.patch.object(filter_lib_deps, "MAX_TOTAL_BYTES", 64):
            status, _, err = self.run_check()
            self.assertEqual(status, 2)
            self.assertIn("total bytes", err)

    def test_missing_filter_makefile_is_input_error(self) -> None:
        """A missing libavfilter/Makefile is rejected as an input error."""
        self.write_tree(
            "",
            {"vf_clean.c": "int run(void) { return 0; }\n"},
            {"clean": ["vf_clean.o"]},
        )
        (self.tree / "libavfilter" / "Makefile").unlink()
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("missing file", err)

    def test_missing_filter_registry_is_input_error(self) -> None:
        """A missing libavfilter/allfilters.c is rejected as an input error."""
        self.write_tree(
            "",
            {"vf_clean.c": "int run(void) { return 0; }\n"},
            {"clean": ["vf_clean.o"]},
        )
        (self.tree / "libavfilter" / "allfilters.c").unlink()
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("cannot read", err)

    def test_object_without_source_adds_no_calls(self) -> None:
        """An object with no source file contributes zero calls or gaps."""
        self.write_tree(
            "",
            {},
            {"ghost": ["vf_ghost.o"]},
        )
        status, out, _ = self.run_check()
        self.assertEqual(status, 0)
        self.assertIn("filters=1 calls=0 gaps=0", out)

    def test_exception_expiring_today_is_live(self) -> None:
        """An exception expiring today is accepted while tomorrow it fails."""
        self.write_tree(
            "",
            {"vf_detect.c": "int run(void) { return sws_scale(); }\n"},
            {"detect": ["vf_detect.o"]},
        )
        self.exceptions.write_text(
            "[[exceptions]]\n"
            'filter = "detect"\n'
            'library = "swscale"\n'
            'reason = "upstream tracker 25638"\n'
            'category = "D"\n'
            "entered = 2026-11-08\n",
            encoding="utf-8",
        )
        status, out, _ = self.run_check("--today", "2027-03-08")
        self.assertEqual(status, 0)
        self.assertIn("excepted (D, expires 2027-03-08)", out)
        status, _, err = self.run_check("--today", "2027-03-09")
        self.assertEqual(status, 1)
        self.assertIn("expired exception: detect libswscale", err)

    def test_datetime_entered_is_input_error(self) -> None:
        """A datetime entered field is rejected as an invalid date format."""
        self.write_tree(
            "",
            {"vf_clean.c": "int run(void) { return 0; }\n"},
            {"clean": ["vf_clean.o"]},
        )
        self.exceptions.write_text(
            "[[exceptions]]\n"
            'filter = "clean"\n'
            'library = "avformat"\n'
            'reason = "temporary configure edge"\n'
            'category = "C"\n'
            "entered = 2026-11-08T00:00:00\n",
            encoding="utf-8",
        )
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("unquoted YYYY-MM-DD date", err)

    def test_huge_interval_is_input_error(self) -> None:
        """An excessively large interval_days value raises an input error."""
        self.write_tree(
            "",
            {"vf_clean.c": "int run(void) { return 0; }\n"},
            {"clean": ["vf_clean.o"]},
        )
        self.exceptions.write_text(
            "[[exceptions]]\n"
            'filter = "clean"\n'
            'library = "avformat"\n'
            'reason = "temporary configure edge"\n'
            'category = "A"\n'
            "entered = 2026-11-08\n"
            "interval_days = 1000000000\n",
            encoding="utf-8",
        )
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("expiry out of range", err)

    def test_entered_near_date_max_is_input_error(self) -> None:
        """An entered date whose expiry exceeds date.max raises an input error."""
        self.write_tree(
            "",
            {"vf_clean.c": "int run(void) { return 0; }\n"},
            {"clean": ["vf_clean.o"]},
        )
        self.exceptions.write_text(
            "[[exceptions]]\n"
            'filter = "clean"\n'
            'library = "avformat"\n'
            'reason = "temporary configure edge"\n'
            'category = "D"\n'
            "entered = 9999-12-31\n",
            encoding="utf-8",
        )
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("expiry out of range", err)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs mkfifo")
    def test_fifo_source_is_input_error(self) -> None:
        """A FIFO source file is rejected as not a regular file."""
        self.write_tree(
            "",
            {},
            {"pipe": ["vf_pipe.o"]},
        )
        os.mkfifo(self.tree / "libavfilter" / "vf_pipe.c")
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("not a regular file", err)

    @unittest.skipUnless(Path("/dev/zero").exists(), "needs /dev/zero")
    def test_device_symlink_source_is_input_error(self) -> None:
        """A character device symlink is rejected as a link."""
        self.write_tree(
            "",
            {},
            {"zero": ["vf_zero.o"]},
        )
        (self.tree / "libavfilter" / "vf_zero.c").symlink_to("/dev/zero")
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("symbolic link in the tree", err)

    @unittest.skipIf(os.name == "nt", "needs POSIX links")
    def test_link_below_the_root_is_input_error(self) -> None:
        """A linked source, build script or directory is refused, wherever it points."""
        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory).resolve()
            (outside / "vf_real.c").write_text("int run(void) { return 0; }\n", encoding="utf-8")
            for name, target in (
                ("libavfilter/vf_link.c", outside / "vf_real.c"),
                ("libavfilter/vf_link.c", Path("allfilters.c")),
                ("libavfilter/vf_##[error].c", Path("vf_##[error].c")),
                ("configure", Path("configure")),
                ("libavformat", outside / "libavformat"),
                ("libavformat", outside / ("a" * 300)),
            ):
                with self.subTest(name=name, target=target):
                    self.write_tree("", {}, {})
                    path = self.tree / name
                    if path.is_dir():
                        path.rename(outside / f"moved{len(target.name)}")
                    path.unlink(missing_ok=True)
                    path.symlink_to(target)
                    status, _, err = self.run_check()
                    path.unlink()
                    self.assertEqual(status, 2)
                    self.assertIn("symbolic link in the tree", err)
                    self.assertNotIn("#", err)

    def test_listing_error_is_input_error(self) -> None:
        """An error while listing the tree is escaped and never a traceback."""
        self.write_tree("", {}, {})
        for error in (OSError(36, "File name too long", "##[error]"), RecursionError("#")):
            with (
                self.subTest(error=error),
                unittest.mock.patch.object(Path, "rglob", side_effect=error),
            ):
                status, _, err = self.run_check()
                self.assertEqual(status, 2)
                self.assertIn("\\u0023", err)
                self.assertNotIn("#", err)

    @unittest.skipIf(os.name == "nt", "needs POSIX links")
    def test_linked_root_is_read(self) -> None:
        """Only links below the root are refused, so a linked checkout still works."""
        self.write_tree("", {"vf_odd.c": "int run(void) { return 0; }\n"}, {"odd": ["vf_odd.o"]})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "ffmpeg"
            root.symlink_to(self.tree, target_is_directory=True)
            with unittest.mock.patch.object(self, "tree", root):
                self.assertEqual(self.run_check()[0], 0)

    @unittest.skipIf(os.name == "nt", "needs POSIX file names")
    def test_unsafe_file_name_is_escaped_in_every_output(self) -> None:
        """A file name cannot start a log command, close a fence or break the output."""
        name = "vf_a\n::error::x\r##[error]%0A```.c"
        source = "const FFFilter ff_vf_odd = {0};\nint run(void) { return sws_scale(); }\n"
        self.write_tree("", {name: source}, {}, registered=("odd",))
        warn = self.tree / "warn.txt"
        status, out, _ = self.run_check("--warn-file", str(warn))
        self.assertEqual(status, 0)
        shown = "vf_a\\u000a::error::x\\u000d\\u0023\\u0023[error]\\u00250A" + "\\u0060" * 3
        shown += ".c:2 (sws_scale)"
        self.assertIn(shown, out)
        self.assertEqual(
            warn.read_text(encoding="utf-8"),
            f"odd libswscale: new gap, libavfilter/{shown}\n",
        )
        path = self.tree / "libavfilter" / name
        path.unlink()
        path.mkdir()
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertEqual(err.count("\n"), 1)
        self.assertIn("\\u000a::error::x", err)

    @unittest.skipUnless(sys.platform == "linux", "needs file names that are not UTF-8")
    def test_file_name_that_is_not_utf8_is_reported(self) -> None:
        """A file name with an invalid byte is escaped, not a crash while printing."""
        source = "const FFFilter ff_vf_odd = {0};\n#endif\n"
        self.write_tree("", {"vf_\udcff.c": source}, {}, registered=("odd",))
        status, _, err = self.run_check()
        self.assertEqual(status, 2)
        self.assertIn("libavfilter/vf_\\udcff.c:2", err)

    def test_exceptions_file_over_byte_bound_is_input_error(self) -> None:
        """An exceptions file exceeding MAX_BYTES_PER_FILE raises an input error."""
        self.write_tree(
            "",
            {"vf_clean.c": "int run(void) { return 0; }\n"},
            {"clean": ["vf_clean.o"]},
        )
        self.exceptions.write_text("#" * 129, encoding="utf-8")
        with unittest.mock.patch.object(filter_lib_deps, "MAX_BYTES_PER_FILE", 128):
            status, _, err = self.run_check()
            self.assertEqual(status, 2)
            self.assertIn("exceptions file exceeds 128 bytes", err)

    def test_read_regular_bounds_exact_limit(self) -> None:
        """Direct reads return exact-limit bytes and raise when exceeding limit."""
        exact_path = self.tree / "exact.bin"
        exact_path.write_bytes(b"0123456789")
        result = filter_lib_deps._read_regular(exact_path, 10, "exact file")
        self.assertEqual(result, b"0123456789")

        over_path = self.tree / "over.bin"
        over_path.write_bytes(b"0123456789x")
        with self.assertRaises(filter_lib_deps.InputError) as context:
            filter_lib_deps._read_regular(over_path, 10, "over file")
        self.assertIn("exceeds 10 bytes", str(context.exception))

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "needs /proc/self/fd")
    def test_read_regular_closes_descriptor_when_open_fails(self) -> None:
        """The descriptor is closed when open fails after acquiring it."""
        target = self.tree
        opened: list[int] = []
        real_os_open = os.open

        def track_open(path, flags, *args):
            """Call real os.open and record the acquired descriptor."""
            descriptor = real_os_open(path, flags, *args)
            opened.append(descriptor)
            return descriptor

        count_before = len(list(Path("/proc/self/fd").iterdir()))
        with unittest.mock.patch.object(filter_lib_deps.os, "open", side_effect=track_open):
            with self.assertRaises(filter_lib_deps.InputError) as context:
                filter_lib_deps._read_regular(target, 10, "file")
            self.assertIn("cannot read", str(context.exception))
        self.assertEqual(len(opened), 1)
        count_after = len(list(Path("/proc/self/fd").iterdir()))
        self.assertEqual(count_before, count_after)


if __name__ == "__main__":
    unittest.main()
