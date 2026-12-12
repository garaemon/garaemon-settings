"""Render a file's diff as a unified and a side-by-side table.

The walkthrough page and the review session page both show code this way:
a unified table and a split table of the same lines, of which the page
shows one. Folded hunks, gap rows between runs, and the pairing of deleted
lines with the added lines that replace them live here. What a page adds to
a line, such as colors, note marks and data attributes, comes in through a
LineDecoration, so this module knows nothing about either page.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import zip_longest

from render_review import escape_html

HUNK_HEADER_PATTERN = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
LINE_KIND_BY_PREFIX = {" ": "context", "+": "add", "-": "delete"}
SIGN_BY_LINE_KIND = {"context": "", "add": "+", "delete": "-"}
CODE_TABLE_COLUMN_COUNT = 6
SPLIT_TABLE_COLUMN_COUNT = 2
UNIFIED_VIEW = "unified"
OLD_SIDE = "old"
NEW_SIDE = "new"


@dataclass(frozen=True)
class DiffLine:
    """One line of a file as the range left it.

    kind is "context", "add" or "delete". A deleted line has no new_line and an
    added line has no old_line; line numbers start at 1.
    """

    kind: str
    old_line: int | None
    new_line: int | None
    text: str


@dataclass(frozen=True)
class LineDecoration:
    """What a page adds to one rendered line.

    attributes is extra HTML after data-old and data-new, already escaped,
    with a leading space. tones_html fills the color cell, mark the marker
    cell, and extra_class (with a leading space) joins the line's classes.
    """

    attributes: str = ""
    tones_html: str = ""
    mark: str = ""
    extra_class: str = ""


# Returns the decoration of the line at an index, as seen in a view:
# UNIFIED_VIEW, or OLD_SIDE or NEW_SIDE of a split row.
Decorate = Callable[[int, str], LineDecoration]


def decorate_nothing(index: int, view: str) -> LineDecoration:
    """Return an empty decoration, for a page that adds nothing to its lines."""
    return LineDecoration()


@dataclass(frozen=True)
class SplitRow:
    """One row of a side-by-side diff: indexes of the old-side and new-side lines.

    A context line fills both sides with the same index; None leaves a side empty.
    """

    left: int | None
    right: int | None


@dataclass(frozen=True)
class TableHunk:
    """A run of adjacent shown lines; fold_label, when set, folds it behind a button."""

    indexes: tuple[int, ...]
    fold_label: str | None = None


def split_git_lines(text: str) -> list[str]:
    """Return the lines of text as git counts them: ended by "\n" and nothing else.

    str.splitlines also breaks at form feeds, lone carriage returns and other
    separators, which would number a file's lines differently from git. A
    "\r" before the "\n" stays in the line.
    """
    lines = text.split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def parse_unified_diff(diff_text: str) -> list[DiffLine]:
    """Return the numbered lines of a one-file unified diff.

    Everything before the first hunk header is dropped, as is the
    "\\ No newline at end of file" marker.
    """
    lines: list[DiffLine] = []
    old_line = 0
    new_line = 0
    is_inside_hunk = False
    for raw_line in split_git_lines(diff_text):
        header_match = HUNK_HEADER_PATTERN.match(raw_line)
        if header_match:
            old_line, new_line = int(header_match.group(1)), int(header_match.group(2))
            is_inside_hunk = True
            continue
        kind = LINE_KIND_BY_PREFIX.get(raw_line[:1]) if is_inside_hunk else None
        if kind is None:
            continue
        lines.append(
            DiffLine(
                kind=kind,
                old_line=None if kind == "add" else old_line,
                new_line=None if kind == "delete" else new_line,
                text=raw_line[1:],
            )
        )
        old_line += kind != "add"
        new_line += kind != "delete"
    return lines


def build_context_lines(file_text: str) -> list[DiffLine]:
    """Return the lines of a file the range did not change."""
    return [
        DiffLine(kind="context", old_line=number, new_line=number, text=text)
        for number, text in enumerate(split_git_lines(file_text), start=1)
    ]


def format_line_number(number: int | None) -> str:
    """Return a line number for a gutter cell, blank on the side that lacks the line."""
    return "" if number is None else str(number)


def format_code_text(text: str) -> str:
    """Return a code line for display, without the "\r" a CRLF file leaves on it."""
    return text[:-1] if text.endswith("\r") else text


def render_line_number_attributes(line: DiffLine) -> str:
    """Return the data-old and data-new attributes a page script finds a line by."""
    attributes = ""
    if line.old_line is not None:
        attributes += f' data-old="{line.old_line}"'
    if line.new_line is not None:
        attributes += f' data-new="{line.new_line}"'
    return attributes


def render_code_row(line: DiffLine, decoration: LineDecoration) -> str:
    """Return one code line as a row of the unified table."""
    return (
        f'<tr class="line {line.kind}{decoration.extra_class}"'
        f"{render_line_number_attributes(line)}{decoration.attributes}>"
        f'<td class="tones">{decoration.tones_html}</td>'
        f'<td class="num">{format_line_number(line.old_line)}</td>'
        f'<td class="num">{format_line_number(line.new_line)}</td>'
        f'<td class="mark">{decoration.mark}</td>'
        f'<td class="sign">{SIGN_BY_LINE_KIND[line.kind]}</td>'
        f'<td class="code">{escape_html(format_code_text(line.text))}</td>'
        "</tr>"
    )


def render_split_half(line: DiffLine | None, side: str, decoration: LineDecoration) -> str:
    """Return one side of a split row, or an empty filler when that side has no line."""
    if line is None:
        return '<td class="half filler"></td>'
    number = line.old_line if side == OLD_SIDE else line.new_line
    return (
        f'<td class="line half {side} {line.kind}{decoration.extra_class}"'
        f"{render_line_number_attributes(line)}{decoration.attributes}>"
        f'<span class="tones">{decoration.tones_html}</span>'
        f'<span class="num">{format_line_number(number)}</span>'
        f'<span class="mark">{decoration.mark}</span>'
        f'<span class="sign">{SIGN_BY_LINE_KIND[line.kind]}</span>'
        f'<span class="code">{escape_html(format_code_text(line.text))}</span></td>'
    )


def render_split_row(row: SplitRow, lines: Sequence[DiffLine], decorate: Decorate) -> str:
    """Return one aligned row of the side-by-side table."""
    left = render_split_half(
        lines[row.left] if row.left is not None else None, OLD_SIDE,
        decorate(row.left, OLD_SIDE) if row.left is not None else LineDecoration(),
    )
    right = render_split_half(
        lines[row.right] if row.right is not None else None, NEW_SIDE,
        decorate(row.right, NEW_SIDE) if row.right is not None else LineDecoration(),
    )
    return f'<tr class="split-row">{left}{right}</tr>'


def pair_split_rows(lines: Sequence[DiffLine], indexes: Sequence[int]) -> list[SplitRow]:
    """Return the side-by-side rows of the given lines.

    A run of deletions pairs row by row with the run of additions that
    follows it; the shorter run leaves its side empty.
    """
    rows: list[SplitRow] = []
    deletions: list[int] = []
    additions: list[int] = []

    def flush() -> None:
        rows.extend(SplitRow(left=left, right=right) for left, right in zip_longest(deletions, additions))
        deletions.clear()
        additions.clear()

    for index in indexes:
        kind = lines[index].kind
        if kind == "delete":
            if additions:
                flush()
            deletions.append(index)
        elif kind == "add":
            additions.append(index)
        else:
            flush()
            rows.append(SplitRow(left=index, right=index))
    flush()
    return rows


def split_runs(indexes: Sequence[int]) -> list[list[int]]:
    """Return the indexes cut into runs of adjacent numbers."""
    runs: list[list[int]] = []
    for index in indexes:
        if runs and runs[-1][-1] + 1 == index:
            runs[-1].append(index)
        else:
            runs.append([index])
    return runs


def render_gap_row(column_count: int) -> str:
    """Return the row that marks lines left out between two shown runs."""
    return f'<tr class="gap"><td colspan="{column_count}"></td></tr>'


def is_one_sided(rows: Sequence[SplitRow]) -> bool:
    """Return whether every row leaves the same side empty, as in an added file."""
    return all(row.left is None for row in rows) or all(row.right is None for row in rows)


def render_both_tables(unified: str, split: str, is_block_one_sided: bool) -> str:
    """Return the unified and the side-by-side table of one block; the page shows one.

    A one-sided block keeps its unified table even in split view, because
    half of the split table would stay empty.
    """
    scroll_class = "scroll one-sided" if is_block_one_sided else "scroll"
    return (
        f'<div class="{scroll_class}"><table class="diff unified">\n{unified}\n</table>'
        f'<table class="diff split"><colgroup><col><col></colgroup>\n{split}\n</table></div>'
    )


def render_code_table(lines: Sequence[DiffLine], indexes: Sequence[int], decorate: Decorate) -> str:
    """Return the chosen lines as unified and split tables, gap rows between runs."""
    unified_rows: list[str] = []
    split_rows: list[str] = []
    paired: list[SplitRow] = []
    for position, run in enumerate(split_runs(indexes)):
        if position:
            unified_rows.append(render_gap_row(CODE_TABLE_COLUMN_COUNT))
            split_rows.append(render_gap_row(SPLIT_TABLE_COLUMN_COUNT))
        unified_rows.extend(render_code_row(lines[index], decorate(index, UNIFIED_VIEW)) for index in run)
        run_rows = pair_split_rows(lines, run)
        paired.extend(run_rows)
        split_rows.extend(render_split_row(row, lines, decorate) for row in run_rows)
    return render_both_tables("\n".join(unified_rows), "\n".join(split_rows), is_one_sided(paired))


def render_hunk_bodies(rows: str, hunk: TableHunk, number: int, column_count: int) -> str:
    """Return one hunk as a table body, folded behind a toggle when it has a fold label.

    data-hunk pairs the toggle of the unified table with the one of the
    split table, so unfolding a hunk in one view unfolds it in both.
    """
    if hunk.fold_label is None:
        return f'<tbody class="hunk">\n{rows}\n</tbody>'
    return (
        f'<tbody class="hunk-toggle" data-hunk="{number}"><tr><td colspan="{column_count}">'
        f'<button type="button" class="hunk-show" aria-expanded="false">{escape_html(hunk.fold_label)}</button>'
        f'</td></tr></tbody><tbody class="hunk is-unexplained" hidden>\n{rows}\n</tbody>'
    )


def render_hunked_table(lines: Sequence[DiffLine], hunks: Sequence[TableHunk], decorate: Decorate) -> str:
    """Return the hunks of a file, unified and split, gap bodies between them."""
    unified_bodies: list[str] = []
    split_bodies: list[str] = []
    paired: list[SplitRow] = []
    for number, hunk in enumerate(hunks):
        if number:
            unified_bodies.append(f'<tbody class="gap">{render_gap_row(CODE_TABLE_COLUMN_COUNT)}</tbody>')
            split_bodies.append(f'<tbody class="gap">{render_gap_row(SPLIT_TABLE_COLUMN_COUNT)}</tbody>')
        unified_rows = "\n".join(render_code_row(lines[index], decorate(index, UNIFIED_VIEW)) for index in hunk.indexes)
        hunk_rows = pair_split_rows(lines, hunk.indexes)
        paired.extend(hunk_rows)
        split_rows = "\n".join(render_split_row(row, lines, decorate) for row in hunk_rows)
        unified_bodies.append(render_hunk_bodies(unified_rows, hunk, number, CODE_TABLE_COLUMN_COUNT))
        split_bodies.append(render_hunk_bodies(split_rows, hunk, number, SPLIT_TABLE_COLUMN_COUNT))
    return render_both_tables("\n".join(unified_bodies), "\n".join(split_bodies), is_one_sided(paired))
