# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Keep Forgejo cleanup independent of shell wrappers on PATH."""

from __future__ import annotations

import os
import re
from unittest.mock import patch

from scripts.raw_configure_files import _PATH_PROGRAMS
from tests.raw_configure_support import ROOT, RawConfigureGuardBase

FORGEJO = ROOT / "scripts" / "ffmpeg-forgejo"
RM_WORD = re.compile(r"(?<![\w./-])(?:[\w./-]*/)?rm(?![\w./-])")


class ForgejoRmPathTest(RawConfigureGuardBase):
    """Inspect cleanup commands with an unparseable shell wrapper first on PATH."""

    def setUp(self) -> None:
        """Plant the guard's malformed case pattern in a user-owned executable."""
        super().setUp()
        _PATH_PROGRAMS.clear()
        self.addCleanup(_PATH_PROGRAMS.clear)
        wrapper = self.root / "rm"
        wrapper.write_text(
            "#!/bin/sh\ncase x in [a]\\(*) bash inner.sh ;; esac\n", encoding="utf-8"
        )
        wrapper.chmod(0o755)
        self.enterContext(patch.dict(os.environ, {"PATH": f"{self.root}{os.pathsep}{os.defpath}"}))
        self.guard_env = {"PATH": os.environ["PATH"], "LC_ALL": "C.UTF-8"}

    def test_refuses_plain_rm(self) -> None:
        """Keep refusing scripts that resolve the malformed wrapper through PATH."""
        script = self.root / "cleanup.sh"
        script.write_text("#!/bin/sh\nrm -f x\n", encoding="utf-8")
        (result,) = self._assert_refused(((f"sh {script}", self.root),), env=self.guard_env)
        self.assertIn("unparsable shell text naming a command", result.stderr)

    def test_allows_forgejo(self) -> None:
        """Allow the real Forgejo helper under the same shadowed PATH."""
        self._assert_allowed(((f"{FORGEJO} --help", ROOT),), env=self.guard_env)

    def test_fixed_rm_path(self) -> None:
        """Require /bin/rm at every cleanup site, including quoted traps."""
        words = RM_WORD.findall(FORGEJO.read_text(encoding="utf-8"))
        self.assertEqual(set(words), {"/bin/rm"})

    def test_rm_word_boundaries(self) -> None:
        """Count trap commands and alternate paths while ignoring similar words."""
        source = """trap 'rm -f x' EXIT; /bin/rm -f y; /usr/bin/rm z; rmdir perm --rm"""
        self.assertEqual(RM_WORD.findall(source), ["rm", "/bin/rm", "/usr/bin/rm"])
