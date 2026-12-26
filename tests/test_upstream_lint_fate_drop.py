# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Replay the fate-drop step on the FFmpeg pull 25724 discard tests and its record bounds."""

from __future__ import annotations

import tempfile
import unittest
import unittest.mock
from collections.abc import Callable
from pathlib import Path

from scripts import upstream_lint, upstream_lint_fate_drop
from scripts.upstream_lint_fate_refs import read_files
from scripts.upstream_lint_fate_vars import commands
from tests.helpers import run_git

MAK = "tests/fate/filter-video.mak"
REF = "tests/ref/fate/filter-find_rect-"
METADATA = (
    "FILTER_METADATA_COMMAND = ffprobe$(PROGSSUF)$(EXESUF) -of compact=p=0 "
    "-show_entries frame=pts:frame_tags -bitexact -f lavfi\n"
)
OBJECT = "find_rect=object='$(TARGET_PATH)/tests/data/fate/find_rect_obj.pgm'"
PADDED = "color=black:s=4x4:d=2:r=1,pad=8:8:0:0:white,pad=64:64:16:16:black,format=yuv420p"
TAG = "|tag:lavfi.rect.x=16|tag:lavfi.rect.score=0.000000\n"
HEADER = "#tb 0: 1/1\n#media_type 0: video\n#codec_id 0: rawvideo\n#dimensions 0: 64x64\n"
DROPS = ("xmin-discard", "ymin-discard", "largeobj-discard")
CRC = "0,          {0},          {1},        1,    6144, 0x{2}\n"


def probe(name: str, graph: str, options: str) -> str:
    """Return one ffprobe metadata CMD line of a find_rect test."""
    return (
        f"fate-filter-find_rect-{name}: CMD = run $(FILTER_METADATA_COMMAND) "
        f'"{graph},{OBJECT}{options}"\n'
    )


def framecrc(name: str, options: str) -> str:
    """Return one framecrc -xerror CMD line of a find_rect test."""
    return (
        f"fate-filter-find_rect-{name}: CMD = framecrc -xerror -filter_complex "
        f'"{PADDED},{OBJECT}{options}" -c:v rawvideo\n'
    )


def pull_head(found_graph: str) -> str:
    """Return the find_rect block of pull 25724 with a chosen found-discard graph."""
    return (
        METADATA
        + probe("found", PADDED, "")
        + probe("found-discard", found_graph, ":discard=1")
        + probe("xmin-nodiscard", PADDED, ":xmin=30:xmax=10:discard=0")
        + framecrc("xmin-discard", ":xmin=30:xmax=10:discard=1")
        + framecrc("ymin-discard", ":ymin=30:ymax=10:discard=1")
        + framecrc("largeobj-discard", ":discard=1")
    )


def probe_ref(*pts: int) -> str:
    """Return ffprobe compact records with the given pts values."""
    return "".join(f"pts={value}{TAG}" for value in pts)


class RecordTest(unittest.TestCase):
    """Bound the reference records the step reads and the kept-after-drop rule."""

    def test_probe_and_framecrc_records_are_read(self) -> None:
        """ffprobe pts= records and framecrc stream 0 records give their pts in order."""
        self.assertEqual(upstream_lint_fate_drop.record_streams(probe_ref(1, 2)), [[1, 2]])
        crc = HEADER + CRC.format(0, 0, 1) + CRC.format(3, 3, 2)
        self.assertEqual(upstream_lint_fate_drop.record_streams(crc), [[0, 3]])
        reordered = HEADER + "".join(CRC.format(pts, pts, 1) for pts in (0, 3, 1, 2))
        self.assertEqual(upstream_lint_fate_drop.record_streams(reordered), [[0, 1, 2, 3]])

    def test_headers_other_streams_and_text_give_no_record(self) -> None:
        """Header lines, stream 1 records and free text are not frame records."""
        text = HEADER + "1, 0, 0, 1024, 4096, 0x3\nnpts=4\nframe pts=5 kept\n"
        self.assertEqual(upstream_lint_fate_drop.record_streams(text), [])

    def test_kept_after_drop_needs_a_late_first_frame_or_a_gap(self) -> None:
        """A first pts above 0 or a pts gap shows a kept frame after a dropped one."""
        for pts in ([1, 2], [0, 2, 3], [0, 1024, 3072], [5]):
            with self.subTest(pts=pts):
                self.assertTrue(upstream_lint_fate_drop.keeps_after_drop(pts))

    def test_contiguous_or_empty_records_do_not_show_a_drop(self) -> None:
        """Records from pts 0 without a gap, one frame at 0, and no records show none."""
        for pts in ([], [0], [0, 1], [0, 512, 1024], [0, 0]):
            with self.subTest(pts=pts):
                self.assertFalse(upstream_lint_fate_drop.keeps_after_drop(pts))

    def test_reference_over_the_record_bound_is_an_error(self) -> None:
        """A reference over MAX_RECORD_LINES lines raises; it is never judged cut short."""
        bound = upstream_lint_fate_drop.MAX_RECORD_LINES
        over = probe_ref(*range(bound), bound + 1)
        for check in (
            upstream_lint_fate_drop.record_streams,
            lambda text: upstream_lint_fate_drop.findings(
                {"a-discard": text}, FindingsTest.COMMANDS
            ),
        ):
            with self.subTest(check=check):
                with self.assertRaises(ValueError) as caught:
                    check(over)
                self.assertIn(f"over the {bound}-line bound", str(caught.exception))

    def test_reference_at_the_record_bound_is_read_whole(self) -> None:
        """A reference of exactly MAX_RECORD_LINES lines keeps its gap at the last record."""
        bound = upstream_lint_fate_drop.MAX_RECORD_LINES
        try:
            (pts,) = upstream_lint_fate_drop.record_streams(probe_ref(*range(bound - 1), bound))
        except ValueError as error:
            self.fail(f"a reference of exactly {bound} lines was refused: {error}")
        else:
            self.assertEqual((len(pts), pts[-1]), (bound, bound))
            self.assertTrue(upstream_lint_fate_drop.keeps_after_drop(pts))

    def test_smallest_step_is_computed_once(self) -> None:
        """The gap check takes the smallest positive step once, not once per step."""
        with unittest.mock.patch.object(
            upstream_lint_fate_drop, "min", side_effect=min, create=True
        ) as counted:
            self.assertFalse(upstream_lint_fate_drop.keeps_after_drop(list(range(1000))))
            self.assertTrue(upstream_lint_fate_drop.keeps_after_drop([*range(1000), 1001]))
        self.assertEqual(counted.call_count, 2)

    def test_drop_mode_reads_discard_and_drop_options(self) -> None:
        """discard or drop set to 1, true, yes or on marks a drop-mode command."""
        for command in ("a,find_rect=discard=1", "x:drop=true", "f=o:discard=yes -c:v", "drop=On"):
            with self.subTest(command=command):
                self.assertTrue(upstream_lint_fate_drop.drop_mode([command]))
        for command in ("discard=0", "nodiscard=1", "discard=10", "drop_frames=1", ""):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_drop.drop_mode([command]))

    def test_drop_mode_reads_quoted_values(self) -> None:
        """Quoted on values count, quoted off values do not, and an open quote is an error."""
        for command in ("\"x,find_rect=discard='1'\"", "drop='on'", 'a:discard="true":b'):
            with self.subTest(command=command):
                self.assertTrue(upstream_lint_fate_drop.drop_mode([command]))
        for command in ("discard='0'", "drop='off'"):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_drop.drop_mode([command]))
        for command in ("discard='1\"", "discard='1"):
            with self.subTest(command=command), self.assertRaises(ValueError) as caught:
                upstream_lint_fate_drop.drop_mode([command])
            self.assertIn("cannot split the command into words", str(caught.exception))

    def test_drop_mode_follows_the_quoting_of_filter_strings(self) -> None:
        """Quoted or escaped separators stay in a value; option strings split at blanks."""
        for command in (
            "framecrc -i a.nut -vf \"movie='a\\\\:drop=1',scale\"",
            "framecrc -i a.nut -vf 'movie=a\\\\:drop=1'",
            "framecrc -metadata drop=1 -metadata:s:v discard=1 -i a.nut",
            "framecrc -i a.nut -vf 'movie=a.nut:comment=drop=1'",
            'transcode wav a.wav nut "-i x:drop=1 -c copy"',
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_drop.drop_mode([command]))
        for command in (
            'transcode wav a.wav nut "-c copy -bsf:v noise=amount=-1:drop=1"',
            'transcode wav a.wav nut "-bsf:v noise=drop=1 -c copy"',
            "framecrc -i a.nut -vf \"movie='a:b':drop=1,scale\"",
            "framecrc -i a.nut -vf \"find_rect='object=o.pgm:drop=1',scale\"",
            "framecrc -i a.nut -vf 'movie=a\\:drop=1'",
            'framecrc -i a.nut -filter_complex "[0:v]find_rect=drop=enable[x]"',
        ):
            with self.subTest(command=command):
                self.assertTrue(upstream_lint_fate_drop.drop_mode([command]))
        self.assertFalse(
            upstream_lint_fate_drop.drop_mode(['transcode a b "-bsf:v noise=drop=-4"'])
        )

    def test_quoted_input_name_is_no_option(self) -> None:
        """A quoted input name holding drop=1 enables nothing."""
        for command in ('framecrc -i "drop=1"', "framecrc -i 'a b:drop=1' -c copy"):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_drop.drop_mode([command]))

    def test_lavfi_input_is_a_filter_graph(self) -> None:
        """The word after -i is a graph after -f lavfi, and a file for the next input."""
        graph = 'framecrc -f lavfi -i "color=black,find_rect=o.pgm:drop=1"'
        self.assertTrue(upstream_lint_fate_drop.drop_mode([graph]))
        unread = "\ue000\ue003DURATION\ue001"
        for command in (
            "framecrc -f lavfi -i color -i x:drop=1",
            "framecrc -f nut -i x:drop=1",
            f"framecrc -f lavfi -t {unread} -i color",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_drop.drop_mode([command]))
        with self.assertRaisesRegex(ValueError, "cannot tell whether"):
            upstream_lint_fate_drop.drop_mode([f"run ffprobe -f lavfi color,find_rect=o{unread}"])

    def test_word_after_a_valueless_probe_option_is_a_graph(self) -> None:
        """After -f lavfi ffprobe reads the word behind -bitexact as its input graph."""
        unread = "\ue000\ue003DURATION\ue001"
        for options in ("-bitexact", "-show_frames -bitexact", "-of flat -hide_banner"):
            with self.subTest(options=options):
                command = f"run ffprobe -f lavfi {options} color,find_rect=o"
                self.assertTrue(upstream_lint_fate_drop.drop_mode([f"{command}:drop=1"]))
                self.assertFalse(upstream_lint_fate_drop.drop_mode([command]))
                with self.assertRaisesRegex(ValueError, "cannot tell whether"):
                    upstream_lint_fate_drop.drop_mode([command + unread])
        for command in (
            f"run ffprobe -f lavfi -show_entries {unread} color",
            f"run ffprobe -f nut -bitexact {unread}",
        ):
            with self.subTest(command=command):
                self.assertFalse(upstream_lint_fate_drop.drop_mode([command]))

    def test_no_form_of_a_probe_flag_takes_no_value(self) -> None:
        """After -f lavfi the word behind -nobitexact is the input graph; -noise takes a value."""
        unread = "\ue000\ue003DURATION\ue001"
        for option in ("-nobitexact", "-noprivate", "-nofind_stream_info", "-noshow_data"):
            with self.subTest(option=option):
                command = f"run ffprobe -f lavfi {option} color,find_rect=o"
                self.assertTrue(upstream_lint_fate_drop.drop_mode([f"{command}:drop=1"]))
                with self.assertRaisesRegex(ValueError, "cannot tell whether"):
                    upstream_lint_fate_drop.drop_mode([command + unread])
        for option in ("-noise", "-no", "-nonobitexact", "nobitexact"):
            with self.subTest(option=option):
                command = f"run ffprobe -f lavfi {option} {unread}"
                if option.startswith("-"):
                    self.assertFalse(upstream_lint_fate_drop.drop_mode([command]))
                else:
                    with self.assertRaisesRegex(ValueError, "cannot tell whether"):
                        upstream_lint_fate_drop.drop_mode([command])

    def test_section_line_ends_the_held_stream(self) -> None:
        """A record without an index does not take the stream of the section before it."""
        text = (
            "[FRAME]\nmedia_type=video\nstream_index=0\npts=0\n[/FRAME]\n"
            "[FRAME]\nmedia_type=video\nstream_index=0\npts=1\n[/FRAME]\n"
            "[FRAME]\npts=5\n[/FRAME]\n"
        )
        self.assertEqual(upstream_lint_fate_drop.record_streams(text), [[0, 1]])

    def test_streams_are_judged_apart(self) -> None:
        """Two streams that each run without a gap do not make one gap together."""
        mixed = "".join(
            f"packet|codec_type={kind}|stream_index={index}|pts={pts}|dts={pts}\n"
            for kind, index, pts in (
                ("video", 0, 0),
                ("audio", 1, 0),
                ("video", 0, 512),
                ("audio", 1, 1024),
            )
        )
        streams = upstream_lint_fate_drop.record_streams(mixed)
        self.assertEqual(streams, [[0, 512], [0, 1024]])
        self.assertFalse(any(map(upstream_lint_fate_drop.keeps_after_drop, streams)))
        gap = "".join(f"[FRAME]\nstream_index=1\npts={pts}\n[/FRAME]\n" for pts in (0, 1, 3))
        self.assertEqual(upstream_lint_fate_drop.record_streams(gap), [[0, 1, 3]])
        sections = "".join(
            f"[PACKET]\nstream_index={index}\npts={pts}\n[/PACKET]\n"
            for index, pts in ((0, 0), (1, 1), (0, 2), (1, 5))
        )
        self.assertEqual(upstream_lint_fate_drop.record_streams(sections), [[0, 2], [1, 5]])

    def test_own_line_media_types_are_judged_apart(self) -> None:
        """A media type on its own line keeps video and audio apart, inside and outside sections."""
        rows = (("video", 0), ("video", 1), ("audio", 5))
        section = "[FRAME]\nmedia_type={0}\npts={1}\n[SIDE_DATA]\nx=1\n[/SIDE_DATA]\n[/FRAME]\n"
        for form in (section, "media_type={0}\npts={1}\n", "codec_type={0}\npts={1}\n"):
            with self.subTest(form=form):
                text = "".join(form.format(*row) for row in rows)
                self.assertEqual(upstream_lint_fate_drop.record_streams(text), [])
                single = "".join(form.format("video", pts) for _, pts in rows)
                self.assertEqual(upstream_lint_fate_drop.record_streams(single), [[0, 1, 5]])

    def test_own_line_stream_index_holds_until_the_next_media_type(self) -> None:
        """Without sections the index names the pts after it, and not a later subtitle frame."""
        text = "".join(
            f"media_type={kind}\nstream_index={index}\npts={pts}\n"
            for kind, index, pts in (("video", 0, 0), ("audio", 1, 3), ("video", 0, 1))
        )
        self.assertEqual(upstream_lint_fate_drop.record_streams(text), [[0, 1], [3]])
        subtitle = f"{text}media_type=subtitle\npts=9\n"
        self.assertEqual(upstream_lint_fate_drop.record_streams(subtitle), [[0, 1], [3]])

    def test_mixed_records_without_a_stream_are_no_evidence(self) -> None:
        """Records of two media types, or whose pts go back, name no single stream."""
        for text in (
            "frame|media_type=video|pts=0\nframe|media_type=video|pts=1\nframe|media_type=audio|pts=3",
            probe_ref(0, 0, 2),
            probe_ref(2, 1),
            f"stream_index=0|pts=0\n{probe_ref(2)}",
        ):
            with self.subTest(text=text):
                streams = upstream_lint_fate_drop.record_streams(text)
                self.assertFalse(any(map(upstream_lint_fate_drop.keeps_after_drop, streams)))

    def test_drop_mode_ignores_option_text_in_file_names(self) -> None:
        """Input names holding drop=1 or drop=0 enable nothing; a real option beside one does."""
        for value in ("1", "0"):
            for name in (
                f"framecrc -i $(TARGET_PATH)/tests/data/drop={value}.nut",
                f"framecrc -i drop={value}.nut",
                f"framecrc -i drop={value}",
                f"framecrc -i tests/data/drop={value} -c copy",
                f"framecrc -f lavfi -i movie=drop={value}.nut",
            ):
                with self.subTest(command=name):
                    self.assertFalse(upstream_lint_fate_drop.drop_mode([name]))
                    used = f'{name} -vf "find_rect=o.pgm:drop=1,scale"'
                    self.assertTrue(upstream_lint_fate_drop.drop_mode([used]))


class FindingsTest(unittest.TestCase):
    """Decide the change-level finding from drop-mode references."""

    COMMANDS = {
        "fate-a-discard": ["run x discard=1"],
        "fate-b-discard": ["framecrc discard=1"],
        "fate-c": ["run x discard=0"],
    }

    def test_no_kept_frame_after_a_drop_is_one_finding(self) -> None:
        """Drop-mode references without a kept frame after a drop give one finding naming them."""
        found = upstream_lint_fate_drop.findings(
            {"b-discard": HEADER, "a-discard": probe_ref(0, 1), "c": probe_ref(3)}, self.COMMANDS
        )
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith("fate-a-discard, fate-b-discard: "), found[0])

    def test_one_reference_keeping_a_frame_after_a_drop_passes(self) -> None:
        """One drop-mode reference with a late first frame clears the change."""
        refs = {"a-discard": probe_ref(1, 2), "b-discard": HEADER}
        self.assertEqual(upstream_lint_fate_drop.findings(refs, self.COMMANDS), [])

    def test_every_reference_is_bounded_before_one_passes(self) -> None:
        """An overlong reference raises whether it sorts before or after a passing one."""
        bound = upstream_lint_fate_drop.MAX_RECORD_LINES
        over = probe_ref(*range(bound), bound + 1)
        passing = probe_ref(1, 2)
        for order, refs in (
            ("overlong after", {"a-discard": passing, "b-discard": over}),
            ("overlong first", {"a-discard": over, "b-discard": passing}),
        ):
            with self.subTest(order=order), self.assertRaises(ValueError):
                upstream_lint_fate_drop.findings(refs, self.COMMANDS)

    def test_no_drop_mode_reference_gives_no_finding(self) -> None:
        """References of tests without a drop option, or without a command, are out of scope."""
        refs = {"c": probe_ref(0, 1), "d": probe_ref(0)}
        self.assertEqual(upstream_lint_fate_drop.findings(refs, self.COMMANDS), [])
        self.assertEqual(upstream_lint_fate_drop.drop_tests(refs, self.COMMANDS), [])


class FateDropStepTest(unittest.TestCase):
    """Run the fate-drop step on disposable Git trees shaped like pull 25724."""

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

    def pulled(self, found_graph: str, found_ref: str) -> str:
        """Commit the pull 25724 find_rect shape with one found-discard variant."""
        self.write(MAK, pull_head(found_graph))
        self.write(f"{REF}found", probe_ref(0, 1))
        self.write(f"{REF}found-discard", found_ref)
        self.write(f"{REF}xmin-nodiscard", probe_ref(0, 1))
        for name in DROPS:
            self.write(f"{REF}{name}", HEADER)
        return self.commit("fate/filter-video: add find_rect tests")

    def step(self, base: str, head: str) -> upstream_lint.Step:
        """Run the fate-drop step through the same error collector as the CLI."""
        return upstream_lint._collect(
            "fate-drop", lambda: upstream_lint._fate_drop(self.root, base, head)
        )

    def test_planted_25724_pull_head_fails(self) -> None:
        """Pull head 7616987f6d: found-discard keeps pts 0 and 1, the other drops keep none."""
        head = self.pulled(PADDED, probe_ref(0, 1))
        result = self.step(self.base, head)
        self.assertEqual(result.rc, 1, result.output)
        first = result.output.splitlines()[0]
        self.assertTrue(
            first.startswith(
                "fate-filter-find_rect-found-discard, fate-filter-find_rect-largeobj-discard, "
                "fate-filter-find_rect-xmin-discard, fate-filter-find_rect-ymin-discard: "
            ),
            first,
        )
        self.assertIn("4 drop-mode reference(s) checked, 1 finding(s)", result.output)

    def test_tpad_head_keeping_frames_after_a_drop_passes(self) -> None:
        """Pushed head 18f4d34efd: tpad=start=1 drops pts 0 and keeps pts 1 and 2."""
        head = self.pulled(f"{PADDED},tpad=start=1", probe_ref(1, 2))
        result = self.step(self.base, head)
        self.assertEqual(result.rc, 0, result.output)
        self.assertIn("4 drop-mode reference(s) checked, 0 finding(s)", result.output)

    def test_fix_commit_on_the_pull_head_passes(self) -> None:
        """The follow-up commit that only changes found-discard clears the range it starts."""
        head = self.pulled(PADDED, probe_ref(0, 1))
        self.write(MAK, pull_head(f"{PADDED},tpad=start=1"))
        self.write(f"{REF}found-discard", probe_ref(1, 2))
        fixed = self.commit("fate/filter-video: keep a frame after a find_rect discard")
        self.assertEqual(self.step(head, fixed).rc, 0)

    def test_changed_drop_reference_is_judged(self) -> None:
        """A changed reference that loses its kept frame after a drop is a finding."""
        head = self.pulled(f"{PADDED},tpad=start=1", probe_ref(1, 2))
        self.write(MAK, pull_head(PADDED))
        self.write(f"{REF}found-discard", probe_ref(0, 1))
        worse = self.commit("fate/filter-video: drop only trailing frames")
        result = self.step(head, worse)
        self.assertEqual(result.rc, 1, result.output)
        self.assertIn("1 drop-mode reference(s) checked, 1 finding(s)", result.output)

    def test_no_changed_drop_reference_passes(self) -> None:
        """A range without drop-mode reference changes reports that and passes."""
        self.write(f"{REF}found", probe_ref(0, 1))
        self.write(MAK, METADATA + probe("found", PADDED, ""))
        head = self.commit("fate/filter-video: add a find_rect probe test")
        result = self.step(self.base, head)
        self.assertEqual(result.rc, 0, result.output)
        self.assertIn("no drop-mode FATE reference added or changed", result.output)

    def test_reference_without_a_literal_command_is_named(self) -> None:
        """A reference whose test has no literal CMD line is named, and the result stays rc 0."""
        drop = f"framecrc {OBJECT}:discard=1\n"
        for rule in (
            f"fate-filter-find_rect-x: CMD := {drop}",
            f"fate-filter-find_rect-%: CMD = {drop}",
            f"$(TESTS): CMD = {drop}",
            f"fate-other: CMD = {drop}fate-other: REF = {REF}x\n",
        ):
            with self.subTest(rule=rule):
                self.write(MAK, METADATA + rule)
                self.write(f"{REF}x", HEADER)
                result = self.step(self.base, self.commit("fate/filter-video: add a test"))
                self.assertEqual(result.rc, 0, result.output)
                lines = result.output.splitlines()
                self.assertIn(
                    "not judged, no literal CMD read: fate-filter-find_rect-x", lines, result.output
                )

    def test_only_unjudged_references_are_named(self) -> None:
        """Beside judged tests the step names only the references it did not judge, sorted."""
        note = "not judged, no literal CMD read: "
        head = self.pulled(PADDED, probe_ref(0, 1))
        self.assertNotIn(note, self.step(self.base, head).output)
        for name in ("z", "a"):
            self.write(f"{REF}{name}", HEADER)
        result = self.step(self.base, self.commit("fate/filter-video: add two references"))
        self.assertEqual(result.rc, 1, result.output)
        self.assertIn(
            f"{note}fate-filter-find_rect-a, fate-filter-find_rect-z", result.output.splitlines()
        )

    def test_named_reference_cannot_add_a_line_or_an_entry(self) -> None:
        """A line break or a comma in a reference name stays inside one quoted entry."""
        self.write(f"{REF}x\nPASS fate-drop", HEADER)
        self.write(f"{REF}y, fate-z", HEADER)
        result = self.step(self.base, self.commit("fate/filter-video: add two references"))
        self.assertEqual(result.rc, 0, result.output)
        self.assertEqual(
            result.output.splitlines()[0],
            "not judged, no literal CMD read: "
            "'fate-filter-find_rect-x\\nPASS fate-drop', 'fate-filter-find_rect-y, fate-z'",
        )
        self.assertEqual(len(result.output.splitlines()), 2, result.output)

    def test_reference_of_a_changed_file_type_is_named(self) -> None:
        """A link replaced by a file is named as not judged; findings and rc stay as they were."""
        self.write(MAK, pull_head(PADDED))
        link = self.root / f"{REF}found-discard"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to("other")
        before = self.commit("fate: add a linked reference")
        link.unlink()
        self.write(f"{REF}found-discard", HEADER)
        result = self.step(before, self.commit("fate: replace the link"))
        self.assertEqual(result.rc, 0, result.output)
        self.assertEqual(
            result.output.splitlines(),
            [
                "not judged, file type changed: fate-filter-find_rect-found-discard",
                "no drop-mode FATE reference added or changed",
            ],
        )

    def test_reference_over_the_record_bound_is_rc_2(self) -> None:
        """A drop-mode reference over the bound, gap after the bound, is an rc 2 limit error."""
        bound = upstream_lint_fate_drop.MAX_RECORD_LINES
        head = self.pulled(PADDED, probe_ref(*range(bound), bound + 1))
        try:
            result = self.step(self.base, head)
        except ValueError as error:
            self.fail(f"the limit error escaped the step collector: {error}")
        else:
            self.assertEqual(result.rc, 2, result.output)
            self.assertIn(f"over the {bound}-line bound", result.output)

    def variable_step(self, assignments: str, options: str) -> upstream_lint.Step:
        """Run the step on one new framecrc test whose options come from make variables."""
        self.write(MAK, METADATA + assignments + framecrc("x", options))
        self.write(f"{REF}x", HEADER)
        return self.step(self.base, self.commit("fate/filter-video: add a find_rect test"))

    def test_option_value_from_a_make_variable_is_read(self) -> None:
        """A value or a whole option from one plain variable is judged as if written out."""
        for assignments, options, code in (
            ("DISCARD = 1\n", ":discard=$(DISCARD)", 1),
            ("DISCARD = 0\n", ":discard=$(DISCARD)", 0),
            ("ON = 1\nOPTS := :discard=$(ON)\n", "${OPTS}", 1),
            ("fate-filter-find_rect-%: D = 1\nD = 0\n", ":discard=$(D)", 1),
            ("fate-other: D = 1\nD = 0\n", ":discard=$(D)", 0),
        ):
            with self.subTest(assignments=assignments):
                result = self.variable_step(assignments, options)
                self.assertEqual(result.rc, code, result.output)

    def test_option_from_an_unread_variable_is_rc_2(self) -> None:
        """A variable without one plain value that can switch drop mode on is an error."""
        for assignments, options in (
            ("", ":discard=$(DISCARD)"),
            ("DISCARD = 1\nDISCARD = 0\n", ":discard=$(DISCARD)"),
            ("DISCARD =\nDISCARD += 1\n", ":discard=$(DISCARD)"),
            ("DISCARD += 1\n", ":discard=$(DISCARD)"),
            ("$(TESTS): D = 0\nD = 1\n", ":discard=$(D)"),
            ("OPTS =\nOPTS = :discard=1\n", "$(OPTS)"),
            ("", "$(OPTS)"),
            ("ON = 1\n", ":discard=$(if $(ON),1,0)"),
            ("DISCARD+=1\n", ":discard=$(DISCARD)"),
            ("D = 0\nN = D\n$(N) = 1\n", ":discard=$(D)"),
            ("define OPTS\n:discard=1\nendef\n", "$(call OPTS)"),
            ("OPTS != cat options\n", "$(OPTS)"),
            ("", ":xmin=$(shell cat options)"),
            ("filter = 0\nfilter = :discard=1\n", ":xmin=$(filter)"),
            ("X = OPTS\nOPTS = :discard=1\n", "$($(X))"),
            ("X = NONE\n", "$($(X))"),
            ("X = F\nF = :discard=1\n", "$(call $(X))"),
        ):
            with self.subTest(assignments=assignments, options=options):
                result = self.variable_step(assignments, options)
                self.assertEqual(result.rc, 2, result.output)
                self.assertIn("cannot tell whether", result.output)

    def test_unread_variable_without_an_option_is_harmless(self) -> None:
        """Values without a drop option leave the command readable, whichever make picks."""
        for assignments, options in (
            ("SIZE = :xmin=1\nSIZE = :xmin=2\n", "$(SIZE)"),
            ("define SIZE\n:xmin=1\nendef\ndefine T\n:discard=1\nendef\n", "$(SIZE)"),
            ("SIZE = 1\nS$(E)X = :discard=1\n", ":xmin=$(SIZE)"),
            ("", ":xmin=$(word 2, $(subst -, ,$(@)))"),
        ):
            with self.subTest(assignments=assignments, options=options):
                result = self.variable_step(assignments, options)
                self.assertEqual(result.rc, 0, result.output)

    def test_unread_variable_outside_a_graph_counts_only_with_an_option(self) -> None:
        """Beside the graph a variable matters when a value of it names a drop option."""
        for assignments, code in (
            ("", 0),
            ("OPTS = -vf a=drop=1\nOPTS = -an\n", 2),
            ("define T\nOPTS = $(1)\nendef\n", 2),
            ("define OPTS\n-bsf:v noise=drop=1\nendef\n", 2),
            ("OPTS$(E) = -bsf:v noise=drop=1\n", 2),
            ("OPTS = -an\n$(foreach n,S,$(eval OPT$(n) = -vf a=drop=1))\n", 2),
            ("OPTS = -an\n$(foreach n,S,$(eval X$(n) = -vf a=drop=1))\n", 0),
            ("OPTS = $(if $(E),-bsf:v noise=drop=1)\n", 2),
            ("OPTS = -frame_drop_threshold 1\nOPTS = -an\n", 0),
            ("OPTS = $(OPTS_$(N))\nOPTS_a = -vf a=drop=1\n", 2),
            ("OPTS = $(OPTS_$(N))\nOPTS_a = $(D)\nD = -vf a=drop=1\n", 2),
            ("OPTS = $(OPTS_$(N))\nOPTS_a = -an\nOTHER = -vf a=drop=1\n", 0),
            ("OPTS = $(call $(N))\ndefine F\n-vf a=drop=1\nendef\n", 2),
            ("OPTS = $(call F_$(N),1)\nF_a = -vf a=drop=$(1)\n", 2),
            ("OPTS = $(value F$(N))\nF_a = -vf a=drop=1\n", 2),
            ("OPTS = $(F$(N):x=y)\nF_a = -vf a=drop=1\n", 2),
            ("OPTS = $(OPTS_$(N))\nOPTS$(E) = -vf a=drop=1\n", 2),
        ):
            with self.subTest(assignments=assignments):
                command = "fate-filter-find_rect-x: CMD = framecrc -i a.nut $(OPTS)\n"
                self.write(MAK, METADATA + assignments + command)
                self.write(f"{REF}x", HEADER + CRC.format(0, 0, code))
                head = self.commit("fate/filter-video: add a find_rect test")
                result = self.step(self.base, head)
                self.assertEqual(result.rc, code, result.output)

    def test_call_of_a_one_line_macro_is_expanded(self) -> None:
        """A call is judged as its macro text with the arguments in place, as make reads it."""
        source = "F = testsrc2=format=$(1):size=$(2)\n"
        macro = "F = :discard=$(1)\n"
        for assignments, options, code in (
            (source, ",$(call F,yuv420p,32x32),negate", 0),
            (source + "G = $(call F,$(1),4x4)\n", ",${call G,rgb24}", 0),
            (macro, "$(call F,1)", 1),
            (macro, "$(call F,0)", 0),
            (macro + "ON = 1\n", "$(call F,$(ON))", 1),
            ("F = :xmin=$(1):discard=$2\n", "$(call F,1,1)", 1),
            ("F = :xmin=$(1):discard=$2\n", "$(call F,1)", 0),
            ("F = :xmin=$(1):discard=$2\n", "$(call F,$(subst a,1,x),0)", 0),
            ("F = :xmin=$$1\n", "$(call F,:discard=1)", 0),
        ):
            with self.subTest(assignments=assignments, options=options):
                result = self.variable_step(assignments, options)
                self.assertEqual(result.rc, code, result.output)

    def test_call_that_is_not_expanded_is_judged_by_its_texts(self) -> None:
        """An unread macro is an error when it is unset, or when it or an argument names a drop."""
        define = "define F\n:xmin=$(1)\nendef\n"
        for assignments, options, code in (
            (define, "$(call F,yuv420p)", 0),
            ("define F\n:discard=$(1)\nendef\n", "$(call F,1)", 2),
            (define, "$(call F,1:discard=1)", 2),
            (define, "$(call F,$(NONE))", 2),
            ("", "$(call F,1)", 2),
            (define + "define G\n$(call F,$(1))\nendef\n", "$(call G,1)", 0),
        ):
            with self.subTest(assignments=assignments, options=options):
                result = self.variable_step(assignments, options)
                self.assertEqual(result.rc, code, result.output)

    def test_function_arguments_are_no_variable_names(self) -> None:
        """Plain words in a make function or a suffix replacement name no variable."""
        for assignments, options, code in (
            ("", ":xmin=$(subst yuv,rgb,yuv420p)", 0),
            ("SIZE = a.x\n", ":xmin=$(SIZE:.x=y)", 0),
            ("SIZE = :discard=1.x\n", "$(SIZE:.x=)", 2),
            ("", ":xmin=$(subst a,b,$$1)", 0),
            ("", ":xmin=$(subst yuv,rgb,$(NONE))", 2),
            ("SIZE := 1\n$(foreach n,1 2,$(eval SIZE := $(SIZE)0))\n", ":xmin=$(SIZE)", 0),
        ):
            with self.subTest(assignments=assignments, options=options):
                result = self.variable_step(assignments, options)
                self.assertEqual(result.rc, code, result.output)

    def test_value_inside_a_define_is_not_plain(self) -> None:
        """An assignment that only an evaluated define makes gives no plain value."""
        result = self.variable_step("define T\nD = 1\nendef\n", ":discard=$(D)")
        self.assertEqual(result.rc, 2, result.output)

    def test_unread_option_is_an_error_beside_a_drop_option(self) -> None:
        """A readable drop=1 does not hide an unread option in a later word or command."""
        result = self.variable_step("", ':discard=1" -vf "a=drop=$(D)')
        self.assertEqual(result.rc, 2, result.output)

    def test_endless_and_growing_variables_are_rc_2(self) -> None:
        """A variable that names itself, or doubles its text, ends in a bounded error."""
        double = "".join(f"V{i} = $(V{i + 1})$(V{i + 1})\n" for i in range(17)) + "V17 = x\n"
        for assignments, options, message in (
            ("LOOP = $(LOOP)\nLOOP2 = a$(LOOP2)\n", "$(LOOP2)", "still expands after"),
            (double, "$(V0)", "expands over"),
            ("define F\n$(call F,a$(1))\nendef\n", "$(call F,1)", "references to follow"),
            ("define F\n$(call F,$(1)$(1))\nendef\n", "$(call F,1)", "expands over"),
            (f"F = {'$(1)' * 9000}\n", f"$(call F,{'a' * 9000})", "expands over"),
        ):
            with self.subTest(message=message):
                result = self.variable_step(assignments, options)
                self.assertEqual(result.rc, 2, result.output)
                self.assertIn(message, result.output)

    def test_name_with_many_references_is_matched_in_bounded_time(self) -> None:
        """Names and targets with many computed parts are compared without backtracking."""
        name = "V" + "a" * 60
        for line in (f"V{'$(E)' * 30}z = 1\n", f"fate-{'%a' * 30}z: {name} = 1\n"):
            with self.subTest(line=line):
                reading = read_files({MAK: f"{name} = 0\n{line}fate-{name}: CMD = x $({name})\n"})
                self.assertEqual(commands(reading, [f"fate-{name}"]), {f"fate-{name}": ["x 0"]})

    def test_deleted_drop_reference_is_out_of_scope(self) -> None:
        """Deleting the drop-mode references leaves nothing to check."""
        head = self.pulled(PADDED, probe_ref(0, 1))
        for name in ("found-discard", *DROPS):
            (self.root / f"{REF}{name}").unlink()
        gone = self.commit("fate/filter-video: drop the find_rect discard tests")
        self.assertEqual(self.step(head, gone).rc, 0)

    def test_checks_run_fate_drop_after_fate_refs(self) -> None:
        """The upstream checks list runs fate-drop right after fate-refs on the head."""
        head = self.pulled(PADDED, probe_ref(0, 1))
        names: list[str] = []
        collect = upstream_lint._collect

        def only_fate_drop(
            name: str, action: Callable[[], upstream_lint.Step]
        ) -> upstream_lint.Step:
            """Record each step name and run only fate-drop."""
            names.append(name)
            if name == "fate-drop":
                return collect(name, action)
            return upstream_lint.Step(name, 0, "")

        with unittest.mock.patch.object(upstream_lint, "_collect", side_effect=only_fate_drop):
            steps = upstream_lint._checks(self.root, self.base, head, upstream_lint.Waivers())
        self.assertEqual(names[names.index("fate-refs") + 1], "fate-drop")
        result = next(step for step in steps if step.name == "fate-drop")
        self.assertEqual(result.rc, 1, result.output)


if __name__ == "__main__":
    unittest.main()
