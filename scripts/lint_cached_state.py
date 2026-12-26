#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Flag state retained by cached instances without an externally called reset.
Only direct, same-module uses are checked. Imported classes, base-class
attributes and nested containers are outside this check.
A reset counts when its receiver is a call to a module-level function that caches the
class, or a name directly assigned from such a call. Copies of that name, unpacked
values, conditional expressions and names assigned through nonlocal are not followed.
It clears an attribute with a clear() call or an assignment that does not read the
attribute, at the top level or in a with or finally body, before any return or raise.
Methods that a reset calls in turn are not followed.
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
Cached = dict[str, set[str]]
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
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _header(node: ast.AST) -> list[ast.AST]:
    """List the parts of a nested definition that run in the enclosing scope."""
    match node:
        case ast.ClassDef():
            return [*node.decorator_list, *node.bases, *node.keywords]
        case ast.Lambda(args=args):
            decorators = []
        case ast.FunctionDef(args=args) | ast.AsyncFunctionDef(args=args):
            decorators = node.decorator_list
        case _:
            return []
    return [*decorators, *args.defaults, *(value for value in args.kw_defaults if value)]


def _scope(root: ast.Module | Function | ast.ClassDef | ast.Lambda) -> Iterator[ast.AST]:
    """Visit statements and expressions without crossing into nested definitions."""
    pending: list[ast.AST] = [root.body] if isinstance(root, ast.Lambda) else list(root.body)
    for _ in range(sum(1 for _ in ast.walk(root))):
        if not pending:
            break
        node = pending.pop()
        yield node
        nested = isinstance(node, (Function, ast.ClassDef, ast.Lambda))
        pending.extend(_header(node) if nested else ast.iter_child_nodes(node))


def _assignments(nodes: list[ast.AST]) -> Iterator[tuple[ast.expr, ast.expr]]:
    """Pair assignment targets with their values; an unpacked value comes as Starred."""
    for node in nodes:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if not isinstance(target, (ast.Tuple, ast.List)):
                    yield target, node.value
                    continue
                for part in ast.walk(target):
                    if isinstance(part, (ast.Name, ast.Attribute, ast.Subscript)) and isinstance(
                        part.ctx, ast.Store
                    ):
                        yield part, ast.Starred(node.value, ast.Load())
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            yield node.target, node.value


def _container(value: ast.expr) -> bool:
    """Recognize displays and empty calls to built-in container constructors."""
    if isinstance(value, ast.Call):
        if value.args or value.keywords or not isinstance(value.func, ast.Name):
            return False
        return value.func.id in {"list", "dict", "set"}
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


def _disabled(decorator: ast.expr) -> bool:
    """Recognize lru_cache(0) and lru_cache(maxsize=0), which keep nothing."""
    if not isinstance(decorator, ast.Call):
        return False
    sizes = decorator.args[:1] + [k.value for k in decorator.keywords if k.arg == "maxsize"]
    return any(isinstance(size, ast.Constant) and size.value == 0 for size in sizes)


def _decorated(function: Function, names: set[str]) -> bool:
    """Recognize a bare decorator or a call to a decorator factory that keeps results."""
    for decorator in function.decorator_list:
        if _disabled(decorator):
            continue
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        match target:
            case ast.Name(id=name):
                if name in names:
                    return True
            case ast.Attribute(value=ast.Name(id=module), attr=name):
                if f"{module}.{name}" in names:
                    return True
    return False


def _comprehension_names(nodes: list[ast.AST]) -> set[ast.AST]:
    """Collect the name nodes that refer to a comprehension's own variables."""
    own: set[ast.AST] = set()
    for node in nodes:
        if not isinstance(node, COMPREHENSIONS):
            continue
        targets = [n for part in node.generators for n in ast.walk(part.target)]
        names = {n.id for n in targets if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        # The first iterable is evaluated in the enclosing scope.
        inner = set(ast.walk(node)).difference(ast.walk(node.generators[0].iter))
        own.update(n for n in inner if isinstance(n, ast.Name) and n.id in names)
    return own


def _bindings(function: Function | ast.Lambda, nodes: list[ast.AST]) -> set[str]:
    """Collect names that can shadow a module name inside this function."""
    names = {arg.arg for arg in ast.iter_child_nodes(function.args) if isinstance(arg, ast.arg)}
    own = _comprehension_names(nodes)
    for node in nodes:
        if node in own:
            continue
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
    yield from _added_values(nodes, containers)


def _added_values(nodes: list[ast.AST], containers: set[str]) -> Iterator[ast.expr]:
    """Yield values that method calls or += put into module containers."""
    own = _comprehension_names(nodes)
    for node in nodes:
        match node:
            case ast.Call(
                func=ast.Attribute(value=ast.Name(id=name) as used, attr=method), args=args
            ):
                if name not in containers or used in own:
                    continue
                if method in {"append", "add"} and len(args) == 1:
                    yield args[0]
                elif method == "setdefault" and len(args) == 2:
                    yield args[1]
            case ast.AugAssign(target=ast.Name(id=name), value=ast.List() | ast.Set() as added):
                if name in containers:
                    yield from added.elts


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


def _changes(nodes: list[ast.AST]) -> Iterator[tuple[str, int]]:
    """Yield every direct change to a self attribute with its line."""
    bare = {n.target for n in nodes if isinstance(n, ast.AnnAssign) and n.value is None}
    for node in nodes:
        match node:
            case ast.Call(func=ast.Attribute(value=receiver, attr=method)) if method in MUTATORS:
                target = receiver
            case ast.Subscript(ctx=ast.Store() | ast.Del()):
                target = node.value
            case ast.Attribute(ctx=ast.Store() | ast.Del()):
                target = node
            case _:
                continue
        if node not in bare and (name := _attribute(target)):
            yield name, node.lineno


def _leaves(*statements: ast.stmt) -> bool:
    """Tell whether these statements can return or raise in their own scope."""
    nodes = _scope(ast.Module(list(statements), []))
    return any(isinstance(node, (ast.Return, ast.Raise)) for node in nodes)


def _reached(method: Function) -> Iterator[ast.stmt]:
    """Yield statements every call runs, also those in with and finally bodies."""
    pending = method.body[::-1]
    for _ in range(sum(1 for _ in ast.walk(method))):
        if not pending:
            break
        statement = pending.pop()
        match statement:
            case ast.With(body=body) | ast.AsyncWith(body=body):
                pending.extend(body[::-1])
            case ast.Try(finalbody=[_, *_]) | ast.TryStar(finalbody=[_, *_]):
                # The finally body still runs when the rest of the try leaves.
                if _leaves(*statement.body, *statement.handlers, *statement.orelse):
                    pending.append(ast.Return())
                pending.extend(statement.finalbody[::-1])
            case _:
                if _leaves(statement):
                    break
                yield statement


def _clears(method: Function) -> set[str]:
    """Collect attributes every call of this method replaces or clears."""
    cleared = set()
    for statement in _reached(method):
        for target, value in _assignments([statement]):
            name = _attribute(target)
            if name and all(_attribute(node) != name for node in ast.walk(value)):
                cleared.add(name)
        match statement:
            case ast.Expr(value=ast.Call(func=ast.Attribute(value=receiver, attr="clear"))):
                if name := _attribute(receiver):
                    cleared.add(name)
    return cleared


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


def _held(value: ast.expr, factories: Cached, names: Cached) -> set[str]:
    """Return the cached classes a factory call or a name assigned from one can hold."""
    match value.value if isinstance(value, ast.Await) else value:
        case ast.Call(func=ast.Name(id=name)):
            return factories.get(name, set())
        case ast.Name(id=name):
            return names.get(name, set())
    return set()


def _global_names(tree: ast.Module, factories: Cached) -> Cached:
    """Collect the module names that functions assign from a factory call through global."""
    names: Cached = {}
    for function in ast.walk(tree):
        if not isinstance(function, Function):
            continue
        nodes = list(_scope(function))
        declared = {name for n in nodes if isinstance(n, ast.Global) for name in n.names}
        if not declared:
            continue
        local = _bindings(function, nodes) - declared
        known = {name: held for name, held in factories.items() if name not in local}
        for target, value in _assignments(nodes):
            if isinstance(target, ast.Name) and target.id in declared:
                names[target.id] = names.get(target.id, set()) | _held(value, known, {})
    return names


def _instance_calls(tree: ast.Module, factories: Cached) -> Iterator[tuple[ast.Call, set[str]]]:
    """Pair method calls with the cached classes their receiver is shown to hold."""
    pending: list[tuple[ast.Module | Function | ast.ClassDef | ast.Lambda, Cached, Cached]]
    pending = [(tree, factories, _global_names(tree, factories))]
    for _ in range(sum(1 for _ in ast.walk(tree))):
        if not pending:
            break
        scope, known, outer = pending.pop()
        nodes = list(_scope(scope))
        if isinstance(scope, (Function, ast.Lambda)):
            shared = (n.names for n in nodes if isinstance(n, (ast.Global, ast.Nonlocal)))
            local = _bindings(scope, nodes).difference(*shared)
            known = {name: held for name, held in known.items() if name not in local}
            outer = {name: held for name, held in outer.items() if name not in local}
        names = dict(outer)
        for target, value in _assignments(nodes):
            if isinstance(target, ast.Name) and (held := _held(value, known, {})):
                names[target.id] = names.get(target.id, set()) | held
        # Names bound in a class body are not visible in its methods.
        visible = outer if isinstance(scope, ast.ClassDef) else names
        for node in nodes:
            if isinstance(node, (Function, ast.ClassDef, ast.Lambda)):
                pending.append((node, known, visible))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                yield node, _held(node.func.value, known, names)


def _retained(cls: ast.ClassDef, calls: set[ast.Call]) -> Iterator[tuple[int, str, str]]:
    """Match the first mutation of each attribute to externally invoked resets."""
    external = {call.func.attr for call in calls.difference(ast.walk(cls))}
    methods = [
        (method, list(_scope(method)))
        for method in _scope(cls)
        if isinstance(method, Function) and method.name not in {"__init__", "__post_init__"}
    ]
    internal = {
        name
        for _, nodes in methods
        for node in nodes
        if isinstance(node, ast.Call) and (name := _attribute(node.func))
    }
    first: dict[str, int] = {}
    cleared = set()
    for method, nodes in methods:
        if method.name == "reset" or method.name.startswith("reset_"):
            if method.name in external:
                cleared |= _clears(method)
            elif method.name not in internal:
                continue
        for name, line in _changes(nodes):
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
    cached = {
        n: _cached(n, containers, decorators) for n in ast.walk(tree) if isinstance(n, Function)
    }
    factories = {n.name: cached[n] for n in module if isinstance(n, Function) and cached[n]}
    calls = list(_instance_calls(tree, factories))
    for name in set().union(*cached.values()) & classes.keys():
        yield from _retained(classes[name], {call for call, held in calls if name in held})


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
