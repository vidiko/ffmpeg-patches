# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Keep the main guard the last top-level statement of every test module."""

from __future__ import annotations

import unittest
from pathlib import Path

from tests.helpers import python_sources
from tests.test_unittest_shape import statements_after_main_guard

ROOT = Path(__file__).resolve().parent.parent


def lines_after_main_guard(source: str, *, filename: str = "<unknown>") -> list[int]:
    """Return line numbers of top-level statements after the last main guard; the guard
    matcher is the one of test_unittest_shape, so both checks accept the same guards."""

    return statements_after_main_guard(source, filename=filename)


class MainGuardLastTest(unittest.TestCase):
    def test_guard_last_gives_empty_list(self) -> None:
        """A module that ends with its guard has no later statement."""

        source = "import unittest\n\nif __name__ == '__main__':\n    unittest.main()\n"
        self.assertEqual(lines_after_main_guard(source), [])

    def test_def_after_guard_gives_def_line(self) -> None:
        """A function defined after the guard is reported by its line."""

        source = "if __name__ == '__main__':\n    pass\n\n\ndef late():\n    pass\n"
        self.assertEqual(lines_after_main_guard(source), [5])

    def test_assignment_after_guard_gives_line(self) -> None:
        """An assignment after the guard is reported by its line."""

        source = "if __name__ == '__main__':\n    pass\nVALUE = 1\n"
        self.assertEqual(lines_after_main_guard(source), [3])

    def test_no_guard_gives_empty_list(self) -> None:
        """A module without a guard has nothing to report."""

        self.assertEqual(lines_after_main_guard("VALUE = 1\n\n\ndef f():\n    pass\n"), [])

    def test_last_of_two_guards_decides(self) -> None:
        """Only statements after the last of two guards count."""

        source = (
            "if __name__ == '__main__':\n    pass\n\n\n"
            "def between():\n    pass\n\n\n"
            "if __name__ == '__main__':\n    pass\n"
        )
        self.assertEqual(lines_after_main_guard(source), [])

    def test_reversed_final_guard_is_recognized(self) -> None:
        """A final reversed guard after a standard one ends the module; later code still counts."""

        source = "if __name__ == '__main__':\n    pass\nif '__main__' == __name__:\n    pass\n"
        self.assertEqual(lines_after_main_guard(source), [])
        self.assertEqual(lines_after_main_guard(source + "VALUE = 1\n"), [5])

    def test_syntax_error_names_file(self) -> None:
        """A syntax error identifies the file being scanned."""

        with self.assertRaises(SyntaxError) as caught:
            lines_after_main_guard("if:\n", filename="planted_test.py")
        self.assertEqual(caught.exception.filename, "planted_test.py")

    def test_repository_test_modules_end_with_guard(self) -> None:
        """No tracked test module has a statement after its main guard."""

        offenders = []
        for path in python_sources(ROOT):
            relative = path.relative_to(ROOT)
            if relative.parent.as_posix() != "tests" or not relative.name.startswith("test_"):
                continue
            source = path.read_text(encoding="utf-8")
            lines = lines_after_main_guard(source, filename=str(relative))
            if lines:
                offenders.append(f"{relative}: lines {lines}")
        self.assertEqual(offenders, [], "statements after main guard:\n" + "\n".join(offenders))


if __name__ == "__main__":
    unittest.main()
