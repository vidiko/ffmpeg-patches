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
            ("[]", "global pool\n    pool += [Parser()]"),
        ):
            with self.subTest(initial=initial, body=body):
                cache = f"pool = {initial}\ndef get(key):\n    obj = Parser()\n    {body}\n"
                self._check(COUNTER + cache, (5, "_used"))

    def test_filled_constructor_is_no_container(self) -> None:
        """Only an empty constructor call names a module container."""
        for initial in ("dict(seed)", "dict(a=1)", "list(*seed)", "dict(**seed)", "deque()"):
            with self.subTest(initial=initial):
                cache = f"pool = {initial}\ndef get(key):\n    pool[key] = Parser()\n"
                self._check(COUNTER + cache)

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

    def test_bare_annotation(self) -> None:
        """An annotation without a value does not change the attribute."""
        self._check("class Parser:\n    def use(self):\n        self.x: int\n" + CACHE)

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

    def test_zero_size_cache(self) -> None:
        """A zero-size lru_cache keeps nothing, so its return value is not cached."""
        for call in ("lru_cache(maxsize=0)", "lru_cache(0)"):
            with self.subTest(call=call):
                factory = f"import functools\n@functools.{call}\ndef parser():\n"
                self._check(COUNTER + factory + "    return Parser()\n")

    def test_other_cache_sizes(self) -> None:
        """Every other lru_cache argument still caches."""
        for call in ("lru_cache(maxsize=1)", "lru_cache(1)", "lru_cache(maxsize=None)"):
            with self.subTest(call=call):
                factory = f"import functools\n@functools.{call}\ndef parser():\n"
                self._check(COUNTER + factory + "    return Parser()\n", (5, "_used"))

    def test_comprehension_target_is_not_a_function_local(self) -> None:
        """A comprehension variable does not hide the module cache from the function."""
        for comprehension in (
            "[pool for pool in range(1)]",
            "{pool for pool in range(1)}",
            "{pool: 1 for pool in range(1)}",
            "list(pool for pool in range(1))",
        ):
            with self.subTest(comprehension=comprehension):
                body = f"def get():\n    x = {comprehension}\n    pool.append(Parser())\n"
                self._check(COUNTER + "pool = []\n" + body, (5, "_used"))

    def test_comprehension_bindings_that_shadow(self) -> None:
        """A walrus binds in the function, and a comprehension variable hides its own uses."""
        for body in (
            "[(pool := []) for _ in range(1)]\n    pool.append(Parser())",
            "[pool.append(Parser()) for pool in ([],)]",
        ):
            with self.subTest(body=body):
                self._check(COUNTER + f"pool = []\ndef get():\n    {body}\n")

    def test_reset_changes_are_mutations(self) -> None:
        """A called reset that changes state without clearing it retains that state."""
        for statement, attr in (
            ("self._used += 1", "_used"),
            ("self.items.append(1)", "items"),
            ("self.items[0] = 1", "items"),
            ("del self.items[0]", "items"),
            ("del self._used", "_used"),
        ):
            with self.subTest(statement=statement):
                source = f"class Parser:\n    def reset(self):\n        {statement}\n"
                self._check(source + CACHE + "parser().reset()\n", (3, attr))

    def test_internal_reset_is_an_ordinary_method(self) -> None:
        """A reset called only inside the class can itself accumulate state."""
        source = """\
class Parser:
    def use(self):
        self.reset()
    def reset(self):
        self._used += 1
"""
        self._check(source + CACHE, (5, "_used"))

    def test_ineffective_clears(self) -> None:
        """Guarded, looped, self-reading and unreachable statements do not clear."""
        for body in (
            "if x:\n            self._used = 0",
            "for _ in x:\n            self._used = 0",
            "while x:\n            self._used = 0",
            "self._used = self._used",
            "self._used: int = max(self._used, 0)",
            "return\n        self._used = 0",
            "if x:\n            return\n        self._used = 0",
            "raise ValueError\n        self._used = 0",
            "with x:\n            return\n        self._used = 0",
            "try:\n            return\n        finally:\n            x()\n        self._used = 0",
            "try:\n            self._used = 0\n        finally:\n            x()",
        ):
            with self.subTest(body=body):
                reset = f"    def reset(self, x=()):\n        {body}\n"
                self._check(COUNTER + reset + CACHE + "parser().reset()\n", (5, "_used"))
        source = "        self.q.append(n)\n    def reset(self, x):\n        self._used = 0\n"
        guarded = "        if x:\n            self.q.clear()\n"
        self._check(COUNTER + source + guarded + CACHE + "parser().reset(1)\n", (6, "q"))

    def test_effective_clears(self) -> None:
        """Unconditional replacements and clear calls cover the state."""
        for body in (
            "self._used = 0",
            "self._used: int = 0",
            "self._used = self._zero()",
            "self._used.clear()",
            "self._used = 0\n        return",
            "with self.lock:\n            self._used = 0",
            "try:\n            return\n        finally:\n            self._used = 0",
            "try: x()\n        except* E: x()\n        finally: self._used = 0",
            "def zero(): return 0\n        self._used = zero()",
        ):
            with self.subTest(body=body):
                reset = f"    def reset(self):\n        {body}\n"
                self._check(COUNTER + reset + CACHE + "parser().reset()\n")

    def test_reset_on_another_receiver(self) -> None:
        """A reset counts only when its receiver is shown to be the cached instance."""
        other = "class Other:\n    def reset_budget(self): pass\n"
        for use in (
            "Other().reset_budget()",
            "item = Other()\nitem.reset_budget()",
            "Parser().reset_budget()",
            "def use(item):\n    item.reset_budget()",
            "item = parser()\ndef use(item):\n    item.reset_budget()",
            "def use():\n    item = parser()\ndef other(item):\n    item.reset_budget()",
            "def use(parser):\n    parser().reset_budget()",
        ):
            with self.subTest(use=use):
                self._check(COUNTER + RESET + other + CACHE + use + "\n", (5, "_used"))

    def test_reset_on_the_cached_instance(self) -> None:
        """Factory results count directly or through a name bound to them."""
        for use in (
            "item = parser()\nitem.reset_budget()",
            "item: Parser = parser()\ndef use():\n    item.reset_budget()",
            "def use():\n    item = parser()\n    item.reset_budget()",
            "def use():\n    if (item := parser()):\n        item.reset_budget()",
            "def use(x):\n    item = None\n    item = parser()\n    item.reset_budget()",
        ):
            with self.subTest(use=use):
                self._check(COUNTER + RESET + CACHE + use + "\n")

    def test_reset_in_a_lambda_or_header(self) -> None:
        """Lambda bodies, defaults and decorators are read in the scope that runs them."""
        for use in (
            "hook(lambda: parser().reset_budget())",
            "item = parser()\nhooks = [lambda: item.reset_budget()]",
            "def use(x=parser().reset_budget()): pass",
            "def use(*, y, x=parser().reset_budget()): pass",
            "hook(lambda x=parser().reset_budget(): x)",
            "@hook(parser().reset_budget())\ndef use(): pass",
            "class Use(hook(parser().reset_budget())): pass",
        ):
            with self.subTest(use=use):
                self._check(COUNTER + RESET + CACHE + use + "\n")
        use = "item = parser()\nhook(lambda item: item.reset_budget())\n"
        self._check(COUNTER + RESET + CACHE + use, (5, "_used"))

    def test_reset_receiver_scopes(self) -> None:
        """Methods and closures see an instance name; a class body name stays in the class."""
        for use in (
            "class User:\n    def run(self):\n        parser().reset_budget()",
            "def use():\n    item = parser()\n    def inner():\n        item.reset_budget()",
        ):
            with self.subTest(use=use):
                self._check(COUNTER + RESET + CACHE + use + "\n")
        use = "class User:\n    item = parser()\n    def run(self):\n        item.reset_budget()\n"
        self._check(COUNTER + RESET + CACHE + use, (5, "_used"))

    def test_reset_through_a_global_name(self) -> None:
        """A name that a function assigns through global holds the instance everywhere."""
        start = "cur = None\ndef start():\n    global cur\n    cur = parser()\n"
        for use in (
            "def use():\n    cur.reset_budget()\n",
            "def use():\n    global cur\n    cur.reset_budget()\n    cur = None\n",
        ):
            with self.subTest(use=use):
                self._check(COUNTER + RESET + CACHE + start + use)
        for change in (
            ("    global cur\n", ""),
            ("cur = parser", "parser = str\n    cur = parser"),
        ):
            with self.subTest(change=change):
                source = COUNTER + RESET + CACHE + start.replace(*change)
                self._check(source + "def use():\n    cur.reset_budget()\n", (5, "_used"))
        local = start + "    item = parser()\ndef use():\n    item.reset_budget()\n"
        self._check(COUNTER + RESET + CACHE + local, (5, "_used"))

    def test_reset_on_an_awaited_factory(self) -> None:
        """Awaiting an async factory gives the instance it stores."""
        source = "pool = []\nasync def get():\n    pool.append(Parser())\n    return pool[0]\n"
        source += "async def use():\n    item = await get()\n    item.reset_budget()\n"
        self._check(COUNTER + RESET + source)
        self._check(COUNTER + RESET + source.replace("await get()", "await other()"), (5, "_used"))

    def test_name_from_two_factories(self) -> None:
        """A name assigned from two factories resets the class of each."""
        second = (COUNTER + RESET + CACHE).replace("Parser", "Other").replace("parser", "other")
        use = "def use(flag):\n    if flag:\n        item = parser()\n    else:\n"
        use += "        item = other()\n    item.reset_budget()\n"
        self._check(COUNTER + RESET + CACHE + second + use)

    def test_unpacked_clears(self) -> None:
        """Unpacking clears each target unless the value reads that attribute."""
        source = "class Parser:\n    def parse(self):\n        self.a += 1\n        self.b += 1\n"
        use = CACHE + "def use():\n    parser().reset()\n"
        for clear, findings in (
            ("self.a, self.b = 0, 0", ()),
            ("[self.a, *self.b] = 0, 0", ()),
            ("self.a, self.b = self.b, self.a", ((3, "a"), (4, "b"))),
            ("self.a, self.b.x = 0, 0", ((4, "b"),)),
        ):
            with self.subTest(clear=clear):
                reset = f"    def reset(self):\n        {clear}\n"
                self._check(source + reset + use, *findings)

    def test_constructor_reset_is_not_a_change(self) -> None:
        """A reset that only the constructor calls runs once per instance."""
        source = "class Parser:\n    def __init__(self):\n        self.reset()\n"
        self._check(source + "    def reset(self):\n        self._used = 0\n" + CACHE)

    def test_first_iterable_reads_the_enclosing_scope(self) -> None:
        """The first iterable of a comprehension still names the module cache."""
        body = "def get():\n    return [pool for pool in (pool.append(Parser()),)]\n"
        self._check(COUNTER + "pool = []\n" + body, (5, "_used"))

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
