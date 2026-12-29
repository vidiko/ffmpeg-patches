# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Verify the HTML produced by the documentation environment's Markdown extensions."""

from pathlib import Path

import series


def main() -> None:
    """Require the title to remain literal cell text, with no attributes on the cell."""
    # Only the docs environment installs the Markdown renderer.
    import markdown  # noqa: PLC0415 - keep the module importable without site packages.

    root = Path(__file__).resolve().parent.parent
    data = series.read_contributions(root, series.Findings())
    for title in ("example {.example}", "example {data-example=value}", "example {onclick=value}"):
        entry = dict(data["contributions"][0], title=title)
        table = series.contributions_table({**data, "contributions": [entry]})
        rendered = markdown.markdown(table, extensions=["tables", "attr_list"])
        if f"<td>{title}</td>" not in rendered:
            raise series.SeriesError(f"title did not render as plain text: {title}")


if __name__ == "__main__":
    main()
