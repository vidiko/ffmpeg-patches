#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Run FFmpeg with the open-file limit that Vulkan validation requires.

    vulkan_validate_run.py [--need N] [--timeout SECONDS] -- FFMPEG [ARG]...

Khronos GPU-assisted validation creates hundreds of fences per queue and the
driver holds one file descriptor per fence, peaking at 2660 open descriptors on
a 600-frame H.264 Vulkan decode. Under the 1024 soft RLIMIT_NOFILE default of
systemd user units, validation runs exhaust descriptors and crash; see
https://github.com/KhronosGroup/Vulkan-ValidationLayers/issues/13849. This
runner raises the soft limit to the hard limit and refuses before FFmpeg starts
when the limit stays below the required descriptor count. The guard treats every
load of VK_LAYER_KHRONOS_validation as a validation run, because GPU-assisted
validation can be switched on by layer settings outside FFmpeg.

Exit status: the child's status (128 + signal number when a signal ended it),
2 on a usage error, 78 when RLIMIT_NOFILE stays below the need, 124 on timeout,
127 when the program cannot be started.
"""

from __future__ import annotations

import argparse
import math
import os
import subprocess  # nosec B404 - runner executes explicit caller argv without a shell.
import sys
from collections.abc import Mapping, Sequence

try:
    import resource
except ImportError:
    # Windows has no RLIMIT_NOFILE; callers emit a HISS-21 skip notice.
    resource = None  # type: ignore[assignment]

# 2660 to 2697 descriptors measured on an RTX 4090 (driver 620.85.02,
# 2026-12-06) whenever GPU-assisted validation runs.
NOFILE_NEED = 4096
ISSUE_URL = "https://github.com/KhronosGroup/Vulkan-ValidationLayers/issues/13849"
EXIT_USAGE = 2
EXIT_NOFILE = 78  # sysexits EX_CONFIG
EXIT_TIMEOUT = 124
EXIT_NOT_STARTED = 127
DEFAULT_TIMEOUT_S = 3600

VALIDATION_LAYER = "VK_LAYER_KHRONOS_validation"
LAYER_DEBUG_NAMES = frozenset({"validate", "printf", "practices"})
LAYER_DEBUG_LEVELS = frozenset({1, 2, 3})
SKIP_NO_RLIMIT_LINE = (
    "vulkan_validate_run: open-file guard skipped: no RLIMIT_NOFILE on this platform"
)


class NofileError(RuntimeError):
    """Raised when RLIMIT_NOFILE cannot reach the descriptor count needed."""


def _debug_loads_layer(value: str) -> bool:
    """Return True when an FFmpeg Vulkan debug= value loads the validation layer."""
    if value in LAYER_DEBUG_NAMES:
        return True
    try:
        level = int(value)
    except ValueError:
        return False
    return level in LAYER_DEBUG_LEVELS


def _is_vulkan_validation_device(spec: str) -> bool:
    """Return True when a -init_hw_device spec loads the Vulkan validation layer."""
    head, sep, tail = spec.partition(":")
    if not sep or head.partition("=")[0] != "vulkan":
        return False
    for opt in tail.split(","):
        key, eq, value = opt.partition("=")
        if not eq:
            continue
        if key == "debug" and _debug_loads_layer(value):
            return True
        if key == "layers" and VALIDATION_LAYER in value.split("+"):
            return True
    return False


def _glob_matches_layer(glob: str) -> bool:
    """Return True when one VK_LOADER_LAYERS_ENABLE glob matches the validation layer."""
    token = glob.strip().lower()
    if not token:
        return False
    if token in {"~all~", "~explicit~"}:
        return True
    layer = VALIDATION_LAYER.lower()
    if len(token) >= 2 and token.startswith("*") and token.endswith("*"):
        return token[1:-1] in layer
    if token.startswith("*"):
        return layer.endswith(token[1:])
    if token.endswith("*"):
        return layer.startswith(token[:-1])
    return token == layer


def _env_loads_layer(env: Mapping[str, str]) -> bool:
    """Check loader env vars; VK_LOADER_LAYERS_DISABLE is ignored and never lowers the guard."""
    instance_layers = env.get("VK_INSTANCE_LAYERS", "")
    if instance_layers and VALIDATION_LAYER in instance_layers.replace(";", ":").split(":"):
        return True
    enabled = env.get("VK_LOADER_LAYERS_ENABLE", "")
    return bool(enabled) and any(_glob_matches_layer(glob) for glob in enabled.split(","))


def validation_requested(argv: Sequence[str], env: Mapping[str, str] | None = None) -> bool:
    """Return True when argv or env loads the Vulkan validation layer."""
    for idx in range(len(argv) - 1):
        if argv[idx] == "-init_hw_device" and _is_vulkan_validation_device(argv[idx + 1]):
            return True
    return _env_loads_layer(os.environ if env is None else env)


def _nofile_message(soft: int, hard: int, need: int, detail: str = "") -> str:
    """Format the RLIMIT_NOFILE refusal message with values, issue URL and remedy."""
    prefix = f"{detail}; " if detail else ""
    return (
        f"{prefix}RLIMIT_NOFILE soft={soft} hard={hard} is below need={need} "
        f"({ISSUE_URL}); raise the hard limit with LimitNOFILE= in the systemd unit "
        f"or `ulimit -Hn` in the parent shell"
    )


def ensure_nofile(need: int = NOFILE_NEED) -> int:
    """Raise soft RLIMIT_NOFILE to hard and verify it meets need."""
    if resource is None:
        return 0
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft == resource.RLIM_INFINITY:
        return soft
    target = max(soft, need) if hard == resource.RLIM_INFINITY else hard
    if soft < target:
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
        except (OSError, ValueError) as exc:
            raise NofileError(_nofile_message(soft, hard, need, str(exc))) from exc
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < need:
        raise NofileError(_nofile_message(soft, hard, need))
    return soft


def guard_argv(
    argv: Sequence[str],
    need: int = NOFILE_NEED,
    env: Mapping[str, str] | None = None,
) -> None:
    """Ensure RLIMIT_NOFILE meets need when argv or env loads Vulkan validation."""
    if not validation_requested(argv, env=env):
        return
    ensure_nofile(need)
    if resource is None:
        print(SKIP_NO_RLIMIT_LINE, file=sys.stderr)


def _positive_int(raw: str) -> int:
    """Parse an integer option value that is at least 1."""
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid int value: {raw!r}") from exc
    if value < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return value


def _positive_float(raw: str) -> float:
    """Parse a finite float option value strictly greater than 0."""
    try:
        value = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid float value: {raw!r}") from exc
    if not (math.isfinite(value) and value > 0):
        raise argparse.ArgumentTypeError("must be > 0")
    return value


def _build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser for runner options before '--'."""
    parser = argparse.ArgumentParser(
        prog="vulkan_validate_run.py",
        usage="vulkan_validate_run.py [--need N] [--timeout SECONDS] -- FFMPEG [ARG]...",
        description=(__doc__ or "").splitlines()[0],
    )
    parser.add_argument("--need", type=_positive_int, default=NOFILE_NEED, metavar="N")
    parser.add_argument(
        "--timeout", type=_positive_float, default=DEFAULT_TIMEOUT_S, metavar="SECONDS"
    )
    return parser


def _parse_cli(argv: Sequence[str]) -> tuple[int, float, list[str]] | None:
    """Parse runner options and '--' separator, or return None on usage error."""
    parser = _build_parser()
    args_list = list(argv)
    if "--" not in args_list:
        parser.print_usage(sys.stderr)
        print("vulkan_validate_run.py: error: missing '--' before command", file=sys.stderr)
        return None
    sep = args_list.index("--")
    runner_argv = args_list[:sep]
    command = args_list[sep + 1 :]
    try:
        parsed = parser.parse_args(runner_argv)
    except SystemExit:
        return None
    if not command:
        parser.print_usage(sys.stderr)
        print("vulkan_validate_run.py: error: missing command after '--'", file=sys.stderr)
        return None
    return parsed.need, parsed.timeout, command


def main(argv: Sequence[str] | None = None) -> int:
    """Validate RLIMIT_NOFILE and execute the target command."""
    parsed = _parse_cli(sys.argv[1:] if argv is None else argv)
    if parsed is None:
        return EXIT_USAGE
    need, timeout, command = parsed
    try:
        ensure_nofile(need)
    except NofileError as exc:
        print(f"vulkan_validate_run: {exc}", file=sys.stderr)
        return EXIT_NOFILE
    if resource is None:
        print(SKIP_NO_RLIMIT_LINE, file=sys.stderr)
    try:
        completed = subprocess.run(  # nosec B603 - runner executes explicit user argv without shell.
            command,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(
            f"vulkan_validate_run: timeout after {timeout:g}s waiting for {command[0]}",
            file=sys.stderr,
        )
        return EXIT_TIMEOUT
    except OSError as exc:
        print(
            f"vulkan_validate_run: cannot start {command[0]}: {exc}",
            file=sys.stderr,
        )
        return EXIT_NOT_STARTED
    return 128 - completed.returncode if completed.returncode < 0 else completed.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
