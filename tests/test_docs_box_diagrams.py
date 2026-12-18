# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Box diagrams drawn with box-drawing characters keep their right edge straight.

A line edited inside a box (a longer path, a new word) pushes its `│` out of
line with the box's `┐`, and the diagram renders crooked on GitHub and on the
documentation site. Every row between a `┌…┐` and its `└…┘` must end at the
column of the `┐`.
"""

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
PAGES = sorted(
    p.relative_to(REPO_ROOT).as_posix() for p in (REPO_ROOT / "docs").rglob("*.md")
)


def _misaligned(text: str) -> list[str]:
    found = []
    lines = text.splitlines()
    in_code = False
    for n, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if not in_code:
            continue
        start = 0
        while (left := line.find("┌", start)) != -1:
            right = line.find("┐", left)
            if right == -1:
                break
            for k in range(n + 1, len(lines)):
                row = lines[k]
                if len(row) <= left or row[left] not in "│└├":
                    break
                if row[left] == "└":
                    if len(row) <= right or row[right] != "┘":
                        found.append(
                            f"line {k + 1}: bottom edge ends off the box's right edge"
                        )
                    break
                if len(row) <= right or row[right] not in "│┤":
                    found.append(f"line {k + 1}: {row.strip()[:60]}")
            start = right + 1
    return found


def test_the_checker_flags_a_crooked_box():
    crooked = "```\n┌────┐\n│ ok │\n│ too long │\n└────┘\n```\n"
    assert _misaligned(crooked) == ["line 4: │ too long │"]
    assert _misaligned(crooked.replace("│ too long │\n", "")) == []


@pytest.mark.parametrize("page", PAGES)
def test_box_diagrams_are_aligned(page):
    assert _misaligned((REPO_ROOT / page).read_text(encoding="utf-8")) == [], page
