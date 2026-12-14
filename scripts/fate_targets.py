#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""List the no-sample FATE targets selected by upstream's default fate set."""

from __future__ import annotations

import argparse
import subprocess  # nosec B404 - fixed make argv, no shell, explicit timeout.
import sys

MAKE_TIMEOUT_SECONDS = 60


def main(argv: list[str] | None = None) -> int:
    """Print FATE targets in make's order or report a listing error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build_dir", help="configured FFmpeg build directory")
    args = parser.parse_args(argv)
    command = ["make", "-s", "-C", args.build_dir, "fate-list", "FATE_HW-yes="]

    try:
        result = subprocess.run(  # nosec B603 B607 - fixed make command with explicit argv.
            command, capture_output=True, check=True, text=True, timeout=MAKE_TIMEOUT_SECONDS
        )
    except subprocess.CalledProcessError as error:
        detail = error.stderr.strip()
        print(f"make fate-list failed (exit {error.returncode}): {detail}", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print(f"make fate-list timed out after {MAKE_TIMEOUT_SECONDS} seconds", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"could not run make fate-list: {error}", file=sys.stderr)
        return 1

    targets: dict[str, None] = {}
    lines = result.stdout.splitlines()
    for index in range(len(lines)):
        line = lines[index]
        if line.startswith("fate-"):
            targets[line] = None
    if not targets:
        print("make fate-list listed no FATE target", file=sys.stderr)
        return 1

    print("\n".join(targets))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
