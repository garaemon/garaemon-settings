"""Tests for rendering a diff as unified and side-by-side tables.

Run with: uv run --project <skill_dir> -m unittest discover -s scripts -t scripts
"""

from __future__ import annotations

import unittest

from diff_table import (
    DiffLine,
    LineDecoration,
    SplitRow,
    TableHunk,
    decorate_nothing,
    pair_split_rows,
    parse_unified_diff,
    render_code_row,
    render_hunked_table,
)
from walkthrough_test_fixtures import SAMPLE_DIFF


def build_paired_lines() -> list[DiffLine]:
    kinds = ["delete", "add", "delete", "add"]
    return [DiffLine(kind=kind, old_line=None, new_line=None, text=kind) for kind in kinds]


class PairSplitRowsTest(unittest.TestCase):
    def pair_sample(self) -> list[SplitRow]:
        lines = parse_unified_diff(SAMPLE_DIFF)
        return pair_split_rows(lines, list(range(len(lines))))

    def test_should_pair_context_line_with_itself(self) -> None:
        self.assertEqual(self.pair_sample()[0], SplitRow(left=0, right=0))

    def test_should_pair_deletion_with_following_addition(self) -> None:
        self.assertEqual(self.pair_sample()[1], SplitRow(left=1, right=2))

    def test_should_leave_left_empty_beside_extra_addition(self) -> None:
        self.assertEqual(self.pair_sample()[2], SplitRow(left=None, right=3))

    def test_should_leave_right_empty_beside_deletion_without_addition(self) -> None:
        self.assertEqual(self.pair_sample()[4], SplitRow(left=5, right=None))

    def test_should_restart_pairing_after_additions(self) -> None:
        rows = pair_split_rows(build_paired_lines(), [0, 1, 2, 3])

        self.assertEqual(rows, [SplitRow(left=0, right=1), SplitRow(left=2, right=3)])


class RenderCodeRowTest(unittest.TestCase):
    def test_should_name_the_line_by_its_numbers(self) -> None:
        row = render_code_row(DiffLine(kind="add", old_line=None, new_line=4, text="x"), LineDecoration())

        self.assertIn(' data-new="4">', row)

    def test_should_place_the_decoration_after_the_numbers(self) -> None:
        decoration = LineDecoration(attributes=' data-steps="1"', mark="?", extra_class=" has-note")

        row = render_code_row(DiffLine(kind="context", old_line=3, new_line=4, text="x"), decoration)

        self.assertTrue(row.startswith('<tr class="line context has-note" data-old="3" data-new="4" data-steps="1">'))

    def test_should_escape_the_code(self) -> None:
        row = render_code_row(DiffLine(kind="add", old_line=None, new_line=1, text="<b>"), LineDecoration())

        self.assertIn('<td class="code">&lt;b&gt;</td>', row)


class RenderHunkedTableTest(unittest.TestCase):
    def test_should_fold_a_hunk_behind_its_label(self) -> None:
        lines = parse_unified_diff(SAMPLE_DIFF)

        table = render_hunked_table(lines, [TableHunk(indexes=(0, 1), fold_label="Show 1 line")], decorate_nothing)

        self.assertIn('aria-expanded="false">Show 1 line</button>', table)

    def test_should_show_a_hunk_without_a_label(self) -> None:
        lines = parse_unified_diff(SAMPLE_DIFF)

        table = render_hunked_table(lines, [TableHunk(indexes=(0, 1))], decorate_nothing)

        self.assertNotIn("hunk-toggle", table)


if __name__ == "__main__":
    unittest.main()
