# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Check the empty FATE reference allow-list against generated shell commands."""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404 - generated fixture commands run in sh with local stubs.
import tempfile
import unittest
from collections.abc import Callable, Mapping
from itertools import product
from pathlib import Path

from scripts import upstream_lint, upstream_lint_fate_refs
from scripts.upstream_lint_fate_refs import accepted, findings

FIXTURE = Path(__file__).parent / "fixtures/fate_refs/real_forms.mak"
EXIT_FIXTURE = FIXTURE.with_name("real_exit_forms.mak")
FUNCTIONS = frozenset({"run", "ffmpeg", "run_with_patched_temp"})
STATUSES = (0, 1, 69)
EQ_69 = "; test $$? -eq 69"
EQ_ZERO = "; test $$? -eq 0"
NE_ZERO = "; test $$? -ne 0"
EXIT_TESTS = (EQ_69, "; test $$? -eq 1", EQ_ZERO, NE_ZERO)
RUN_HEADS = ("run tests/api/x$(EXESUF)", "run libswresample/tests/y$(EXESUF)")
DIRECT_HEADS = (
    *RUN_HEADS,
    "ffmpeg -i $(TARGET_SAMPLES)/a.mkv -f null -",
    "ffprobe -i x",
    "run_with_patched_temp a b",
    "$(TARGET_PATH)/tests/z -n 3",
)
WRAPPED_HEADS = (
    "! ffmpeg -i x",
    "exec ffmpeg -i x",
    "exit 0",
    "( ffmpeg -i x )",
    "{ ffmpeg -i x; }",
    "time ffmpeg -i x",
    "true",
)
PLAIN_TAILS = ("", " -n 3")
QUOTED_TAILS = (" 'a;b'", ' "a|b"', r" a\;b")
ENDINGS = ("", *EXIT_TESTS, " || true", "; true", " | cat", " && true", " &", " # c")
STUB_FILES = (
    "tests/api/x",
    "libswresample/tests/y",
    "tests/z",
    "libswresample/tests/swresample_resample_realloc",
    "ffmpeg",
    "ffprobe",
)
MAKE_TOKEN = re.compile(r"\$\$|\$\(([A-Za-z0-9_]+)\)")
REAL_ASSIGNMENTS = (
    ("fate-filter-overlay_yuv420_yuva420", "FILTER"),
    ("fate-flac-16-fixed", "OPTS"),
    ("fate-utvideoenc_rgba_left", "OPTS"),
)


def _expand(command: str, values: Mapping[str, str]) -> str:
    """Expand fixture make placeholders before passing the command to the shell."""

    def replace(token: re.Match[str]) -> str:
        """Return the shell dollar or the value of one known make variable."""
        name = token[1]
        if name is None:
            return "$"
        if name not in values:
            raise ValueError(f"unknown make variable {name}")
        return values[name]

    return MAKE_TOKEN.sub(replace, command)


def shell_verdict(command: str, variables: Mapping[str, str]) -> dict[int, int]:
    """Return real shell exit statuses for each controlled program exit status."""
    prelude = 'run() { "$@"; }\n' + "".join(
        f'{name}() {{ return "$STUB"; }}\n' for name in sorted(FUNCTIONS - {"run"})
    )
    with tempfile.TemporaryDirectory() as scratch:
        directory = Path(scratch)
        values = {
            **variables,
            "EXESUF": "",
            "PROGSSUF": "",
            "TARGET_PATH": scratch,
            "TARGET_SAMPLES": scratch,
        }
        expanded = _expand(command, values)
        for name in STUB_FILES:
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('#!/bin/sh\nexit "$STUB"\n', encoding="utf-8")
            path.chmod(0o700)
        search_path = os.environ.get("PATH", os.defpath)
        env = {**os.environ, "PATH": f"{scratch}{os.pathsep}{search_path}"}
        results = {}
        for status in STATUSES:
            result = subprocess.run(  # nosec B603 B607 - controlled shell forms and stub files.
                ["sh", "-c", prelude + expanded],
                cwd=directory,
                env={**env, "STUB": str(status)},
                capture_output=True,
                check=False,
                timeout=10,
            )
            results[status] = result.returncode
        return results


def expected_statuses(command: str) -> frozenset[int]:
    """Return the program statuses that a form intends to treat as success."""
    match = re.search(r"; test \$\$\? -eq ([0-9]+)\s*$", command)
    if match is not None:
        return frozenset({int(match[1])})
    if command.rstrip().endswith(NE_ZERO):
        return frozenset({1, 69})
    return frozenset({0})


def generated_forms() -> list[str]:
    """Cross command heads, arguments and endings within the shell run budget."""
    tables = (
        product((*DIRECT_HEADS, *WRAPPED_HEADS), PLAIN_TAILS, ENDINGS),
        product(DIRECT_HEADS, QUOTED_TAILS, ("", *EXIT_TESTS)),
        product(RUN_HEADS, (" a|cat",), ("",)),
        product(DIRECT_HEADS, (" || true", " # c", " | cat"), (EQ_69,)),
    )
    return ["".join(parts) for table in tables for parts in table]


def _unsafe_verdict(command: str, variables: Mapping[str, str]) -> dict[int, int] | None:
    """Return the shell results only when successful statuses differ from the intent."""
    verdict = shell_verdict(command, variables)
    succeeded = {status for status, exit_code in verdict.items() if exit_code == 0}
    return verdict if succeeded != expected_statuses(command) else None


def _violations(checker: Callable[[str], bool]) -> dict[str, dict[int, int]]:
    """Collect all generated commands that the checker accepts but the shell disproves."""
    violations = {}
    for form in generated_forms():
        if checker(form) and (verdict := _unsafe_verdict(form, {})) is not None:
            violations[form] = verdict
    return violations


def _file_commands(source: str) -> dict[str, list[str]]:
    """Collect the command texts from a parsed FATE makefile."""
    return upstream_lint._fate_file_commands(upstream_lint._fate_parse(source))


def _target_value(source: str, target: str, name: str) -> str:
    """Read one target-specific assignment from the controlled fixture."""
    match = re.search(rf"^{re.escape(target)}:\s+{name} = (.+)$", source, re.MULTILINE)
    if match is None:
        raise ValueError(f"missing fixture assignment for {target}: {name}")
    return match[1]


@unittest.skipIf(shutil.which("sh") is None, "POSIX sh is required for the shell oracle")
class FateRefsFormsTest(unittest.TestCase):
    """Exercise the checker with generated forms and captured FFmpeg commands."""

    maxDiff = None

    def test_accepted_forms_are_safe(self) -> None:
        """Report all accepted forms whose real shell exit statuses violate their intent."""
        self.assertEqual(_violations(lambda form: accepted(form, FUNCTIONS)), {})

    def test_safe_baseline_forms_are_accepted(self) -> None:
        """Keep the five baseline forms accepted and exclude explicit success checks."""
        cases = (
            ("run tests/api/x$(EXESUF)", FUNCTIONS),
            ("run libswresample/tests/y$(EXESUF) -n 3", FUNCTIONS),
            (f"ffmpeg -i $(TARGET_SAMPLES)/a.mkv -f null -{EQ_69}", FUNCTIONS),
            # Match the synthetic ffprobe function in the existing FATE_RUN fixture.
            (f"ffprobe -i x{NE_ZERO}", FUNCTIONS | {"ffprobe"}),
            (f"$(TARGET_PATH)/tests/z -n 3{NE_ZERO}", FUNCTIONS),
        )
        self.assertEqual([form for form, functions in cases if not accepted(form, functions)], [])
        self.assertEqual(
            [
                form
                for form in generated_forms()
                if form.endswith(EQ_ZERO) and accepted(form, FUNCTIONS)
            ],
            [],
        )

    def test_property_catches_a_planted_accept_all_checker(self) -> None:
        """Make sure the same property detects status masking and negation."""
        violations = _violations(lambda _form: True)
        self.assertIn("run tests/api/x$(EXESUF) || true", violations)
        self.assertIn(f"! ffmpeg -i x{EQ_69}", violations)

    def test_real_ffmpeg_forms(self) -> None:
        """Check the three captured empty-reference commands and replay the accepted two."""
        commands = _file_commands(FIXTURE.read_text(encoding="utf-8"))
        empty_refs = ("ffmpeg-error-rate-fail", "ffmpeg-error-rate-pass", "swr-resample-realloc")
        reports = findings(empty_refs, commands, FUNCTIONS)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0].startswith("fate-ffmpeg-error-rate-pass: empty reference, but "))
        for target in ("fate-ffmpeg-error-rate-fail", "fate-swr-resample-realloc"):
            for command in commands[target]:
                with self.subTest(target=target, command=command):
                    self.assertIsNone(_unsafe_verdict(command, {}))

    def test_real_exit_status_forms_stay_accepted(self) -> None:
        """Keep all captured FFmpeg exit-status commands accepted after expansion."""
        commands = _file_commands(EXIT_FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(sum(map(len, commands.values())), 13)
        for option in ("skip_threshold", "skip_factor"):
            target = f"fate-mpeg2-seq-end-{option.replace('_', '-')}"
            self.assertIn(f"-{option}", commands[target][0].split())
        for target, variants in commands.items():
            for command in variants:
                with self.subTest(target=target, command=command):
                    self.assertTrue(accepted(command, FUNCTIONS))
                    names = {name for name in MAKE_TOKEN.findall(command) if name}
                    self.assertLessEqual(names, upstream_lint_fate_refs.HARNESS_VARIABLES)

    def test_variable_values_are_expanded_before_the_check(self) -> None:
        """Require findings for unsafe assignments and preserve the intent of accepted values."""
        fixture = FIXTURE.read_text(encoding="utf-8")
        source = fixture + "".join(
            f"{target}: CMD = run tests/api/x$(EXESUF) $({name})\n"
            for target, name in REAL_ASSIGNMENTS
        )
        commands = _file_commands(source)
        for target, name in REAL_ASSIGNMENTS:
            values = {name: _target_value(fixture, target, name)}
            for command in commands[target]:
                if accepted(command, FUNCTIONS):
                    self.assertIsNone(_unsafe_verdict(command, values), target)

        target_assignment = (
            "fate-a: ARGS = ; true\nfate-a: CMD = run tests/api/x$(EXESUF) $(ARGS)\n"
        )
        both_scopes = (
            "ARGS = || true\n"
            + target_assignment
            + "fate-b: CMD = run tests/api/x$(EXESUF) $(ARGS)\n"
        )
        for reference in ("$(ARGS)", "${ARGS}"):
            with self.subTest(reference=reference):
                unsafe_commands = _file_commands(both_scopes.replace("$(ARGS)", reference))
                self.assertEqual(set(unsafe_commands), {"fate-a", "fate-b"})
                reports = findings(("a", "b"), unsafe_commands, FUNCTIONS)
                self.assertEqual([item.split(":", 1)[0] for item in reports], ["fate-a", "fate-b"])
                self.assertEqual(unsafe_commands["fate-a"], ["run tests/api/x$(EXESUF) ; true"])
                self.assertEqual(unsafe_commands["fate-b"], ["run tests/api/x$(EXESUF) || true"])
        target_commands = _file_commands(target_assignment)
        self.assertEqual(set(target_commands), {"fate-a"})
        target_reports = findings(("a",), target_commands, FUNCTIONS)
        self.assertEqual([item.split(":", 1)[0] for item in target_reports], ["fate-a"])
