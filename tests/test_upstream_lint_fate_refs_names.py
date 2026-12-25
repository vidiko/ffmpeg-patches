# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Check that the empty FATE reference reader follows names built from make references."""

from __future__ import annotations

import itertools
import re
import signal
import tempfile
import unittest
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import FrameType

from scripts import upstream_lint
from scripts.upstream_lint_fate_refs import _fits, accepted, findings
from tests.helpers import run_git

MAK = "tests/fate/a.mak"
MAKEFILE = "tests/Makefile"
CMD_RUN = "fate-t: CMD = run tests/x\n"
CMD_SUFFIX = "fate-t: CMD = run tests/x$(EXESUF)\n"
FUNCTIONS = frozenset({"run"})


def check(files: Mapping[str, str]) -> list[str]:
    """Return the findings for the empty reference fate-t."""
    return findings(["t"], files, FUNCTIONS)


@contextmanager
def time_limit(seconds: float) -> Iterator[None]:
    """Fail the test when its body runs longer, also inside one regex match."""

    def stop(_signal: int, _frame: FrameType | None) -> None:
        raise AssertionError(f"still running after {seconds} s")

    before = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


class NameCase(unittest.TestCase):
    """Compare one refused makefile text with its accepted neighbour."""

    def refused(self, files: Mapping[str, str], where: str) -> None:
        """Require one finding for fate-t that names the file and line."""
        found = check(files)
        self.assertEqual(len(found), 1, found)
        self.assertIn(f"{where} ", found[0])


class TargetNameTest(NameCase):
    """Follow variable targets whose list variable has a computed name."""

    def test_conditional_list_as_target(self) -> None:
        """FATE_X-$(CONFIG_Y) fills FATE_X-yes, directly or through a second list."""
        fill = "FATE_X-$(CONFIG_A) += fate-t\n"
        self.refused({MAK: f"{fill}$(FATE_X-yes): CMD = true\n{CMD_RUN}"}, f"{MAK}:2")
        self.refused(
            {MAK: f"{fill}FATE_X = $(FATE_X-yes)\n$(FATE_X): CMD = true\n{CMD_RUN}"}, f"{MAK}:3"
        )
        nested = "FATE_X-$(call ALLYES, A $(if $(filter yes,$(B)),C,D)_E) += fate-t\n"
        self.refused({MAK: f"{nested}$(FATE_X-yes): CMD = true\n{CMD_RUN}"}, f"{MAK}:2")

    def test_other_conditional_list_is_accepted(self) -> None:
        """A list of another name, or one that names other tests, does not concern fate-t."""
        for source in (
            "FATE_Y-$(CONFIG_A) += fate-t\n$(FATE_X-yes): CMD = true\n",
            "FATE_X-$(CONFIG_A) += fate-u\n$(FATE_X-yes): CMD = true\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(check({MAK: source + CMD_RUN}), [])

    def test_nested_target_reference(self) -> None:
        """A target whose reference nests another one is always refused."""
        for target in ("$(addprefix fate-,$(L))", "$(FATE_$(X)-yes)", "${FATE_${X}}"):
            with self.subTest(target=target):
                self.refused({MAK: f"{target}: CMD = true\n{CMD_RUN}"}, f"{MAK}:1")


class DefineValueTest(NameCase):
    """Read the body of a define block as the value of the variable it names."""

    def test_define_body_names_the_target(self) -> None:
        """An append or an override through a define-valued list is refused."""
        for header in ("define FATE_T", "override define FATE_T =", "define FATE_$(X)"):
            for operator in ("+=", "="):
                with self.subTest(header=header, operator=operator):
                    source = f"{header}\nfate-t\nendef\n$(FATE_T): CMD {operator} ; true\n"
                    self.refused({MAK: CMD_RUN + source}, f"{MAK}:5")

    def test_define_body_in_a_nested_or_linked_block(self) -> None:
        """An inner define and a list that the body reads are followed as well."""
        inner = "define OUTER\ndefine FATE_T\nfate-t\nendef\nendef\n$(FATE_T): CMD = true\n"
        self.refused({MAK: CMD_RUN + inner}, f"{MAK}:7")
        linked = "define FATE_T\n$(LIST)\nendef\nLIST = fate-t\n$(FATE_T): CMD = true\n"
        self.refused({MAK: CMD_RUN + linked}, f"{MAK}:6")

    def test_define_ends_only_where_make_ends_it(self) -> None:
        """A longer word, an indented endef and a # line belong to the body."""
        for line in ("endef-x", "endef.x", "\tendef", "endef#x", "# x", "x # y"):
            with self.subTest(line=line):
                body = f"define FATE_T\n{line}\nfate-t\nendef\n"
                self.refused({MAK: f"{CMD_RUN}{body}$(FATE_T): CMD = true\n"}, f"{MAK}:6")
        body = "define FATE_T\n# fate-t\nendef\n"
        self.refused({MAK: f"{CMD_RUN}{body}$(FATE_T): CMD = true\n"}, f"{MAK}:5")

    def test_lone_backslash_before_a_body_word(self) -> None:
        """A line that holds only a backslash does not hide the define or endef after it."""
        for word in ("endef", "\tendef"):
            with self.subTest(word=word):
                body = f"define FATE_U\nx\n\\\n{word}\noverride define FATE_T\nfate-t\nendef\n"
                self.refused({MAK: f"{CMD_RUN}{body}$(FATE_T): CMD = true\n"}, f"{MAK}:9")
        body = "define FATE_T\n\\\ndefine X\nendef\nfate-t\nendef\nLIST = $(strip $(FATE_T))\n"
        self.refused({MAK: f"{CMD_RUN}{body}$(LIST): CMD = true\n"}, f"{MAK}:9")

    def test_line_that_opens_no_block_hides_no_later_define(self) -> None:
        """An assignment or a recipe line that starts with define leaves the next block known."""
        for line in ("define-x = 1", "define = 1", "y:\n\tdefine-h x", "y:\n\tdefine x"):
            with self.subTest(line=line):
                body = f"{line}\noverride define FATE_T\nfate-t\nendef\n"
                self.refused(
                    {MAK: f"{CMD_RUN}{body}$(FATE_T): CMD = true\n"},
                    f"{MAK}:{6 + line.count(chr(10))}",
                )

    def test_inner_word_that_opens_no_block_hides_no_later_define(self) -> None:
        """An indented, longer or modified define in a body needs no endef of its own."""
        for line in ("\tdefine X", "define-x", "override define X"):
            with self.subTest(line=line):
                later = "override define FATE_T\nendef-x\nfate-t\nendef\n"
                body = f"define FATE_U\n{line}\nendef # end\n{later}"
                self.refused({MAK: f"{CMD_RUN}{body}$(FATE_T): CMD = true\n"}, f"{MAK}:9")

    def test_blocks_are_read_as_make_reads_them(self) -> None:
        """A longer endef word in the body keeps the block open whatever came before it."""
        tail = "endef-x\nfate-t\nendef\n"
        for source in (
            f"define = 1\noverride define FATE_T\n{tail}",
            f"define-x = 1\noverride define FATE_T\n{tail}",
            f"y:\n\tdefine x\noverride define FATE_T\n{tail}",
            f"define FATE_U\n\\\nendef\noverride define FATE_T\n{tail}",
            f"define FATE_U\noverride define X\nendef\n\tdefine FATE_T\n{tail}",
            f"define FATE_T\ndefine X\nendef\n{tail}",
            "\tdefine FATE_T\nendef#c\nfate-t\nendef\n",
            "y:\n\tdefine x\nz = 1\n\tdefine FATE_T\ndefine X\nendef\nfate-t\nendef\n",
        ):
            with self.subTest(source=source):
                self.assertTrue(check({MAK: f"{CMD_RUN}{source}$(FATE_T): CMD = true\n"}))

    def test_other_define_bodies_are_accepted(self) -> None:
        """A body of another variable, of other tests or after endef does not concern fate-t."""
        for source in (
            "define FATE_U\nfate-t\nendef\n",
            "define FATE_T\nfate-u\nendef\n",
            "define FATE_T\nfate-u\nendef\nfate-t: x\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(check({MAK: f"{CMD_RUN}{source}$(FATE_T): CMD = true\n"}), [])


class WildcardTest(unittest.TestCase):
    """Match a name with one wildcard per reference in bounded time."""

    def test_same_verdict_as_a_regex(self) -> None:
        """Every short pattern gives the verdict of the equal regex."""
        parts = ("", "a", "b", "ab")
        names = ["".join(n) for size in range(5) for n in itertools.product("ab", repeat=size)]
        for size in range(1, 5):
            for literals in itertools.product(parts, repeat=size):
                pattern = re.compile(".*".join(literals))
                for name in names:
                    if _fits(literals, name) != (pattern.fullmatch(name) is not None):
                        self.fail(f"{literals} on {name}")

    def test_many_references_finish(self) -> None:
        """Adjacent and separated references without a match end at once."""
        name = "a" * 40
        lines = f"{CMD_RUN}FATE_T = fate-u\n"
        for word in ("$(A)" * 24 + "X", "$(A)a" * 24 + "X"):
            with self.subTest(word=word[:12]), time_limit(5):
                self.assertEqual(check({MAK: f"{lines}{word} = y\n$(FATE_T): CMD = true\n"}), [])
                target = findings([name], {MAK: f"{word}: CMD = true\n"}, FUNCTIONS)
                self.assertEqual(target, [f"fate-{name}: empty reference and no CMD in tests/fate"])


class ProgramPathTest(unittest.TestCase):
    """Keep a test program path below its own directory."""

    def test_parent_directory_is_refused(self) -> None:
        """A path that leaves its directory can name ffprobe."""
        for path in ("tests/../ffprobe", "tests/x/../../ffprobe", "tests/..", "tools/a/.."):
            for prefix in ("", "$(TARGET_PATH)/"):
                with self.subTest(path=prefix + path):
                    self.assertFalse(accepted(f"run {prefix}{path} -i x", FUNCTIONS))

    def test_parent_directory_round_references_is_refused(self) -> None:
        """A reference that is empty on Linux does not hide the two dots."""
        for path in ("..$(EXESUF)", ".$(EXESUF).", ".${PROGSSUF}.", "$(EXESUF)..", "x/..${EXESUF}"):
            with self.subTest(path=path):
                self.assertFalse(accepted(f"run tests/{path}/ffprobe -i x", FUNCTIONS))
        self.assertTrue(accepted("run tests/x..$(EXESUF) -i x", FUNCTIONS))

    def test_dots_inside_a_name_are_accepted(self) -> None:
        """Two dots inside a longer name and a plain argument with .. stay accepted."""
        for command in (
            "run tests/a..b",
            "run tests/..x/y",
            "run tests/x.. -v",
            "run tests/x ../y",
        ):
            with self.subTest(command=command):
                self.assertTrue(accepted(command, FUNCTIONS))


class VariableNameTest(NameCase):
    """Refuse assignments whose computed name can be CMD or a harness variable."""

    def test_computed_cmd_name(self) -> None:
        """A whole, partial or nested reference in the assigned name can spell CMD."""
        for name in ("$(N)", "C$(E)MD", "$(A$(B))", "${N}"):
            with self.subTest(name=name):
                self.refused({MAK: f"{CMD_RUN}fate-t: {name} = true\n"}, f"{MAK}:2")

    def test_computed_name_that_cannot_match(self) -> None:
        """A name with other literal text, another target or escaped dollar is accepted."""
        for line in ("fate-t: $(N)_FLAGS = x", "fate-u: C$(E)D = x", "\tawk '$$2 != 0' x"):
            with self.subTest(line=line):
                self.assertEqual(check({MAK: f"{CMD_RUN}{line}\n"}), [])

    def test_computed_harness_name(self) -> None:
        """A computed name that can be EXESUF is refused in every makefile."""
        for line in ("EXE$(S) = ; true", "define EXE$(S)", "fate-u: EXE$(S) = ; true"):
            for name in (MAKEFILE, "tests/fate/b.mak"):
                with self.subTest(line=line, name=name):
                    self.refused({MAK: CMD_SUFFIX, name: f"{line}\n"}, f"{name}:1")


class HarnessValueTest(NameCase):
    """Accept only plain harness values in tests/Makefile."""

    def test_plain_values_are_accepted(self) -> None:
        """An empty value, a suffix and other harness references stay accepted."""
        for line in ("EXESUF =", "EXESUF := .exe", "FFMPEG=ffmpeg$(PROGSSUF)$(EXESUF)"):
            with self.subTest(line=line):
                self.assertEqual(check({MAK: CMD_SUFFIX, MAKEFILE: f"{line}\n"}), [])

    def test_other_values_are_refused(self) -> None:
        """Shell text, a foreign reference and a shell assignment are refused."""
        for line in ("EXESUF = ; true", "EXESUF = $(X)", "EXESUF != x"):
            with self.subTest(line=line):
                self.refused({MAK: CMD_SUFFIX, MAKEFILE: f"{line}\n"}, f"{MAKEFILE}:1")


class IncludedMakefileTest(unittest.TestCase):
    """Read the makefiles tests/Makefile includes from outside tests/fate."""

    def test_list_filled_in_the_api_makefile(self) -> None:
        """A target list that tests/api/Makefile fills concerns its test."""
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            run_git(root, "init", "-q")
            run_git(root, "config", "user.name", "t")
            run_git(root, "config", "user.email", "t@example.invalid")
            files = {
                MAK: f"{CMD_RUN}$(FATE_API): CMD = true\n",
                "tests/api/Makefile": "FATE_API += fate-t\n",
            }
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text, encoding="utf-8")
            run_git(root, "add", "-A", ".")
            run_git(root, "commit", "-qm", "base")
            base = run_git(root, "rev-parse", "HEAD")
            reference = root / "tests/ref/fate/t"
            reference.parent.mkdir(parents=True)
            reference.write_text("", encoding="utf-8")
            run_git(root, "add", "-A", ".")
            run_git(root, "commit", "-qm", "ref")
            step = upstream_lint._fate_refs(root, base, run_git(root, "rev-parse", "HEAD"))
        self.assertEqual(step.rc, 1, step.output)
        self.assertIn(f"{MAK}:2 sets CMD", step.output)
