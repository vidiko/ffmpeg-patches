#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Flag state retained by cached instances without an externally called reset.
Only direct, same-module uses are checked. Imported classes, base-class
attributes and nested containers are outside this check.
"""

from __future__ import annotations

import ast
import stat
import subprocess  # nosec B404 - handle Git discovery errors.
import sys
from collections.abc import Iterator
from pathlib import Path

if __package__:
    from scripts.lint_mutable_defaults import python_paths
else:
    from lint_mutable_defaults import python_paths

Function = ast.FunctionDef | ast.AsyncFunctionDef
MUTATORS = {
    "add",
    "append",
    "appendleft",
    "clear",
    "discard",
    "extend",
    "insert",
    "pop",
    "popitem",
    "popleft",
    "remove",
    "reverse",
    "setdefault",
    "sort",
    "update",
}
CACHE_DECORATORS = {"cache", "lru_cache"}


def _scope(root: ast.Module | Function | ast.ClassDef) -> Iterator[ast.AST]:
    """Visit statements and expressions without crossing into nested definitions."""
    pending = list(root.body)
    for _ in range(sum(1 for _ in ast.walk(root))):
        if not pending:
            break
        node = pending.pop()
        yield node
        if not isinstance(node, (Function, ast.ClassDef, ast.Lambda)):
            pending.extend(ast.iter_child_nodes(node))


def _assignments(nodes: list[ast.AST]) -> Iterator[tuple[ast.expr, ast.expr]]:
    """Pair direct assignment targets with their values, skipping bare annotations."""
    for node in nodes:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                yield target, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            yield node.target, node.value


def _container(value: ast.expr) -> bool:
    """Recognize displays and empty calls to built-in container constructors."""
    match value:
        case ast.Call(func=ast.Name(id=name), args=[], keywords=[]):
            return name in {"list", "dict", "set"}
        case _:
            return isinstance(value, (ast.List, ast.Dict, ast.Set))


def _decorators(nodes: list[ast.AST]) -> set[str]:
    """Resolve functools module aliases and imported decorator names."""
    modules = {"functools"}
    names = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            modules.update(a.asname or a.name for a in node.names if a.name == "functools")
        elif isinstance(node, ast.ImportFrom) and node.module == "functools" and not node.level:
            names.update(a.asname or a.name for a in node.names if a.name in CACHE_DECORATORS)
    return names | {f"{module}.{name}" for module in modules for name in CACHE_DECORATORS}


def _decorated(function: Function, names: set[str]) -> bool:
    """Recognize a bare decorator or a call to a decorator factory."""
    for decorator in function.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        match target:
            case ast.Name(id=name):
                if name in names:
                    return True
            case ast.Attribute(value=ast.Name(id=module), attr=name):
                if f"{module}.{name}" in names:
                    return True
    return False


def _bindings(function: Function, nodes: list[ast.AST]) -> set[str]:
    """Collect names that can shadow a module cache inside this function."""
    names = {arg.arg for arg in ast.iter_child_nodes(function.args) if isinstance(arg, ast.arg)}
    for node in nodes:
        match node:
            case ast.Name(ctx=ast.Store() | ast.Del(), id=name):
                names.add(name)
            case ast.alias():
                names.add(node.asname or node.name.partition(".")[0])
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                names.add(node.name)
            case ast.ExceptHandler(name=str() as name):
                names.add(name)
    return names


def _stored_values(
    nodes: list[ast.AST], containers: set[str], declared: set[str]
) -> Iterator[ast.expr]:
    """Yield values written to global names or directly into module containers."""
    for target, value in _assignments(nodes):
        match target:
            case ast.Name(id=name) if name in declared:
                yield value
            case ast.Subscript(value=ast.Name(id=name)) if name in containers:
                yield value
    for node in nodes:
        match node:
            case ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr=method), args=args):
                if name not in containers:
                    continue
                if method in {"append", "add"} and len(args) == 1:
                    yield args[0]
                elif method == "setdefault" and len(args) == 2:
                    yield args[1]


def _constructor(value: ast.expr) -> str | None:
    """Return the unqualified constructor name for a direct call."""
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
        return value.func.id
    return None


def _cached(function: Function, containers: set[str], decorators: set[str]) -> set[str]:
    """Resolve cached values directly or through one local assignment."""
    nodes = list(_scope(function))
    declared = {name for node in nodes if isinstance(node, ast.Global) for name in node.names}
    local = _bindings(function, nodes) - declared
    values = list(_stored_values(nodes, containers - local, declared))
    if _decorated(function, decorators):
        values.extend(n.value for n in nodes if isinstance(n, ast.Return) and n.value is not None)
    if not values:
        return set()
    aliases = {v.id for v in values if isinstance(v, ast.Name)} & local
    values.extend(
        value
        for target, value in _assignments(nodes)
        if isinstance(target, ast.Name) and target.id in aliases
    )
    return {name for value in values if (name := _constructor(value)) and name not in local}


def _attribute(target: ast.expr) -> str | None:
    """Identify a direct self attribute, excluding nested receivers."""
    match target:
        case ast.Attribute(value=ast.Name(id="self"), attr=name):
            return name
    return None


def _changes(nodes: list[ast.AST], *, reset: bool) -> Iterator[tuple[str, int]]:
    """Yield changes, counting only whole replacements and clear calls in resets."""
    bare = {n.target for n in nodes if isinstance(n, ast.AnnAssign) and n.value is None}
    methods = {"clear"} if reset else MUTATORS
    for node in nodes:
        match node:
            case ast.Call(func=ast.Attribute(value=receiver, attr=method)) if method in methods:
                target = receiver
            case ast.Subscript(ctx=ast.Store() | ast.Del()) if not reset:
                target = node.value
            case ast.Attribute(ctx=ast.Store() | ast.Del()) if not reset:
                target = node
            case _:
                continue
        if node not in bare and (name := _attribute(target)):
            yield name, node.lineno
    if reset:
        for target, _ in _assignments(nodes):
            if name := _attribute(target):
                yield name, target.lineno


def _own_attributes(cls: ast.ClassDef) -> set[str]:
    """For subclasses, limit analysis to fields declared or assigned on this class."""
    names = set()
    for node in _scope(cls):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, Function):
            for target, _ in _assignments(list(_scope(node))):
                if name := _attribute(target):
                    names.add(name)
    return names


def _retained(cls: ast.ClassDef, calls: set[ast.Call]) -> Iterator[tuple[int, str, str]]:
    """Match the first mutation of each attribute to externally invoked resets."""
    external = {call.func.attr for call in calls.difference(ast.walk(cls))}
    first: dict[str, int] = {}
    cleared = set()
    for method in _scope(cls):
        if not isinstance(method, Function) or method.name in {"__init__", "__post_init__"}:
            continue
        reset = method.name == "reset" or method.name.startswith("reset_")
        if reset and method.name not in external:
            continue
        for name, line in _changes(list(_scope(method)), reset=reset):
            if reset:
                cleared.add(name)
            else:
                first[name] = min(line, first.get(name, line))
    retained = first.keys() - cleared
    if cls.bases:
        retained &= _own_attributes(cls)
    for name in retained:
        yield first[name], name, cls.name


def _findings(path: str) -> Iterator[tuple[int, str, str]]:
    """Analyze one file without importing it or retaining its tree across files."""
    source = Path(path)
    if not stat.S_ISREG(source.stat().st_mode):
        raise OSError(f"{path}: expected a regular file")
    tree = ast.parse(source.read_bytes(), filename=path)
    module = list(_scope(tree))
    classes = {node.name: node for node in module if isinstance(node, ast.ClassDef)}
    if not classes:
        return
    containers = {
        target.id
        for target, value in _assignments(module)
        if isinstance(target, ast.Name) and _container(value)
    }
    decorators = _decorators(module)
    cached = set()
    calls = set()
    for node in ast.walk(tree):
        if isinstance(node, Function):
            cached.update(_cached(node, containers, decorators))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            calls.add(node)
    for name in cached & classes.keys():
        yield from _retained(classes[name], calls)


def main(argv: list[str] | None = None) -> int:
    """Report retained state only after every input has been checked successfully."""
    paths = sys.argv[1:] if argv is None else argv
    findings = []
    try:
        if not paths:
            paths = [path for path in python_paths() if Path(path).is_file()]
        for path in sorted(set(paths)):
            findings.extend((path, *item) for item in _findings(path))
    except (OSError, UnicodeError, SyntaxError, subprocess.SubprocessError) as error:
        print(f"lint-cached-state: {error}", file=sys.stderr)
        return 2
    for path, line, attr, cls in sorted(findings):
        print(
            f"{path}:{line}: cached {cls} keeps self.{attr} between calls; "
            "clear it in a reset method and call that at the start of each use"
        )
    return int(bool(findings))


if __name__ == "__main__":
    sys.exit(main())
