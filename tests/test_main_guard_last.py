# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Keep the main guard the last top-level statement of every test module."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

from tests.helpers import python_sources

ROOT = Path(__file__).resolve().parent.parent


def is_main_guard(node: ast.stmt) -> bool:
    """Return whether a statement is an if-name-equals-main block."""

    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


def lines_after_main_guard(source: str, *, filename: str = "<unknown>") -> list[int]:
    """Return line numbers of top-level statements after the last main guard."""

    tree = ast.parse(source, filename=filename)
    guards = [index for index, node in enumerate(tree.body) if is_main_guard(node)]
    if not guards:
        return []
    return [node.lineno for node in tree.body[guards[-1] + 1 :]]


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
