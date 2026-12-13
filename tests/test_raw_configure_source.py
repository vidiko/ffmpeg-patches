# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Replay sourced shell files and parser setup failures without executing fixtures."""

from __future__ import annotations

import importlib
import json
import os
import subprocess  # nosec B404 - only Python imports and the fixed guard run.
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from scripts import raw_configure_body as body_module
from scripts.raw_configure_body import InspectionContext, bash_parser
from scripts.raw_configure_files import inspect_script_file
from scripts.raw_configure_inspect import classify_script_words
from tests.raw_configure_support import CONFIGS, GUARD, ROOT, RawConfigureGuardBase

BODY = {
    "dot-cd-then-bash": (". ./cdsub.sh\nbash inner.sh\n", "refuse"),
    "source-cd-then-bash": ("source ./cdsub.sh\nbash inner.sh\n", "refuse"),
    "dot-cd-then-exec": (". ./cdsub.sh\n./inner.sh\n", "refuse"),
    "dot-cd-in-func-then-bash": (". ./cdfunc.sh\ngo\nbash inner.sh\n", "refuse"),
    "control-dot-noop-then-bash": (". ./noop.sh\nbash inner.sh\n", "allow"),
    "control-direct-sub": ("bash sub/inner.sh\n", "refuse"),
    "control-cd-then-bash": ("cd sub\nbash inner.sh\n", "refuse"),
    "inline-func-cd-then-bash": ("go() { cd sub; }\ngo\nbash inner.sh\n", "refuse"),
    "dot-cd-then-abs-benign": (". ./cdsub.sh\nbash <root>/inner.sh\n", "allow"),
    "dot-pushd-then-bash": (". ./pushsub.sh\nbash inner.sh\n", "refuse"),
    "dot-var-path-cd-then-bash": ('F=./cdsub.sh\n. "$F"\nbash inner.sh\n', "refuse"),
    "dot-dashdash-cd-then-bash": (". -- ./cdsub.sh\nbash inner.sh\n", "refuse"),
    "dot-p-option": (". -p sub inner.sh\n", "refuse"),
    "dot-path-slashless": (". cfgpath.sh\n", "refuse"),
    "dot-slashless-cwd-noop": (". noop.sh\nbash inner.sh\n", "allow"),
    "dot-missing-then-bash": (". ./missing.sh\nbash inner.sh\n", "allow"),
    "dot-dynamic-then-bash": ('. "$UNSET_DIR/lib.sh"\nbash inner.sh\n', "refuse"),
    "dot-dynamic-then-abs": ('. "$UNSET_DIR/lib.sh"\nbash <root>/inner.sh\n', "allow"),
    "dot-self-loop": (". ./outer.sh\n", "refuse"),
    "dot-chain-cd-then-bash": (". ./chain.sh\nbash inner.sh\n", "refuse"),
    "dot-sourced-configure": (". ./sub/inner.sh\n", "refuse"),
    "bash-then-dot-cd": ("bash inner.sh\n. ./cdsub.sh\n", "allow"),
}
TOP = {
    "top-dot-cd-then-bash": (". ./cdsub.sh && bash inner.sh", "refuse"),
    "top-source-cd-then-bash": ("source ./cdsub.sh && bash inner.sh", "refuse"),
    "top-dot-noop-then-bash": (". ./noop.sh && bash inner.sh", "allow"),
    "top-dot-cd-then-abs-benign": (". ./cdsub.sh && bash <root>/inner.sh", "allow"),
    "top-dot-cd-subst": (". ./cdsub.sh; x=$(bash inner.sh)", "refuse"),
    "top-dot-p": (". -p sub inner.sh", "refuse"),
    "top-dot-path": (". cfgpath.sh", "refuse"),
    "top-activate-then-bash": (". ./activate && bash inner.sh", "allow"),
    "top-dot-chain-cd": (". ./chain.sh && bash inner.sh", "refuse"),
    "top-dot-pushd": (". ./pushsub.sh && bash inner.sh", "refuse"),
    "top-bash-then-dot-cd": ("bash inner.sh && . ./cdsub.sh", "allow"),
    "top-dot-sourced-configure": (". ./sub/inner.sh", "refuse"),
}
UNKNOWN_SOURCE = "relative script path after a source the guard cannot read; use an absolute path"
AMBIGUITY_BODY = {
    "f1a-src-then-caller-assign": ('. ./setA.sh\nA=inner.sh\nbash "$A"\n', "refuse"),
    "f1b-caller-assign-then-src": ('A=inner.sh\n. ./setA.sh\nbash "$A"\n', "refuse"),
    "f1c-src-benign-then-caller-cfg": ('. ./setB.sh\nA=sub/inner.sh\nbash "$A"\n', "refuse"),
    "f1f-caller-twice-then-src": ('A=x\nA=y\n. ./setB.sh\nbash "$A"\n', "refuse"),
    "f1g-same-value-both": ('A=inner.sh\n. ./setB.sh\nbash "$A"\n', "allow"),
    "f1h-src-only-cfg": ('. ./setA.sh\nbash "$A"\n', "refuse"),
    "f1i-two-src-assign": ('. ./setA.sh\n. ./setB.sh\nbash "$A"\n', "refuse"),
    "f1j-program-position": ('. ./setB.sh\nA=sub/inner.sh\n"$A"\n', "refuse"),
    "f1k-source-operand": ('. ./setA.sh\nA=inner.sh\n. "$A"\n', "refuse"),
    "f1l-ambiguous-not-a-path": ('. ./setA.sh\nA=inner.sh\necho "$A"\n', "allow"),
    "f1m-src-benign-only": ('. ./setB.sh\nbash "$A"\n', "allow"),
}
AMBIGUITY_LIMIT = {
    "lim-caller-twice": ('A=inner.sh\nA=sub/inner.sh\nbash "$A"\n', "allow"),
    "lim-unassigned": ('bash "$A"\n', "allow"),
}
SUBSTITUTION_TOP = {
    "f4-dot-arg-then-subst-benign": ("ls . ; x=$(bash inner.sh)", "allow"),
    "f4-dot-arg-then-subst-missing": ("ls . ; x=$(bash missing.sh)", "allow"),
    "f4-control-no-dot-missing": ("ls ; x=$(bash missing.sh)", "allow"),
    "f4-echo-dot-then-subst": ("echo . source ; x=$(bash inner.sh)", "allow"),
    "f4-dot-cd-then-subst": (". ./cdsub.sh ; x=$(bash inner.sh)", "refuse"),
    "f4-source-cd-then-subst": ("source ./cdsub.sh ; x=$(bash inner.sh)", "refuse"),
    "f4-command-dot-cd-subst": ("command . ./cdsub.sh ; x=$(bash inner.sh)", "refuse"),
    "f4-builtin-source-cd-subst": ("builtin source ./cdsub.sh ; x=$(bash inner.sh)", "refuse"),
    "f4-dot-redirect-cd-subst": (". ./cdsub.sh >/dev/null ; x=$(bash inner.sh)", "refuse"),
    "f4-path-dot-cd-subst": ("/bin/true ; . ./cdsub.sh ; x=$(bash inner.sh)", "refuse"),
}
EVAL_TOP = {
    "e1-eval-dot-cd-subst": ("eval . ./cdsub.sh ; x=$(bash inner.sh)", "refuse"),
    "e2-eval-dq-cd-subst": ('eval "cd sub" ; x=$(bash inner.sh)', "refuse"),
    "e3-eval-sq-cd-subst": ("eval 'cd sub' ; x=$(bash inner.sh)", "refuse"),
    "e4-eval-dq-dot-subst": ('eval "true; . ./cdsub.sh" ; x=$(bash inner.sh)', "refuse"),
    "e5-eval-cd-bare-subst": ("eval cd sub ; x=$(bash inner.sh)", "refuse"),
    "e6-eval-sq-cd-then-bash": ("eval 'cd sub' ; bash inner.sh", "refuse"),
    "e7-eval-dot-cd-then-bash": ("eval . ./cdsub.sh ; bash inner.sh", "refuse"),
    "e8-builtin-eval-dot-subst": ("builtin eval . ./cdsub.sh ; x=$(bash inner.sh)", "refuse"),
    "e9-command-eval-cd-subst": ("command eval 'cd sub' ; x=$(bash inner.sh)", "refuse"),
    "e10-nested-eval-cd": ("eval 'eval \"cd sub\"' ; bash inner.sh", "refuse"),
    "e11-eval-unknown-text": ("X='cd sub'; eval \"$X\" ; bash inner.sh", "refuse"),
    "e12-eval-backquote-text": ("eval `echo cd sub` ; bash inner.sh", "refuse"),
    "e13-eval-pushd": ("eval 'pushd sub' ; bash inner.sh", "refuse"),
    "e14-eval-cd-and-bash": ("eval 'cd sub' && bash inner.sh", "refuse"),
    "e15-eval-source-subst": ("true; eval 'source ./cdsub.sh'; x=$(bash inner.sh)", "refuse"),
    "e16-eval-body-cd-then-bash": ("eval 'cd sub; bash inner.sh'", "refuse"),
    "a1-eval-echo-subst": ("eval echo hi ; x=$(bash inner.sh)", "allow"),
    "a2-eval-sq-echo-bash": ("eval 'echo hi' ; bash inner.sh", "allow"),
    "a3-eval-body-bash-then-cd": ("eval 'bash inner.sh; cd sub'", "allow"),
    "a4-trap-dot-subst": ("trap '. ./cdsub.sh' EXIT ; x=$(bash inner.sh)", "allow"),
    "a5-eval-ls-dot-bash": ("eval 'ls .' ; bash inner.sh", "allow"),
    "a6-bash-then-eval-cd": ("bash inner.sh ; eval 'cd sub'", "allow"),
    "a7-echo-eval-word-subst": ("echo eval cd ; x=$(bash inner.sh)", "refuse"),
}


class TestRawConfigureSource(RawConfigureGuardBase):
    """Distinguish caller directory state, source options and unavailable parsers."""

    def _write(self, name: str, text: str) -> None:
        """Write an executable fixture that only the guard will read."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def _setup_sources(self) -> None:
        """Keep root inner benign and put configure execution only under sub and bin."""
        configure = f"{self.tree}/configure --prefix=/x\n"
        self._write("inner.sh", "#!/bin/sh\necho benign\n")
        self._write("sub/inner.sh", "#!/bin/sh\n" + configure)
        self._write("bin/cfgpath.sh", configure)
        self._write("cdsub.sh", "cd sub\n")
        self._write("cdfunc.sh", "go() { cd sub; }\n")
        self._write("noop.sh", "X=1\n")
        self._write("pushsub.sh", "pushd sub >/dev/null\n")
        self._write("chain.sh", ". ./cdsub.sh\n")
        self._write(
            "activate",
            "deactivate () { unset VIRTUAL_ENV; hash -r 2>/dev/null; }\n"
            f'VIRTUAL_ENV="{self.root}/environment"\nexport VIRTUAL_ENV\n'
            'PATH="$VIRTUAL_ENV/bin:$PATH"\nexport PATH\n'
            'if [ -n "${PS1:-}" ]; then PS1="(fixture) $PS1"; export PS1; fi\n'
            "hash -r 2>/dev/null\n",
        )

    def _run(self, command: str) -> subprocess.CompletedProcess[str]:
        """Classify a Claude command with the fixture bin first in PATH."""
        return self.run_guard(
            "claude",
            self.payload("claude", command, self.root),
            env={"PATH": f"{self.root}/bin:{os.defpath}", "LC_ALL": "C.UTF-8"},
        )

    def test_source_shapes(self) -> None:
        """Replay all 34 judge shapes with distinct scripts in the two directories."""
        self._setup_sources()
        cases = [(name, text, want, True) for name, (text, want) in BODY.items()]
        cases.extend((name, text, want, False) for name, (text, want) in TOP.items())
        self.assertEqual(len(cases), 34)
        for name, text, want, is_body in cases:
            with self.subTest(shape=name):
                command = text.replace("<root>", str(self.root))
                if is_body:
                    self._write("outer.sh", command)
                    command = "bash outer.sh"
                result = self._run(command)
                self.assertEqual(result.returncode, 2 if want == "refuse" else 0, result.stderr)
                self.assertFalse(self.marker.exists())

    def _setup_ambiguity_sources(self) -> None:
        """Add the two literal assignment sources to the directory-change fixtures."""
        self._setup_sources()
        self._write("setA.sh", "A=sub/inner.sh\n")
        self._write("setB.sh", "A=inner.sh\n")

    def test_source_assignment_and_substitution_shapes(self) -> None:
        """Replay every r14 body, top-level and documented-limit verdict without execution."""
        self._setup_ambiguity_sources()
        cases = [(name, text, want, True) for name, (text, want) in AMBIGUITY_BODY.items()]
        cases.extend((name, text, want, False) for name, (text, want) in SUBSTITUTION_TOP.items())
        cases.extend((name, text, want, True) for name, (text, want) in AMBIGUITY_LIMIT.items())
        self.assertEqual(len(cases), 23)
        for name, text, want, is_body in cases:
            with self.subTest(shape=name):
                command = text
                if is_body:
                    self._write("outer.sh", text)
                    command = "bash outer.sh"
                result = self._run(command)
                self.assertEqual(result.returncode, 2 if want == "refuse" else 0, result.stderr)
                self.assertFalse(self.marker.exists())

    def test_ambiguous_script_variable_names_reason(self) -> None:
        """Name conflicting source assignments while allowing equal values and longer names."""
        self._setup_ambiguity_sources()
        cases = (
            ('. ./setB.sh\nA=sub/inner.sh\nbash "$A"\n', 2),
            ('A=inner.sh\n. ./setB.sh\nbash "$A"\n', 0),
            ('. ./setB.sh\nA=sub/inner.sh\nbash "${A}"\n', 2),
            ('. ./setB.sh\nA=sub/inner.sh\nbash "$AB"\n', 0),
        )
        for body, expected in cases:
            with self.subTest(body=body):
                self._write("outer.sh", body)
                result = self._run("bash outer.sh")
                self.assertEqual(result.returncode, expected, result.stderr)
                if expected == 2:
                    self.assertIn("assigned in a sourced file and elsewhere", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_dot_argument_keeps_substitution_directory(self) -> None:
        """Allow dot arguments before substitutions and refuse paths after source commands."""
        self._setup_sources()
        cases = (
            ("ls . ; x=$(bash inner.sh)", 0),
            (". ./cdsub.sh ; x=$(bash inner.sh)", 2),
        )
        for command, expected in cases:
            with self.subTest(command=command):
                result = self._run(command)
                self.assertEqual(result.returncode, expected, result.stderr)
                if expected == 2:
                    self.assertIn("relative script path after cd", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_source_option_refusal_names_word(self) -> None:
        """Refuse unsupported source options in bodies and top-level commands by name."""
        self._setup_sources()
        self._write("outer.sh", ". -p sub inner.sh\n")
        for command in ("bash outer.sh", ". -p sub inner.sh"):
            with self.subTest(command=command):
                result = self._run(command)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("source option the guard does not follow: -p", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_eval_directory_change_reaches_later_stages(self) -> None:
        """Replay every r15 top-level eval verdict without executing fixture scripts."""
        self._setup_sources()
        self.assertEqual(len(EVAL_TOP), 23)
        for name, (command, want) in EVAL_TOP.items():
            with self.subTest(shape=name):
                result = self._run(command)
                self.assertEqual(result.returncode, 2 if want == "refuse" else 0, result.stderr)
                if want == "refuse":
                    self.assertIn("relative script path after cd", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_eval_body_keeps_state_before_eval(self) -> None:
        """Keep eval entry state while tracking directory changes inside its queued body."""
        self._setup_sources()
        for name in ("a3-eval-body-bash-then-cd", "e16-eval-body-cd-then-bash"):
            command, want = EVAL_TOP[name]
            with self.subTest(shape=name):
                result = self._run(command)
                self.assertEqual(result.returncode, 2 if want == "refuse" else 0, result.stderr)
                if want == "refuse":
                    self.assertIn("relative script path after cd", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_source_literal_script_operand(self) -> None:
        """Preserve literal substitution when sourced text names another script file."""
        self._setup_sources()
        self._write("literal.sh", 'NEXT=sub/inner.sh\nbash "$NEXT"\n')
        self._write("bin/alias.sh", 'NEXT=inner.sh\nbash "$NEXT"\n')
        self._write("alias.sh", 'NEXT=sub/inner.sh\nbash "$NEXT"\n')
        self._write("outer.sh", ". ./literal.sh\n")
        for command in ("bash outer.sh", ". ./literal.sh", ". alias.sh"):
            with self.subTest(command=command):
                result = self._run(command)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(self.marker.exists())

    def test_unknown_source_then_relative_names_reason(self) -> None:
        """Refuse relative paths after unreadable sources while allowing absolute scripts."""
        self._setup_sources()
        for operand, expected in (("inner.sh", 2), (str(self.root / "inner.sh"), 0)):
            with self.subTest(operand=operand):
                self._write("outer.sh", f'. "$UNSET_DIR/lib.sh"\nbash {operand}\n')
                result = self._run("bash outer.sh")
                self.assertEqual(result.returncode, expected, result.stderr)
                if expected == 2:
                    self.assertIn(UNKNOWN_SOURCE, result.stderr)
                self.assertFalse(self.marker.exists())

    def _assert_parser_failure(self, failure: str) -> None:
        """Replay an import or native Language failure without caching a broken parser."""
        original_import = importlib.import_module

        def importing(name: str) -> object:
            """Break only the requested parser component and import other modules normally."""
            if failure == "import" and name == "tree_sitter_bash":
                raise ImportError("planted missing bash grammar")
            if failure == "language" and name == "tree_sitter":
                return SimpleNamespace(
                    Parser=original_import(name).Parser,
                    Language=Mock(side_effect=OSError("planted native error")),
                )
            return original_import(name)

        with patch.object(body_module.importlib, "import_module", side_effect=importing):
            result = bash_parser()
            self.assertIsInstance(result, str)
            for text in (
                "python3 -m venv .venv",
                "--require-hashes -r requirements-dev.txt",
                sys.executable,
            ):
                self.assertIn(text, result)
            self.assertEqual(body_module._PARSERS, [])
            context = InspectionContext(self.root, False, [0], classify_script_words)
            refusal = inspect_script_file("clean.sh", context, is_program=False)
            self.assertIsInstance(refusal, Path)
            self.assertIn("shell script parser unavailable", str(refusal))
            self.assertEqual(body_module._PARSERS, [])

    def test_bash_parser_import_failure_names_setup(self) -> None:
        """Name pinned setup steps for missing grammar imports and native loader errors."""
        saved = body_module._PARSERS[:]
        self.addCleanup(body_module._PARSERS.extend, saved)
        self.addCleanup(body_module._PARSERS.clear)
        body_module._PARSERS.clear()
        self._write("clean.sh", "echo benign\n")
        for failure in ("import", "language"):
            with self.subTest(failure=failure):
                self._assert_parser_failure(failure)

    def test_guard_without_tree_sitter_refuses_script_files(self) -> None:
        """Fail closed on script files with site imports disabled and still allow ls."""
        env = {"PATH": f"{self.root}/bin:{os.defpath}", "LC_ALL": "C.UTF-8"}
        available = subprocess.run(  # nosec B603 - fixed Python import, never a fixture.
            [sys.executable, "-I", "-S", "-c", "import tree_sitter_bash"],
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=5,
            check=False,
            env=env,
        )
        if available.returncode == 0:
            self.skipTest("tree_sitter_bash is importable without site initialization")
        self._write("outer.sh", "echo benign\n")
        for command, expected in (("bash outer.sh", 2), ("ls", 0)):
            with self.subTest(command=command):
                result = subprocess.run(  # nosec B603 - only the fixed Python guard runs.
                    [sys.executable, "-I", "-S", str(GUARD), "--client", "claude"],
                    input=json.dumps(self.payload("claude", command, self.root)),
                    text=True,
                    capture_output=True,
                    cwd=ROOT,
                    timeout=5,
                    check=False,
                    env=env,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                if expected == 2:
                    self.assertIn("python3 -m venv .venv", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_hooks_start_guard_through_python_sh(self) -> None:
        """Keep every client hook on the isolated checkout Python launcher."""
        for client, (path, event, _, _) in CONFIGS.items():
            with self.subTest(client=client):
                config = json.loads(path.read_text(encoding="utf-8"))
                commands = [
                    hook["command"]
                    for group in config["hooks"][event]
                    for hook in group["hooks"]
                    if "scripts/raw_configure_guard.py" in hook.get("command", "")
                ]
                self.assertTrue(commands)
                for command in commands:
                    self.assertIn(".config/lefthook/python.sh", command)
                    self.assertIn(" -I ", command)
                    self.assertLess(
                        command.index(".config/lefthook/python.sh"),
                        command.index("scripts/raw_configure_guard.py"),
                    )
        plugin = (ROOT / ".opencode/plugins/raw-configure-guard.js").read_text(encoding="utf-8")
        self.assertIn(".config/lefthook/python.sh", plugin)
        self.assertIn('"-I"', plugin)

    def test_bash_parser_repairs_equal_length_and_caps_rounds(self) -> None:
        """Keep repaired inputs equal-length with semicolons and cap reparses at 8 rounds."""
        cached = bash_parser()
        self.assertIsInstance(cached, body_module._BashParser)
        self.assertIs(bash_parser(), cached)
        raw = b"# header\na=1 b=2 c=3 d=4 e=5 f=6 g=7 h=8 i=9\nx\n"
        calls: list[bytes] = []

        def stubborn_parse(buf: bytes) -> object:
            """Expose one assignment gap per round so 9 gaps exceed the 8-round cap."""
            idx = min(len(calls), 8)
            calls.append(buf)
            start = 9 + 4 * idx
            assign = SimpleNamespace(
                type="variable_assignment", children=(), start_byte=start, end_byte=start + 3
            )
            tail = SimpleNamespace(type="word", children=(), start_byte=45, end_byte=46)
            cmd = SimpleNamespace(
                type="command", children=(assign, tail), start_byte=start, end_byte=46
            )
            root = SimpleNamespace(type="program", children=(cmd,), start_byte=0, end_byte=len(buf))
            return SimpleNamespace(root_node=root)

        wrapper = body_module._BashParser(SimpleNamespace(parse=stubborn_parse))
        parsed = wrapper.parse(raw)
        self.assertEqual(len(calls), 9)
        for buf in calls:
            self.assertEqual(len(buf), len(raw))
        changed = [pos for pos in range(len(raw)) if calls[-1][pos] != raw[pos]]
        self.assertEqual(changed, [12 + 4 * idx for idx in range(8)])
        for pos in changed:
            self.assertIn(raw[pos], (32, 9, 10))
            self.assertEqual(calls[-1][pos], ord(";"))
        self.assertEqual(
            body_module._unrepaired_merge_hit(parsed, raw),
            "shell text the parser merges across lines near line 2; split the statement",
        )

    def _stub_gap_parser(self, calls: list[bytes]) -> SimpleNamespace:
        """Return a stub parser exposing one assignment gap per round across 9 gaps."""

        def parse_one(buf: bytes) -> object:
            """Expose one variable_assignment newline gap per parse call."""
            idx = min(len(calls), 8)
            calls.append(buf)
            start = 9 + 4 * idx
            assign = SimpleNamespace(
                type="variable_assignment", children=(), start_byte=start, end_byte=start + 3
            )
            tail = SimpleNamespace(type="word", children=(), start_byte=45, end_byte=46)
            cmd = SimpleNamespace(
                type="command", children=(assign, tail), start_byte=start, end_byte=46
            )
            root = SimpleNamespace(type="program", children=(cmd,), start_byte=0, end_byte=len(buf))
            return SimpleNamespace(root_node=root)

        return SimpleNamespace(parse=parse_one)

    def _word_gap_tree(self, raw: bytes, left_end: int, right_start: int) -> SimpleNamespace:
        """Build a one-command stub root with two word children around a gap."""
        left = SimpleNamespace(type="word", children=(), start_byte=0, end_byte=left_end)
        right = SimpleNamespace(
            type="word", children=(), start_byte=right_start, end_byte=len(raw) - 1
        )
        cmd = SimpleNamespace(
            type="command", children=(left, right), start_byte=0, end_byte=len(raw) - 1
        )
        return SimpleNamespace(type="program", children=(cmd,), start_byte=0, end_byte=len(raw))

    def _three_child_tree(self, raw: bytes, middle_type: str, nl: int) -> SimpleNamespace:
        """Build a one-command stub root with word, middle_type and word around newline nl."""
        first = SimpleNamespace(type="word", children=(), start_byte=0, end_byte=4)
        middle = SimpleNamespace(type=middle_type, children=(), start_byte=5, end_byte=nl)
        third = SimpleNamespace(type="word", children=(), start_byte=nl + 1, end_byte=len(raw) - 1)
        cmd = SimpleNamespace(
            type="command", children=(first, middle, third), start_byte=0, end_byte=len(raw) - 1
        )
        return SimpleNamespace(type="program", children=(cmd,), start_byte=0, end_byte=len(raw))

    def _command_spans_newline(self, root: Any, raw: bytes) -> bool:
        """Return True when any command node under root spans a newline byte of raw."""
        stack = [root]
        for _ in range(body_module.MAX_BODY_NODES):
            if not stack:
                return False
            node = stack.pop()
            if node.type == "command" and b"\n" in raw[node.start_byte : node.end_byte]:
                return True
            stack.extend(reversed(node.children))
        return True

    def test_parse_time_merge_refusal_not_evicted(self) -> None:
        """Record merge refusals at parse time without dropping main or pre-pass hits."""
        cached = bash_parser()
        self.assertIsInstance(cached, body_module._BashParser)
        line1 = "shell text the parser merges across lines near line 1; split the statement"
        line2 = "shell text the parser merges across lines near line 2; split the statement"
        context = InspectionContext(self.root, False, [0], classify_script_words)
        with self.subTest(leg="scan-64-eval"):
            script = "# head\nX=1 >/dev/null\necho benign\n" + (
                "eval 'X=1 >/dev/null\necho benign'\n" * 64
            )
            fresh = body_module._BashParser(cached._parser)
            with patch.object(body_module, "_PARSERS", [fresh]):
                refusal, _, _, _ = body_module.scan_body(script, context, body_module.BodyBudget())
            self.assertEqual(refusal, line2)
        with self.subTest(leg="wrapper-65"):
            wrapper = body_module._BashParser(cached._parser)
            texts = [f"X=1 >/dev/null\necho benign {idx}\n".encode() for idx in range(65)]
            results = [wrapper.parse(text) for text in texts]
            self.assertEqual(body_module._unrepaired_merge_hit(results[0], texts[0]), line1)
        with self.subTest(leg="inline-trap-dash"):
            trap_body = "trap -- '-x; X=1 >/dev/null\necho benign' EXIT\n"
            fresh = body_module._BashParser(cached._parser)
            with patch.object(body_module, "_PARSERS", [fresh]):
                refusal, _, _, _ = body_module.scan_body(
                    trap_body, context, body_module.BodyBudget()
                )
            self.assertEqual(refusal, line1)
        with self.subTest(leg="arithmetic-writes"):
            tree = self._word_gap_tree(b": $(($x=1\n0))\n", 9, 10)
            tree.has_error = False
            tree.child_by_field_name = lambda _f: None
            tree.named_children = ()
            stub = body_module._BashParser(
                SimpleNamespace(parse=lambda _b: SimpleNamespace(root_node=tree))
            )
            with patch.object(body_module, "_PARSERS", [stub]):
                self.assertTrue(body_module._arithmetic_writes("$x=1\n0"))

    def test_backslash_parity_uses_whole_buffer(self) -> None:
        """Decide newline escaping by backslash run parity across the full input buffer."""
        expected = "shell text the parser merges across lines near line 1; split the statement"
        for run in range(4):
            raw = b"echo one" + (b"\\" * run) + b"\necho two\n"
            want = expected if run % 2 == 0 else None
            for leg, left_end in (("gap-slice", 8), ("left-child", 8 + run)):
                with self.subTest(leg=leg, run=run):
                    root = self._word_gap_tree(raw, left_end, 9 + run)
                    wrapper = body_module._BashParser(
                        SimpleNamespace(parse=lambda _b, r=root: SimpleNamespace(root_node=r))
                    )
                    parsed = wrapper.parse(raw)
                    self.assertEqual(body_module._unrepaired_merge_hit(parsed, raw), want)
        cached = bash_parser()
        self.assertIsInstance(cached, body_module._BashParser)
        for run in range(4):
            with self.subTest(leg="real-parser", run=run):
                seen: list[bytes] = []
                spy = SimpleNamespace(
                    parse=lambda buf, out=seen: (out.append(buf), cached._parser.parse(buf))[1]
                )
                wrapper = body_module._BashParser(spy)
                raw = b"a=1 b=x" + (b"\\" * run) + b"\necho benign\n"
                parsed = wrapper.parse(raw)
                self.assertIsNone(body_module._unrepaired_merge_hit(parsed, raw))
                self.assertEqual(len(seen), 2 if run % 2 == 0 else 1)

    def test_comment_backslash_does_not_escape_newline(self) -> None:
        """Ignore trailing comment backslashes when checking command newline merges."""
        expected = "shell text the parser merges across lines near line 1; split the statement"
        cached = bash_parser()
        self.assertIsInstance(cached, body_module._BashParser)
        with self.subTest(shape="r5-a-multi-assign"):
            raw_a = b"a=1 b=2 # note \\\necho benign\n"
            parsed_a = body_module._BashParser(cached._parser).parse(raw_a)
            self.assertIsNone(body_module._unrepaired_merge_hit(parsed_a, raw_a))
            self.assertFalse(self._command_spans_newline(parsed_a.root_node, raw_a))
        with self.subTest(shape="r5-b-redirect"):
            raw_b = b"X=1 >/dev/null # note \\\necho benign\n"
            parsed_b = body_module._BashParser(cached._parser).parse(raw_b)
            self.assertEqual(body_module._unrepaired_merge_hit(parsed_b, raw_b), expected)
        unmerged = (
            ("plain-comment", b"X=1 # note\necho benign\n"),
            ("one-backslash", b"X=1 # note \\\necho benign\n"),
            ("two-backslashes", b"X=1 # note \\\\\necho benign\n"),
            ("dir-var-cd", b'D=sub # note \\\ncd "$D"\nbash inner.sh\n'),
            ("configure-next-line", b"X=1 # note \\\n./configure --prefix=/x\n"),
        )
        for name, raw in unmerged:
            with self.subTest(shape=f"r5-unmerged-{name}"):
                seen: list[bytes] = []
                spy = SimpleNamespace(
                    parse=lambda buf, out=seen: (out.append(buf), cached._parser.parse(buf))[1]
                )
                parsed = body_module._BashParser(spy).parse(raw)
                self.assertIsNone(body_module._unrepaired_merge_hit(parsed, raw))
                self.assertEqual(len(seen), 1)
        stub_raw = b"echo # note \\\ntwo\n"
        for middle_type, want in (("comment", expected), ("word", None)):
            with self.subTest(leg=f"r6-{middle_type}"):
                root = self._three_child_tree(stub_raw, middle_type, stub_raw.index(b"\n"))
                stub = SimpleNamespace(parse=lambda _b, r=root: SimpleNamespace(root_node=r))
                parsed = body_module._BashParser(stub).parse(stub_raw)
                self.assertEqual(body_module._unrepaired_merge_hit(parsed, stub_raw), want)

    def test_repair_work_budget_refuses_excess_reparses_and_nodes(self) -> None:
        """Cap shared repair bytes and gap-walk nodes per wrapper with the budget refusal."""
        want = "shell text exceeds the parser repair budget; split the script"
        raw = b"# header\na=1 b=2 c=3 d=4 e=5 f=6 g=7 h=8 i=9\nx\n"
        default_calls: list[bytes] = []
        default_wrapper = body_module._BashParser(self._stub_gap_parser(default_calls))
        default_wrapper.parse(raw)
        with self.subTest(leg="repair-bytes"):
            calls: list[bytes] = []
            wrapper = body_module._BashParser(
                self._stub_gap_parser(calls), repair_bytes=len(raw) * 2
            )
            parsed = wrapper.parse(raw)
            self.assertLess(len(calls), len(default_calls))
            self.assertEqual(body_module._unrepaired_merge_hit(parsed, raw), want)
        with self.subTest(leg="shared-across-parses"):
            cached = bash_parser()
            self.assertIsInstance(cached, body_module._BashParser)
            one_gap = b"a=1 b=2\necho benign\n"
            shared = body_module._BashParser(cached._parser, repair_bytes=len(one_gap))
            first = shared.parse(one_gap)
            second = shared.parse(one_gap)
            self.assertIsNone(body_module._unrepaired_merge_hit(first, one_gap))
            self.assertEqual(body_module._unrepaired_merge_hit(second, one_gap), want)
        with self.subTest(leg="gap-nodes"):
            words = tuple(
                SimpleNamespace(type="word", children=(), start_byte=i * 2, end_byte=i * 2 + 1)
                for i in range(4)
            )
            big = SimpleNamespace(type="program", children=words, start_byte=0, end_byte=8)
            wrapper = body_module._BashParser(
                SimpleNamespace(parse=lambda _b: SimpleNamespace(root_node=big)), gap_nodes=3
            )
            parsed = wrapper.parse(b"a b c d\n")
            self.assertEqual(body_module._unrepaired_merge_hit(parsed, b"a b c d\n"), want)

    def test_repair_work_at_script_limit_has_absolute_bound(self) -> None:
        """Count bytes submitted to the Bash parser at and near the script size limit."""
        # The 10 s hook deadline was sized for five full-size parses.
        max_parser_bytes = 1310720
        stub_raw = b"# header\na=1 b=2 c=3 d=4 e=5 f=6 g=7 h=8 i=9\nx\n"
        with self.subTest(leg="stub-never-converges"):
            raw = stub_raw.ljust(body_module.MAX_SCRIPT_BYTES, b"\n")
            calls: list[bytes] = []
            parsed = body_module._BashParser(self._stub_gap_parser(calls)).parse(raw)
            self.assertLessEqual(sum(map(len, calls)), max_parser_bytes)
            self.assertEqual(parsed.refusal, body_module.REPAIR_BUDGET_REFUSAL)

        with self.subTest(leg="stub-round-cap"):
            raw = stub_raw.ljust(body_module.MAX_SCRIPT_BYTES // 4, b"\n")
            calls = []
            parsed = body_module._BashParser(self._stub_gap_parser(calls)).parse(raw)
            self.assertEqual(len(calls), 9)
            self.assertLessEqual(sum(map(len, calls)), max_parser_bytes)
            self.assertIsNotNone(body_module._unrepaired_merge_hit(parsed, raw))
            self.assertIsNone(parsed.refusal)

        with self.subTest(leg="real-parser-converges"):
            cached = bash_parser()
            self.assertIsInstance(cached, body_module._BashParser)
            calls = []

            def spy_parse(buf: bytes) -> object:
                """Record each buffer sent to the cached Bash parser."""
                calls.append(buf)
                return cached._parser.parse(buf)

            # The next command makes tree-sitter merge across assignment newlines.
            stanza = b"a=1 b=2\n:\n"
            raw = stanza * (body_module.MAX_SCRIPT_BYTES // len(stanza))
            parsed = body_module._BashParser(SimpleNamespace(parse=spy_parse)).parse(raw)
            self.assertIsNone(body_module._unrepaired_merge_hit(parsed, raw))
            self.assertLessEqual(len(calls), 2)
            self.assertLessEqual(sum(map(len, calls)), max_parser_bytes)
            self.assertNotEqual(calls[-1], raw)

    def test_scan_body_resets_repair_budget_per_inspection(self) -> None:
        """Reset repair bytes and gap-walk nodes on the cached wrapper per scan_body call."""
        cached = bash_parser()
        self.assertIsInstance(cached, body_module._BashParser)
        context = InspectionContext(self.root, False, [0], classify_script_words)
        with self.subTest(leg="probe-body"):
            head = "a=1 b=2\necho benign\n#"
            probe = head + "x" * (220000 - len(head) - 1) + "\n"
            fresh = body_module._BashParser(cached._parser)
            with patch.object(body_module, "_PARSERS", [fresh]):
                results = [
                    body_module.scan_body(probe, context, body_module.BodyBudget())[0]
                    for _ in range(6)
                ]
            for idx in range(6):
                self.assertEqual(results[idx], results[0])
                self.assertNotEqual(results[idx], body_module.REPAIR_BUDGET_REFUSAL)
        with self.subTest(leg="repair-bytes"):
            one_gap = "a=1 b=2\necho benign\n"
            fresh = body_module._BashParser(cached._parser, repair_bytes=len(one_gap.encode()))
            with patch.object(body_module, "_PARSERS", [fresh]):
                first = body_module.scan_body(one_gap, context, body_module.BodyBudget())[0]
                second = body_module.scan_body(one_gap, context, body_module.BodyBudget())[0]
            self.assertIsNone(first)
            self.assertIsNone(second)
        with self.subTest(leg="gap-nodes"):
            benign = "echo benign\n"
            measure = body_module._BashParser(cached._parser)
            with patch.object(body_module, "_PARSERS", [measure]):
                measured = body_module.scan_body(benign, context, body_module.BodyBudget())[0]
            self.assertIsNone(measured)
            nodes = measure._used_gap_nodes
            self.assertGreater(nodes, 0)
            fresh = body_module._BashParser(cached._parser, gap_nodes=nodes)
            with patch.object(body_module, "_PARSERS", [fresh]):
                first = body_module.scan_body(benign, context, body_module.BodyBudget())[0]
                second = body_module.scan_body(benign, context, body_module.BodyBudget())[0]
            self.assertIsNone(first)
            self.assertIsNone(second)

    def test_one_inspection_over_repair_budget_refuses(self) -> None:
        """Keep nested inline parses on one scan_body budget and refuse one byte below it."""
        cached = bash_parser()
        self.assertIsInstance(cached, body_module._BashParser)
        context = InspectionContext(self.root, False, [0], classify_script_words)
        script = "a=1 b=2\necho benign\n" + ("eval 'a=1 b=2\necho benign'\n" * 2)
        measure = body_module._BashParser(cached._parser)
        with (
            patch.object(body_module, "_PARSERS", [measure]),
            patch.object(body_module._BashParser, "reset_budget", lambda _s: None, create=True),
        ):
            measured = body_module.scan_body(script, context, body_module.BodyBudget())[0]
        self.assertIsNone(measured)
        total = measure._used_repair_bytes
        self.assertGreater(total, len(script.encode()))
        with self.subTest(leg="at-budget"):
            fresh = body_module._BashParser(cached._parser, repair_bytes=total)
            with patch.object(body_module, "_PARSERS", [fresh]):
                at_limit = body_module.scan_body(script, context, body_module.BodyBudget())[0]
            self.assertIsNone(at_limit)
        with self.subTest(leg="one-below"):
            fresh = body_module._BashParser(cached._parser, repair_bytes=total - 1)
            with patch.object(body_module, "_PARSERS", [fresh]):
                below = body_module.scan_body(script, context, body_module.BodyBudget())[0]
            self.assertEqual(below, body_module.REPAIR_BUDGET_REFUSAL)
