# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Detect subclass __init__ methods that overwrite attributes set by a base __init__."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

from tests.helpers import python_sources

ROOT = Path(__file__).resolve().parent.parent


def find_overwritten_inherited_attributes(source: str, *, filename: str = "<unknown>") -> list[str]:
    """Return subclass __init__ attrs that overwrite base __init__ attrs."""
    tree = ast.parse(source, filename=filename)
    class_inits = _collect_class_inits(tree)
    return _find_overwrites(tree, class_inits)


def _collect_class_inits(tree: ast.Module) -> dict[str, set[str]]:
    """Map each class name to the self attributes its __init__ assigns."""
    result: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            attrs = _init_self_attrs(node)
            if attrs is not None:
                result[node.name] = attrs
    return result


def _find_overwrites(tree: ast.Module, class_inits: dict[str, set[str]]) -> list[str]:
    """Return sorted Class.attr entries for subclass __init__ overwrites of base attrs."""
    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        own_attrs = class_inits.get(node.name)
        if not own_attrs:
            continue
        for base in node.bases:
            if not isinstance(base, ast.Name):
                continue
            base_attrs = class_inits.get(base.id)
            if base_attrs is None:
                continue
            for attr in sorted(own_attrs & base_attrs):
                offenders.append(f"{node.name}.{attr}")
    return sorted(offenders)


def _init_self_attrs(cls: ast.ClassDef) -> set[str] | None:
    """Return the set of self attributes assigned in the class __init__, or None if absent."""
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name == "__init__":
            return _self_attrs_in_func(node)
    return None


def _self_attrs_in_func(func: ast.FunctionDef) -> set[str]:
    """Collect self attribute names from assignments in a function body."""
    attrs: set[str] = set()
    for stmt in ast.walk(func):
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if _is_self_attr(target):
                    attrs.add(target.attr)
        elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)) and _is_self_attr(stmt.target):
            attrs.add(stmt.target.attr)
    return attrs


def _is_self_attr(node: ast.expr) -> bool:
    """Return True if the node is a self.<attr> attribute access."""
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    )


class InheritedAttributeTest(unittest.TestCase):
    """Verify detection of __init__ attribute overwrites in same-module base classes."""

    def test_positive_subclass_overwrites_base_attr(self) -> None:
        """A subclass __init__ that reassigns a base __init__ attribute is reported."""
        source = (
            "class A:\n"
            "    def __init__(self):\n"
            "        self.x = 1\n"
            "class B(A):\n"
            "    def __init__(self):\n"
            "        super().__init__()\n"
            "        self.x = 2\n"
        )
        self.assertEqual(find_overwritten_inherited_attributes(source), ["B.x"])

    def test_positive_annotated_assignment_overwrites_base_attr(self) -> None:
        """A subclass __init__ using annotated assignment overwriting a base attr is reported."""
        source = (
            "class A:\n"
            "    def __init__(self):\n"
            "        self.x = 1\n"
            "class B(A):\n"
            "    def __init__(self):\n"
            "        super().__init__()\n"
            "        self.x: int = 2\n"
        )
        self.assertEqual(find_overwritten_inherited_attributes(source), ["B.x"])

    def test_positive_augmented_assignment_overwrites_base_attr(self) -> None:
        """A subclass __init__ using augmented assignment overwriting a base attr is reported."""
        source = (
            "class A:\n"
            "    def __init__(self):\n"
            "        self.x = 1\n"
            "class B(A):\n"
            "    def __init__(self):\n"
            "        super().__init__()\n"
            "        self.x += 1\n"
        )
        self.assertEqual(find_overwritten_inherited_attributes(source), ["B.x"])

    def test_negative_non_self_attribute_not_reported(self) -> None:
        """An attribute set on a non-self receiver in a subclass __init__ is not reported."""
        source = (
            "class A:\n"
            "    def __init__(self):\n"
            "        self.x = 1\n"
            "class B(A):\n"
            "    def __init__(self):\n"
            "        super().__init__()\n"
            "        other = object()\n"
            "        other.x = 2\n"
        )
        self.assertEqual(find_overwritten_inherited_attributes(source), [])

    def test_negative_subclass_sets_different_attr(self) -> None:
        """A subclass __init__ that sets only a new attribute is not reported."""
        source = (
            "class A:\n"
            "    def __init__(self):\n"
            "        self.x = 1\n"
            "class B(A):\n"
            "    def __init__(self):\n"
            "        super().__init__()\n"
            "        self.y = 2\n"
        )
        self.assertEqual(find_overwritten_inherited_attributes(source), [])

    def test_negative_base_not_in_module(self) -> None:
        """A base class not defined in the module is skipped."""
        source = (
            "import io\n"
            "class B(io.BytesIO):\n"
            "    def __init__(self):\n"
            "        super().__init__()\n"
            "        self.x = 1\n"
        )
        self.assertEqual(find_overwritten_inherited_attributes(source), [])

    def test_boundary_attr_set_outside_init(self) -> None:
        """An attribute set in a subclass method other than __init__ is not reported."""
        source = (
            "class A:\n"
            "    def __init__(self):\n"
            "        self.x = 1\n"
            "class B(A):\n"
            "    def __init__(self):\n"
            "        super().__init__()\n"
            "    def set_x(self):\n"
            "        self.x = 2\n"
        )
        self.assertEqual(find_overwritten_inherited_attributes(source), [])

    def test_syntax_error_names_scanned_file(self) -> None:
        """A syntax error identifies the repository file being scanned."""
        with self.assertRaises(SyntaxError) as caught:
            find_overwritten_inherited_attributes("if:\n", filename="planted.py")
        self.assertEqual(caught.exception.filename, "planted.py")

    def test_repository_has_no_overwritten_inherited_attributes(self) -> None:
        """Tracked Python sources have no __init__ attribute overwrites from same-module bases."""
        offenders: list[str] = []
        for path in python_sources(ROOT):
            relative = path.relative_to(ROOT)
            source = path.read_text(encoding="utf-8")
            offenders.extend(
                f"{relative}:{entry}"
                for entry in find_overwritten_inherited_attributes(source, filename=str(relative))
            )
        self.assertEqual(
            offenders, [], "overwritten inherited attributes:\n" + "\n".join(offenders)
        )


if __name__ == "__main__":
    unittest.main()
