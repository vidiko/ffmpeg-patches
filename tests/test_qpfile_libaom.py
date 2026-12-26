# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""The -qpfile patch keeps libaom before 3.13.0 building.

aom_roi_map has the members the libaom adapter fills (enabled, skip, ref_frame
and others) from libaom 3.13.0 on, so the code that names them must compile only
when configure found them.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Looked up by subject, so a renumbered series still finds it.
SUBJECT = "libavcodec-unified-qpfile-across-libx264-libsvtav1-l"
GUARD = "HAVE_STRUCT_AOM_ROI_MAP_REF_FRAME"
CHECK = 'enabled libaom            && check_struct aom/aomcx.h "struct aom_roi_map" ref_frame'
# Names that exist, or have the needed members, only in libaom 3.13.0 or newer, and the
# helpers and the variable that only the guarded code defines and uses.
ROI_USE = re.compile(
    r"\baom_roi_map_t\b|\bAOME_SET_ROI_MAP,|\broi->|&roi\b"
    r"|\bqpfile_aom_\w+\(|\bload_qpfile\(|^    int res;$"
)


def added_lines(patch: str, path: str) -> list[str]:
    """The lines PATCH adds to PATH, in order."""
    lines: list[str] = []
    inside = False
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{path}")
        elif inside and line.startswith("+") and not line.startswith("+++ "):
            lines.append(line[1:])
    return lines


def compiled(lines: list[str], *, guard: bool) -> list[str]:
    """The lines that remain when GUARD has the given value.

    Only blocks on GUARD are decided; the added lines may use no other #if.
    """
    kept: list[str] = []
    keep: bool | None = None
    for line in lines:
        if line.startswith("#if"):
            if line != f"#if {GUARD}" or keep is not None:
                raise ValueError(f"unexpected condition: {line}")
            keep = guard
        elif line.startswith("#else"):
            keep = not keep
        elif line.startswith("#endif"):
            keep = None
        elif keep is not False:
            kept.append(line)
    if keep is not None:
        raise ValueError("#if without #endif")
    return kept


def without_block(lines: list[str], number: int) -> list[str]:
    """LINES with the conditions of one guarded block, counted from 0, removed."""
    kept: list[str] = []
    block = -1
    for line in lines:
        block += line.startswith("#if")
        if block != number or not line.startswith("#"):
            kept.append(line)
    return kept


class QpfileLibaom(unittest.TestCase):
    """The added lines of the patch, with and without the new aom_roi_map."""

    def setUp(self) -> None:
        """Read the lines the patch adds to libaomenc.c."""
        found = list((ROOT / "patches").glob(f"[0-9][0-9][0-9][0-9]-{SUBJECT}.patch"))
        self.assertEqual(len(found), 1, found)
        self.patch = found[0].read_text(encoding="utf-8")
        self.encoder = added_lines(self.patch, "libavcodec/libaomenc.c")

    def test_configure_looks_for_the_new_member(self) -> None:
        """Require the check for the member libaom 3.13.0 added."""
        self.assertIn(CHECK, added_lines(self.patch, "configure"))

    def test_configure_writes_the_result(self) -> None:
        """Require the TYPES_LIST entry that defines the macro."""
        # Without this entry config.h never defines the macro and every libaom is refused.
        self.assertIn(
            "    " + GUARD.removeprefix("HAVE_").lower(), added_lines(self.patch, "configure")
        )

    def test_old_libaom_compiles_no_roi_code(self) -> None:
        """Find no region map code outside the guard."""
        left = [line for line in compiled(self.encoder, guard=False) if ROI_USE.search(line)]
        self.assertEqual(left, [])

    def test_old_libaom_refuses_the_option(self) -> None:
        """Refuse -qpfile and name the needed version."""
        old = "\n".join(compiled(self.encoder, guard=False))
        self.assertIn("-qpfile needs libaom 3.13.0 or newer", old)
        self.assertIn("return AVERROR(ENOSYS);", old)

    def test_new_libaom_sends_the_map(self) -> None:
        """Send the region map when the member exists."""
        new = "\n".join(compiled(self.encoder, guard=True))
        self.assertIn("AOME_SET_ROI_MAP,", new)
        self.assertNotIn("needs libaom 3.13.0 or newer.\\n", new)

    def test_unguarded_use_is_found(self) -> None:
        """Detect the region map code once the guard of any one block is removed."""
        blocks = self.encoder.count(f"#if {GUARD}")
        self.assertGreater(blocks, 0)
        for number in range(blocks):
            with self.subTest(block=number):
                bare = compiled(without_block(self.encoder, number), guard=False)
                self.assertTrue([line for line in bare if ROI_USE.search(line)])

    def test_other_conditions_are_refused(self) -> None:
        """Refuse other conditions and a block that never ends."""
        for lines in (["#if CONFIG_X", "#endif"], [f"#if {GUARD}", "x"]):
            with self.subTest(lines=lines), self.assertRaises(ValueError):
                compiled(lines, guard=True)


if __name__ == "__main__":
    unittest.main()
