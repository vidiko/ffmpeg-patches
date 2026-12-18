# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Exercise cached state detection on isolated Python modules."""

from __future__ import annotations

import io
import subprocess  # nosec B404 - simulate a failed Git query without starting a process.
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import lint_cached_state as lint

ROOT = Path(__file__).resolve().parent.parent
COUNTER = """\
class Parser:
    def __init__(self):
        self._used = 0
    def parse(self, n):
        self._used += n
"""
RESET = """\
    def reset_budget(self):
        self._used = 0
"""
CACHE = """\
_parsers: list[Parser] = []
def parser():
    obj = Parser()
    _parsers.append(obj)
    return obj
"""


def _run(*paths: Path) -> tuple[int, str, str]:
    """Capture the command's status and both output streams."""
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        status = lint.main([str(path) for path in paths])
    return status, stdout.getvalue(), stderr.getvalue()


def _message(path: Path, line: int = 5, name: str = "_used") -> str:
    """Build the expected diagnostic for one retained attribute."""
    return (
        f"{path}:{line}: cached Parser keeps self.{name} between calls; "
        "clear it in a reset method and call that at the start of each use\n"
    )


class CachedStateTest(unittest.TestCase):
    """Check cache discovery, per-attribute reset coverage and command failures."""

    def setUp(self) -> None:
        """Keep each fixture in its own temporary directory."""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "fixture.py"

    def _check(self, source: str, *changes: tuple[int, str]) -> None:
        """Assert the complete output and status for a single source file."""
        self.path.write_text(source, encoding="utf-8")
        expected = "".join(_message(self.path, line, attr) for line, attr in changes)
        self.assertEqual(_run(self.path), (int(bool(changes)), expected, ""))

    def test_planted_counter(self) -> None:
        """A module list retains the counter between independent inspections."""
        self._check(COUNTER + CACHE, (5, "_used"))

    def test_unused_reset(self) -> None:
        """An unused reset or a call inside the class does not protect a counter."""
        for extra in ("", "    def helper(self): self.reset_budget()\n", "obj.reset_budget\n"):
            with self.subTest(extra=extra):
                self._check(COUNTER + RESET + extra + CACHE, (5, "_used"))

    def test_called_reset(self) -> None:
        """An external call to the clearing method covers the counter."""
        self._check(COUNTER + RESET + CACHE + "parser().reset_budget()\n")

    def test_planted_bounded_map(self) -> None:
        """Evicting an entry does not clear pending refusals between calls."""
        source = """\
class Parser:
    def __init__(self):
        self._pending = {}
    def remember(self, id, x):
        if len(self._pending) >= 64:
            self._pending.pop(next(iter(self._pending)))
        self._pending[id] = x
"""
        self._check(source + CACHE, (6, "_pending"))

    def test_partial_reset(self) -> None:
        """Match a called reset only to the attributes it clears."""
        source = """\
        self.queue.append(n)
    def reset(self):
        self.queue.clear()
        self._used += 1
"""
        self._check(COUNTER + source + RESET + CACHE + "parser().reset()\n", (5, "_used"))

    def test_reset_requires_whole_replacement(self) -> None:
        """Item assignment and deletion leave state, while annotated replacement clears it."""
        for statement in ("self.items[0] = 0", "del self.items[0]", "self.items.pop()"):
            with self.subTest(statement=statement):
                source = f"""\
        self.items[n] = 1
    def reset(self):
        self._used: int = 0
        {statement}
"""
                self._check(COUNTER + source + CACHE + "parser().reset()\n", (6, "items"))

    def test_decorators(self) -> None:
        """Find direct and name-bound returns with each functools cache form."""
        for decorator in (
            "import functools\n@functools.cache",
            "import functools\n@functools.lru_cache(maxsize=1)",
            "from functools import cache\n@cache",
            "from functools import lru_cache as memo\n@memo",
            "import functools as ft\n@ft.lru_cache()",
        ):
            for body in ("return Parser()", "obj: Parser = Parser()\n    return obj"):
                with self.subTest(decorator=decorator, body=body):
                    self._check(f"{COUNTER}{decorator}\ndef parser():\n    {body}\n", (5, "_used"))

    def test_global_storage(self) -> None:
        """Find instances stored in module containers and global singletons."""
        for initial, body in (
            ("{}", "pool[key] = Parser()"),
            ("dict()", "pool.setdefault(key, obj)"),
            ("list()", "pool.append(Parser())"),
            ("set()", "pool.add(obj)"),
            ("{None}", "pool.add(Parser())"),
            ("None", "global pool\n    pool = obj"),
        ):
            with self.subTest(initial=initial, body=body):
                cache = f"pool = {initial}\ndef get(key):\n    obj = Parser()\n    {body}\n"
                self._check(COUNTER + cache, (5, "_used"))

    def test_direct_mutations(self) -> None:
        """Recognize assignments, deletes and every supported mutating method."""
        methods = (
            "append add extend insert update setdefault pop popitem popleft appendleft "
            "remove discard clear sort reverse"
        )
        changes = ["self.x = 2", "self.x: int = 2", "del self.x", "self.x[n] = 1", "del self.x[n]"]
        changes.extend(f"self.x.{method}()" for method in methods.split())
        for change in changes:
            with self.subTest(change=change):
                source = f"class Parser:\n    def use(self, n):\n        {change}\n"
                self._check(source + CACHE, (3, "x"))

    def test_no_cache(self) -> None:
        """Ignore ordinary factories, nested returns, unrelated decorators and tuple results."""
        for factory in (
            "def get(): return Parser()",
            "@cache\ndef get(): return Parser()",
            "import functools\n@functools.cache\ndef get(): return (Parser(),)",
            "import functools\n@functools.cache\ndef get():\n    def inner(): return Parser()",
        ):
            with self.subTest(factory=factory):
                self._check(COUNTER + factory)

    def test_shadowed_container(self) -> None:
        """Ignore writes to local variables and parameters named like a module cache."""
        for function in (
            "def get():\n    pool = []\n    pool.append(Parser())",
            "def get(pool): pool.append(Parser())",
            "def get(*, pool): pool.append(Parser())",
        ):
            with self.subTest(function=function):
                self._check(COUNTER + "pool = []\n" + function)

    def test_initialization_and_unsupported_forms(self) -> None:
        """Ignore initialization, inherited methods, nested receivers and imported classes."""
        self._check("class Parser:\n    def __init__(self): self.x = []\n" + CACHE)
        self._check("from somewhere import Parser\n" + CACHE)
        self._check(COUNTER + "class Child(Parser): pass\n" + CACHE.replace("Parser", "Child"))
        source = """\
class Parser:
    def __post_init__(self):
        self.x = {}
    def use(self):
        self.x[0].append(1)
        self.x[0][0] = 2
        self.x.get(0)
"""
        self._check(source + CACHE)

    def test_subclass_fields(self) -> None:
        """Check child-owned state without attributing inherited fields to the child."""
        source = """\
class Base:
    def __init__(self):
        self.pending = {}
class Parser(Base):
    def __init__(self):
        super().__init__()
        self._used = 0
    def parse(self):
        self.pending.clear()
        self._used += 1
"""
        self._check(source + CACHE, (10, "_used"))

    def test_sorted_unique_findings(self) -> None:
        """Order independent files and same-line changes, reporting each only once."""
        other = self.root / "another.py"
        other.write_text(COUNTER + RESET + CACHE, encoding="utf-8")
        self.path.write_text(
            COUNTER + "        self.z = self.a = 2\n" + RESET + CACHE + "parser().reset_budget()\n",
            encoding="utf-8",
        )
        expected = _message(other) + _message(self.path, 6, "a") + _message(self.path, 6, "z")
        self.assertEqual(_run(self.path, other, other), (1, expected, ""))

    def test_empty_file(self) -> None:
        """An empty module has no findings."""
        self._check("")

    def test_input_errors(self) -> None:
        """Syntax, decoding and missing-file errors discard all earlier findings."""
        self.path.write_text(COUNTER + CACHE, encoding="utf-8")
        for name, data in (("x.py", b"if:"), ("y.py", b"\xff"), ("z.py", None)):
            with self.subTest(name=name):
                other = self.root / name
                if data is not None:
                    other.write_bytes(data)
                status, output, error = _run(self.path, other)
                self.assertEqual((status, output), (2, ""))
                self.assertTrue(error.startswith("lint-cached-state: "), error)

    def test_git_failure(self) -> None:
        """Fail closed when Git cannot enumerate sources."""
        failure = subprocess.CalledProcessError(128, ["git", "ls-files"])
        with patch.object(lint, "python_paths", side_effect=failure):
            status, output, error = _run()
        self.assertEqual((status, output), (2, ""))
        self.assertIn("lint-cached-state: ", error)
        self.assertIn("git", error)

    def test_discovery_skips_absent_paths(self) -> None:
        """Inspect present Python files even if Git lists a sparse checkout entry."""
        self.path.write_text(COUNTER + CACHE, encoding="utf-8")
        paths = [str(self.root / "absent.py"), str(self.path)]
        with patch.object(lint, "python_paths", return_value=paths):
            self.assertEqual(_run(), (1, _message(self.path), ""))

    def test_repository(self) -> None:
        """Check the repository's scripts and tests without importing them."""
        paths = [path for folder in ("scripts", "tests") for path in (ROOT / folder).rglob("*.py")]
        self.assertEqual(_run(*paths), (0, "", ""))

    def test_make_lint(self) -> None:
        """Require both lint prerequisites and the cached-state recipe."""
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        lint_rule = next(line for line in makefile.splitlines() if line.startswith("lint:"))
        self.assertIn("lint-mutable-defaults", lint_rule.split())
        self.assertIn("lint-cached-state", lint_rule.split())
        self.assertIn(
            "lint-cached-state:\n\t@sh .config/lefthook/python.sh scripts/lint_cached_state.py\n",
            makefile,
        )


if __name__ == "__main__":
    unittest.main()
