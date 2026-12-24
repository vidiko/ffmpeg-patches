# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Check that the empty FATE reference reader follows names built from make references."""

from __future__ import annotations

import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path

from scripts import upstream_lint
from scripts.upstream_lint_fate_refs import findings
from tests.helpers import run_git

MAK = "tests/fate/a.mak"
MAKEFILE = "tests/Makefile"
CMD_RUN = "fate-t: CMD = run tests/x\n"
CMD_SUFFIX = "fate-t: CMD = run tests/x$(EXESUF)\n"
FUNCTIONS = frozenset({"run"})


def check(files: Mapping[str, str]) -> list[str]:
    """Return the findings for the empty reference fate-t."""
    return findings(["t"], files, FUNCTIONS)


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
