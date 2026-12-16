# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Check eager Python imports in CI jobs without the development requirements."""

from __future__ import annotations

import ast
import shlex
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import yaml

ACTION_FILES = ("action.yml", "action.yaml")


class Entry(NamedTuple):
    workflow: str
    job: str
    path: Path


def _commands(run: str) -> Iterator[list[str]]:
    """Split literal shell commands, keeping quoted arguments and joined lines together."""
    for line in run.replace("\\\n", "").splitlines():
        if "python" not in line and "pip" not in line:
            continue
        lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|<>()")
        lexer.whitespace_split = True
        words = []
        for word in lexer:
            if word and all(char in lexer.punctuation_chars for char in word):
                if words:
                    yield words
                words = []
            else:
                words.append(word)
        if words:
            yield words


def _invocation(words: list[str]) -> list[str]:
    """Remove shell prefixes and Python interpreter flags."""
    args = iter(words)
    for word in args:
        if word == "timeout":
            next(args, None)
            continue
        if word in {"python", "python3"}:
            break
        if word in {"pip", "pip3"}:
            return ["-m", "pip", *args]
        if "=" not in word and word not in {"if", "then", "env", "sudo", "!", "exec"}:
            return []
    for arg in args:
        if arg in {"-m", "-c"} or not arg.startswith("-"):
            return [arg, *args]
        if arg in {"-W", "-X", "--check-hash-based-pycs"}:
            next(args, None)
    return []


def _installs_dev(args: list[str]) -> bool:
    """Recognize pip installs that read the development requirements."""
    if args[:3] != ["-m", "pip", "install"]:
        return False
    options = iter(args[3:])
    for arg in options:
        if arg in {"-r", "--requirement"}:
            path = next(options, "")
        elif arg.startswith(("-r", "--requirement=")):
            path = arg.removeprefix("-r").removeprefix("--requirement=")
        else:
            continue
        if Path(path).name == "requirements-dev.txt":
            return True
    return False


def _test_file(root: Path, selector: str) -> Path:
    """Find the longest module prefix before optional class and method names."""
    if selector.endswith(".py"):
        return Path(selector)
    parts = selector.split(".")
    if not all(part.isidentifier() for part in parts):
        raise ValueError(f"invalid unittest selector {selector!r}")
    for length in range(len(parts), 1, -1):
        path = Path(*parts[:length]).with_suffix(".py")
        if (root / path).is_file():
            return path
    return Path(*parts[:2]).with_suffix(".py")


def _paths(root: Path, args: list[str]) -> Iterator[Path]:
    """Map script paths and unittest selectors to repository files."""
    if args and args[0].endswith(".py"):
        yield Path(args[0].removeprefix("../"))
    if args[:2] != ["-m", "unittest"]:
        return
    selectors = iter(args[2:])
    for arg in selectors:
        if arg in {
            "-k",
            "-p",
            "--pattern",
            "-s",
            "--start-directory",
            "-t",
            "--top-level-directory",
            "--durations",
        }:
            next(selectors, None)
        elif not arg.startswith("-") and arg != "discover" and not arg.isdecimal():
            yield _test_file(root, arg)


def _local_actions(root: Path, steps: list[dict]) -> Iterator[Path]:
    """Resolve local action manifests relative to the checkout."""
    for step in steps:
        uses = step.get("uses", "")
        if not uses.startswith("./"):
            continue
        for name in ACTION_FILES:
            path = (root / uses / name).resolve()
            if not path.is_relative_to(root.resolve()):
                raise ValueError(f"action outside repository: {uses}")
            if path.is_file():
                yield path
                break
        else:
            raise ValueError(f"missing action: {uses}")


def _action_steps(path: Path) -> list[dict]:
    """Read the steps of a composite action without executing it."""
    try:
        with path.open(encoding="utf-8") as stream:
            runs = yaml.safe_load(stream)["runs"]
        steps = runs["steps"] if runs["using"] == "composite" else []
        if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
            raise TypeError("expected a list of steps")
        return steps
    except (OSError, yaml.YAMLError, KeyError, TypeError) as error:
        raise ValueError(f"cannot read action {path}: {error}") from error


def _job_steps(root: Path, steps: list[dict], action_count: int) -> Iterator[dict]:
    """Include steps from each reachable local action once per job."""
    yield from steps
    pending = set(_local_actions(root, steps))
    visited = set()
    for _ in range(action_count + len(steps)):
        if not pending:
            break
        path = pending.pop()
        visited.add(path)
        nested = _action_steps(path)
        yield from nested
        pending.update(set(_local_actions(root, nested)) - visited)
    if pending:
        raise ValueError(f"action traversal limit exceeded at {min(pending)}")


def entry_points(root: Path) -> list[Entry]:
    """List distinct entry files per job without a development install."""
    entries = set()
    action_count = sum(
        1
        for name in ACTION_FILES
        for path in (root / ".github/actions").rglob(name)
        if path.is_file()
    )
    for workflow in sorted((root / ".github/workflows").glob("*.yml")):
        with workflow.open(encoding="utf-8") as stream:
            document = yaml.safe_load(stream)
        for job, config in document["jobs"].items():
            try:
                calls = [
                    _invocation(words)
                    for step in _job_steps(root, config.get("steps", []), action_count)
                    for words in _commands(step.get("run", ""))
                ]
                if not any(_installs_dev(call) for call in calls):
                    for call in calls:
                        entries.update(Entry(workflow.name, job, p) for p in _paths(root, call))
            except ValueError as error:
                raise ValueError(f"{workflow}:{job}: {error}") from error
    return sorted(entries)


def _guards_import(handler: ast.ExceptHandler) -> bool:
    """Recognize explicitly caught import failures, including exception tuples."""
    caught = handler.type
    types = caught.elts if isinstance(caught, ast.Tuple) else [caught]
    return any(
        isinstance(kind, ast.Name) and kind.id in {"ImportError", "ModuleNotFoundError"}
        for kind in types
    )


def _children(node: ast.AST) -> Iterator[ast.AST]:
    """Visit runtime branches, including exception handlers and finally blocks."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return
    if isinstance(node, ast.If) and ast.unparse(node.test) in {
        "TYPE_CHECKING",
        "typing.TYPE_CHECKING",
    }:
        yield from node.orelse
    elif isinstance(node, (ast.Try, ast.TryStar)) and any(map(_guards_import, node.handlers)):
        yield from node.handlers
        yield from node.orelse
        yield from node.finalbody
    else:
        yield from ast.iter_child_nodes(node)


def _imports(path: Path) -> Iterator[tuple[int, str]]:
    """Read imports without loading any of the inspected modules."""
    tree = ast.parse(path.read_bytes(), filename=str(path))
    pending: list[ast.AST] = [tree]
    for _ in range(sum(1 for _ in ast.walk(tree))):
        if not pending:
            break
        node = pending.pop()
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = f"{path.parent.name}.{module}".rstrip(".")
            if module in {"scripts", "tests"}:
                for alias in node.names:
                    yield node.lineno, f"{module}.{alias.name}"
            else:
                yield node.lineno, module
        else:
            pending.extend(child for child in _children(node) if not isinstance(child, ast.expr))


def _resolve(name: str, entry: Path, sources: set[Path]) -> set[Path] | None:
    """Find a repository module and its package initializer, if present."""
    parts = name.split(".")
    if len(parts) == 1 and entry.parent == Path("scripts"):
        sibling = Path("scripts", name + ".py")
        if sibling in sources:
            return {sibling}
    module = Path(*parts)
    files = {module.with_suffix(".py"), module / "__init__.py"} & sources
    if not files and name not in {"scripts", "tests"}:
        return None
    return files | ({module.parent / "__init__.py"} & sources)


def import_findings(root: Path, entry: Entry) -> list[str]:
    """Follow repository imports once per entry and report unavailable dependencies."""
    prefix = f"{entry.workflow}:{entry.job} runs {entry.path.as_posix()}"
    if not (root / entry.path).resolve().is_relative_to(root.resolve()):
        return [f"{prefix}: entry outside repository"]
    if not (root / entry.path).is_file():
        return [f"{prefix}: entry file missing"]
    sources = {
        file.relative_to(root)
        for package in ("scripts", "tests")
        for file in (root / package).rglob("*.py")
        if not file.is_symlink()
    }
    sources.add(entry.path)
    pending = {entry.path}
    visited = set()
    findings = []
    for _ in range(len(sources)):
        if not pending:
            break
        file = pending.pop()
        visited.add(file)
        for line, name in _imports(root / file):
            if name.partition(".")[0] in sys.stdlib_module_names or name == "__future__":
                continue
            local = _resolve(name, entry.path, sources)
            if local is not None:
                pending.update(local - visited)
            else:
                findings.append(
                    f"{prefix}: {file.as_posix()}:{line} imports {name} at module level"
                )
    return sorted(findings)


class CIJobImportsTest(unittest.TestCase):
    command = "python3 -B -m unittest -v tests.test_x"

    def _scan(self, files: dict[str, str], *commands: str, uses: str = "") -> list[str]:
        """Check a workflow in a temporary checkout without executing its commands."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            if uses:
                steps = [{"uses": uses}]
            else:
                steps = [{"run": command} for command in commands or (self.command,)]
            workflow = yaml.safe_dump({"jobs": {"scan": {"steps": steps}}})
            for name, text in {".github/workflows/w.yml": workflow, **files}.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            return [msg for entry in entry_points(root) for msg in import_findings(root, entry)]

    def _scan_action(self, uses: str, **actions: list[dict[str, str]]) -> list[str]:
        """Create local composite actions and scan a job calling one action."""
        files = {"scripts/tool.py": "import yaml\n"}
        for name, steps in actions.items():
            files[f".github/actions/{name}/action.yaml"] = yaml.safe_dump(
                {"runs": {"using": "composite", "steps": steps}}
            )
        return self._scan(files, uses=uses)

    def test_action_import(self) -> None:
        """Report a module-level dependency in a script run by a local action."""
        findings = self._scan_action(
            "./.github/actions/prep", prep=[{"run": "python3 scripts/tool.py"}]
        )
        self.assertEqual(
            findings,
            ["w.yml:scan runs scripts/tool.py: scripts/tool.py:1 imports yaml at module level"],
        )

    def test_nested_action(self) -> None:
        """Attribute a nested action's script to its calling job."""
        findings = self._scan_action(
            "./.github/actions/outer",
            outer=[{"uses": "./.github/actions/inner"}],
            inner=[{"run": "python3 scripts/tool.py"}],
        )
        self.assertEqual(
            findings,
            ["w.yml:scan runs scripts/tool.py: scripts/tool.py:1 imports yaml at module level"],
        )

    def test_action_install(self) -> None:
        """Exempt a job when its action installs development requirements."""
        steps = [{"run": "pip install -r requirements-dev.txt"}, {"run": "python3 scripts/tool.py"}]
        self.assertEqual(self._scan_action("./.github/actions/prep", prep=steps), [])

    def test_remote_action(self) -> None:
        """Ignore actions outside the checkout."""
        for uses in ("actions/checkout@v4", "docker://alpine"):
            with self.subTest(uses=uses):
                self.assertEqual(self._scan_action(uses), [])

    def test_non_composite_action(self) -> None:
        """Ignore local actions that run without composite steps."""
        files = {".github/actions/js/action.yml": "runs: {using: node20, main: index.js}"}
        self.assertEqual(self._scan(files, uses="./.github/actions/js"), [])

    def test_action_cycle(self) -> None:
        """Finish a cycle while retaining commands from its actions."""
        findings = self._scan_action(
            "./.github/actions/a",
            a=[{"uses": "./.github/actions/b"}],
            b=[{"uses": "./.github/actions/a"}, {"run": "python3 scripts/tool.py"}],
        )
        self.assertEqual(
            findings,
            ["w.yml:scan runs scripts/tool.py: scripts/tool.py:1 imports yaml at module level"],
        )

    def test_missing_action(self) -> None:
        """Name the workflow, job and missing local action."""
        with self.assertRaisesRegex(ValueError, r"w\.yml:scan: .*\./\.github/actions/missing"):
            self._scan_action("./.github/actions/missing")

    def test_planted_import(self) -> None:
        """Reject a dependency available only on the workstation."""
        self.assertEqual(
            self._scan({"tests/test_x.py": "import yaml\n"}),
            ["w.yml:scan runs tests/test_x.py: tests/test_x.py:1 imports yaml at module level"],
        )

    def test_transitive_import(self) -> None:
        """Name the helper that introduces a dependency."""
        files = {
            "tests/test_x.py": "from scripts import helper",
            "scripts/helper.py": "import numpy",
        }
        self.assertEqual(
            self._scan(files),
            ["w.yml:scan runs tests/test_x.py: scripts/helper.py:1 imports numpy at module level"],
        )

    def test_script(self) -> None:
        """Resolve scripts from the checkout and from a child directory."""
        expected = "w.yml:scan runs scripts/tool.py: scripts/tool.py:1 imports yaml at module level"
        for command in ("python3 scripts/tool.py --flag", "cd sub && python3 ../scripts/tool.py"):
            with self.subTest(command=command):
                self.assertEqual(
                    self._scan({"scripts/tool.py": "import yaml"}, command),
                    [expected],
                )

    def test_dev_install(self) -> None:
        """Exclude jobs that install the development requirements."""
        install = "python3 -m pip install --require-hashes -r requirements-dev.txt"
        self.assertEqual(self._scan({"tests/test_x.py": "import yaml"}, install, self.command), [])

    def test_function_import(self) -> None:
        """Ignore lazy imports inside functions."""
        self.assertEqual(self._scan({"tests/test_x.py": "def load():\n    import yaml"}), [])

    def test_conditional_function_import(self) -> None:
        """Ignore imports in functions defined inside a runtime branch."""
        source = "if enabled:\n    def load():\n        import yaml"
        self.assertEqual(self._scan({"tests/test_x.py": source}), [])

    def test_class_body_import(self) -> None:
        """Report imports executed when the module defines a class."""
        self.assertEqual(
            self._scan({"tests/test_x.py": "class C:\n    import yaml\n"}),
            ["w.yml:scan runs tests/test_x.py: tests/test_x.py:2 imports yaml at module level"],
        )

    def test_method_import(self) -> None:
        """Ignore lazy imports inside methods."""
        source = "class C:\n    def load(self):\n        import yaml"
        self.assertEqual(self._scan({"tests/test_x.py": source}), [])

    def test_guarded_class_import(self) -> None:
        """Allow class body imports guarded by an outer ImportError handler."""
        source = "try:\n    class C:\n        import yaml\nexcept ImportError:\n    pass"
        self.assertEqual(self._scan({"tests/test_x.py": source}), [])

    def test_runtime_branch(self) -> None:
        """Follow sibling imports in runtime conditions and skip type-only imports."""
        files = {
            "scripts/tool.py": "if enabled:\n    import helper",
            "scripts/helper.py": (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n    import numpy\n"
                "else:\n    from yaml import safe_load"
            ),
        }
        expected = (
            "w.yml:scan runs scripts/tool.py: scripts/helper.py:5 imports yaml at module level"
        )
        self.assertEqual(self._scan(files, "python3 scripts/tool.py"), [expected])

    def test_fallback(self) -> None:
        """Walk fallback imports even when the guarded import is optional."""
        files = {
            "tests/test_x.py": (
                "try:\n    import helper\nexcept ModuleNotFoundError:\n    import scripts.helper"
            ),
            "scripts/helper.py": "try:\n    import numpy\nexcept ValueError:\n    pass",
        }
        self.assertEqual(
            self._scan(files),
            ["w.yml:scan runs tests/test_x.py: scripts/helper.py:2 imports numpy at module level"],
        )

    def test_guarded_import(self) -> None:
        """Allow optional imports guarded by an import error handler."""
        self.assertEqual(
            self._scan({"tests/test_x.py": "try:\n    import yaml\nexcept ImportError:\n    pass"}),
            [],
        )

    def test_stdlib_helper(self) -> None:
        """Allow standard library imports throughout a repository dependency chain."""
        files = {
            "tests/test_x.py": "import os\nfrom scripts import helper",
            "scripts/helper.py": "import sys",
        }
        self.assertEqual(self._scan(files), [])

    def test_unittest_options(self) -> None:
        """Consume option values and strip class and method names."""
        command = "python -I -u -m unittest -k pattern -p '*.py' tests.test_x.Class.test"
        self.assertEqual(self._scan({"tests/test_x.py": ""}, command), [])
        self.assertEqual(
            self._scan({}, command), ["w.yml:scan runs tests/test_x.py: entry file missing"]
        )

    def test_multiple_calls(self) -> None:
        """Check every selector and command despite unrelated or commented installs."""
        run = (
            "# pip install -r requirements-dev.txt\n"
            "pip install -r other.txt && python -m unittest -v tests.test_x \\\n"
            "  tests.test_y 2>&1 | tee log; timeout 30 python3 scripts/tool.py"
        )
        self.assertEqual(
            self._scan({}, run),
            [
                "w.yml:scan runs scripts/tool.py: entry file missing",
                "w.yml:scan runs tests/test_x.py: entry file missing",
                "w.yml:scan runs tests/test_y.py: entry file missing",
            ],
        )

    def test_missing_entry(self) -> None:
        """Fail on an absent entry instead of quietly dropping it."""
        self.assertEqual(self._scan({}), ["w.yml:scan runs tests/test_x.py: entry file missing"])

    def test_cycle(self) -> None:
        """Terminate on a cycle of sibling imports."""
        files = {"scripts/tool.py": "import helper", "scripts/helper.py": "import tool"}
        self.assertEqual(self._scan(files, "python scripts/tool.py"), [])

    def test_repository(self) -> None:
        """Check all real CI entries, including the semgrep job and script commands."""
        root = Path(__file__).resolve().parents[1]
        entries = entry_points(root)
        semgrep = Entry("scanners.yml", "semgrep", Path("tests/test_semgrep_rules.py"))
        self.assertIn(semgrep, entries)
        self.assertIn(Entry("consumers.yml", "consumers", Path("scripts/series.py")), entries)
        self.assertTrue(any(entry.path.parts[0] == "scripts" for entry in entries))
        self.assertEqual([msg for entry in entries for msg in import_findings(root, entry)], [])
