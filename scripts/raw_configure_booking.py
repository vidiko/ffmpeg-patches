# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Pass one exact call of the stand-in review booking script without reading the script.

The call is `bash <script> --stand-in` with five plain words. The guard judges the command text,
the place of the script and the inherited startup environment, nothing else. It does not see
later edits of that script, the programs in the planning/bin folder the script puts on PATH,
which program PATH finds for `bash`, the variables of the program loader, or functions, aliases
and exports that only the shell of a client has.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

try:
    import pwd
except ImportError:  # Windows has no account database, so no call passes there.
    pwd = None  # type: ignore[assignment]

SCRIPT_BELOW_HOME = "dev/lusoris/praetor/tools/lanes/agy-outcome.sh"
# A home with a blank or a shell character would make bash run another file.
PLAIN_PATH = re.compile(r"/[A-Za-z0-9._/-]+")
# Repository, pull number, head, evidence file and reviewer id; no word starts with a dash.
PLAIN_WORDS = re.compile(r"(?: [A-Za-z0-9/][A-Za-z0-9._/-]*){5}")
STARTUP_NAMES = frozenset({"BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS"})


def booking_script() -> Path | None:
    """Return the script path below the home of the account database; HOME is not read."""
    if pwd is None:
        return None
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir) / SCRIPT_BELOW_HOME
    except KeyError:
        return None


def _starts_clean() -> bool:
    """Return True when the environment hands bash no startup file, shell option or function."""
    return not any(name in STARTUP_NAMES or name.startswith("BASH_FUNC_") for name in os.environ)


def is_booking_call(command: str) -> bool:
    """Return True only for the one literal call of the script file at its own place."""
    script = booking_script()
    if script is None or PLAIN_PATH.fullmatch(str(script)) is None:
        return False
    start = f"bash {script} --stand-in"
    return (
        command.startswith(start)
        and PLAIN_WORDS.fullmatch(command, len(start)) is not None
        and _starts_clean()
        and script.is_file()
        and script.resolve() == script
    )
