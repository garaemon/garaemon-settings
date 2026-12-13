"""Tests for rendering walkthrough.json into WALKTHROUGH.html.

Run with: uv run --project <skill_dir> -m unittest discover -s scripts -t scripts
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import pathlib
import re
import subprocess
import tempfile
import unittest
from typing import Any

import render_walkthrough
from render_walkthrough import (
    HTML_REPORT_NAME,
    MAX_EXCERPT_LINE_COUNT,
    MAX_FIGURE_BYTES,
    AnnotatedLine,
    DiffLine,
    SplitRow,
    ExcerptReference,
    FileChange,
    Hunk,
    RangeSnapshot,
    annotate_lines,
    assign_tones,
    build_context_lines,
    count_new_lines,
    build_file_coverages,
    check_figures,
    check_walkthrough,
    count_unexplained_additions,
    describe_explained_share,
    embed_figure,
    format_short_revision,
    pair_split_rows,
    parse_unified_diff,
    read_range_snapshot,
    read_template,
    render_html_page,
    select_visible_indexes,
    should_collapse_file_sections,
    split_hunks,
)
from walkthrough_test_fixtures import (
    SAMPLE_DIFF,
    TINY_PNG_BYTES,
    build_sample_snapshot,
    build_sample_walkthrough,
)


def render_sample_page(
    walkthrough: dict[str, Any] | None = None, figure_directory: pathlib.Path | None = None
) -> str:
    return render_html_page(
        walkthrough or build_sample_walkthrough(),
        build_sample_snapshot(),
        read_template(),
        "2026-01-01 00:00 UTC",
        figure_directory or pathlib.Path("."),
    )


def extract_component_rules(page: str) -> list[str]:
    """Return every CSS rule of the page that is not a color-token block."""
    style_match = re.search(r"<style>(.*?)</style>", page, re.DOTALL)
    assert style_match is not None
    style = style_match.group(1)
    without_media = re.sub(r"@media[^{]*\{", "", style)
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", without_media)
    return [f"{selector.strip()} {{{body}}}" for selector, body in rules if ":root" not in selector]


FORM_FEED_DIFF = """\
@@ -1,2 +1,3 @@
 (a)
+;; page\x0c break
 (b)
"""


class GitLineCountTest(unittest.TestCase):
    """Line numbers follow git, which ends a line at a newline and nowhere else."""

    def test_should_number_line_after_form_feed_line_in_diff_as_git_does(self) -> None:
        lines = parse_unified_diff(FORM_FEED_DIFF)

        self.assertEqual(lines[2].new_line, 3)

    def test_should_keep_form_feed_line_of_diff_as_one_line(self) -> None:
        self.assertEqual(len(parse_unified_diff(FORM_FEED_DIFF)), 3)

    def test_should_keep_line_separator_inside_one_context_line(self) -> None:
        self.assertEqual(len(build_context_lines("a\u2028b\nc\n")), 2)

    def test_should_keep_form_feed_inside_one_context_line(self) -> None:
        self.assertEqual(len(build_context_lines("a\x0cb\n\x0c\nc\n")), 3)

    def test_should_keep_lone_carriage_return_inside_one_context_line(self) -> None:
        self.assertEqual(len(build_context_lines("a\rb\nc\n")), 2)

    def test_should_keep_carriage_return_of_crlf_line_in_its_text(self) -> None:
        self.assertEqual(build_context_lines("a\r\nb\r\n")[0].text, "a\r")

    def test_should_count_last_line_without_newline(self) -> None:
        self.assertEqual(len(build_context_lines("a\nb")), 2)

    def test_should_render_crlf_line_without_carriage_return(self) -> None:
        snapshot = build_sample_snapshot()
        crlf_lines = tuple(
            DiffLine(kind=line.kind, old_line=line.old_line, new_line=line.new_line, text=line.text + "\r")
            for line in snapshot.lines_by_path["app.py"]
        )
        crlf_snapshot = RangeSnapshot(changes=snapshot.changes, lines_by_path={"app.py": crlf_lines})

        page = render_html_page(build_sample_walkthrough(), crlf_snapshot, read_template(), "now", pathlib.Path("."))

        self.assertNotIn("\r<", page)


class ParseUnifiedDiffTest(unittest.TestCase):
    def test_should_number_added_line_on_new_side(self) -> None:
        lines = parse_unified_diff(SAMPLE_DIFF)

        self.assertEqual(
            lines[2], DiffLine(kind="add", old_line=None, new_line=2, text="limit = 3")
        )

    def test_should_number_deleted_line_on_old_side(self) -> None:
        lines = parse_unified_diff(SAMPLE_DIFF)

        self.assertEqual(
            lines[1], DiffLine(kind="delete", old_line=2, new_line=None, text="limit = 1")
        )

    def test_should_number_context_line_on_both_sides(self) -> None:
        lines = parse_unified_diff(SAMPLE_DIFF)

        self.assertEqual(
            lines[4],
            DiffLine(kind="context", old_line=3, new_line=4, text="print(limit)"),
        )

    def test_should_skip_no_newline_marker(self) -> None:
        lines = parse_unified_diff(SAMPLE_DIFF)

        self.assertEqual(len(lines), 6)

    def test_should_number_every_line_of_unchanged_file_as_context(self) -> None:
        lines = build_context_lines("first\nsecond\n")

        self.assertEqual(
            lines[1], DiffLine(kind="context", old_line=2, new_line=2, text="second")
        )


def build_long_file_lines() -> list[DiffLine]:
    """Return a 20-line file whose line 10 is the only change."""
    lines = build_context_lines("line\n" * 20)
    lines[9] = DiffLine(kind="add", old_line=None, new_line=10, text="changed")
    return lines


def build_reference(
    start_line: int,
    end_line: int,
    point_ids: tuple[str, ...] = (),
    note_points: tuple[str, ...] = (),
) -> ExcerptReference:
    return ExcerptReference(
        step_number=1,
        excerpt_number=1,
        path="app.py",
        start_line=start_line,
        end_line=end_line,
        note_ids_by_line={2: ("note-1-1-1",)},
        point_ids=point_ids,
        note_points_by_line={2: note_points} if note_points else {},
    )


def list_covered_texts(start_line: int, end_line: int) -> list[str]:
    """Return the text of each SAMPLE_DIFF line that an excerpt of the range shows."""
    annotated = annotate_lines(parse_unified_diff(SAMPLE_DIFF), [build_reference(start_line, end_line)])
    return [entry.line.text for entry in annotated if entry.step_numbers]


class AnnotateLinesTest(unittest.TestCase):
    def test_should_cover_only_lines_in_range(self) -> None:
        self.assertEqual(list_covered_texts(3, 3), ["retries = limit"])

    def test_should_cover_deletion_replaced_by_first_line_in_range(self) -> None:
        self.assertEqual(list_covered_texts(2, 2), ["limit = 1", "limit = 3"])

    def test_should_cover_trailing_deletion_when_range_reaches_last_line(self) -> None:
        self.assertEqual(list_covered_texts(4, 4), ["print(limit)", 'print("bye")'])

    def test_should_attach_step_and_note_to_covered_line(self) -> None:
        lines = parse_unified_diff(SAMPLE_DIFF)

        annotated = annotate_lines(lines, [build_reference(2, 3)])

        self.assertEqual(
            annotated[2],
            AnnotatedLine(line=lines[2], step_numbers=(1,), note_ids=("note-1-1-1",)),
        )

    def test_should_leave_line_outside_every_excerpt_bare(self) -> None:
        lines = parse_unified_diff(SAMPLE_DIFF)

        annotated = annotate_lines(lines, [build_reference(2, 3)])

        self.assertEqual(annotated[0].step_numbers, ())

    def test_should_show_only_context_around_a_change(self) -> None:
        annotated = annotate_lines(build_long_file_lines(), [])

        self.assertEqual(select_visible_indexes(annotated), [6, 7, 8, 9, 10, 11, 12])

    def test_should_show_unchanged_line_a_step_covers(self) -> None:
        annotated = annotate_lines(build_long_file_lines(), [build_reference(1, 1)])

        self.assertIn(0, select_visible_indexes(annotated))

    def test_should_take_line_points_from_its_excerpt(self) -> None:
        lines = parse_unified_diff(SAMPLE_DIFF)

        annotated = annotate_lines(lines, [build_reference(1, 4, point_ids=("reuse",))])

        self.assertEqual(annotated[4].point_ids, ("reuse",))

    def test_should_take_noted_line_points_from_its_note(self) -> None:
        lines = parse_unified_diff(SAMPLE_DIFF)
        reference = build_reference(1, 4, point_ids=("raise", "reuse"), note_points=("raise",))

        annotated = annotate_lines(lines, [reference])

        self.assertEqual(annotated[2].point_ids, ("raise",))

    def test_should_count_added_line_no_step_shows(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"][0].update(start_line=1, end_line=2)

        count = count_unexplained_additions(walkthrough, build_sample_snapshot())

        self.assertEqual(count, 1)


class AssignTonesTest(unittest.TestCase):
    def test_should_color_points_in_reading_order(self) -> None:
        tones = assign_tones(build_sample_walkthrough()["approach"]["points"])

        self.assertEqual(tones, {"raise": "tone-1", "reuse": "tone-2"})


def build_two_directory_snapshot() -> RangeSnapshot:
    sample = build_sample_snapshot()
    return RangeSnapshot(
        changes=(
            FileChange(path="src/z.py", status="M", additions=1, deletions=0, is_binary=False),
            *sample.changes,
        ),
        lines_by_path=sample.lines_by_path,
    )


class FileCoverageTest(unittest.TestCase):
    def test_should_sort_files_by_path(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["skipped"].append({"path": "src/z.py", "reason": "Moved."})

        coverages = build_file_coverages(walkthrough, build_two_directory_snapshot())

        self.assertEqual([entry.path for entry in coverages], ["app.py", "src/z.py", "uv.lock"])

    def test_should_count_explained_lines_of_file(self) -> None:
        coverages = build_file_coverages(build_sample_walkthrough(), build_sample_snapshot())

        self.assertEqual(coverages[0].explained_count, 4)

    def test_should_carry_skip_reason_of_skipped_file(self) -> None:
        coverages = build_file_coverages(build_sample_walkthrough(), build_sample_snapshot())

        self.assertEqual(coverages[1].skip_reason, "Generated lockfile.")

    def test_should_report_no_unexplained_hunk_when_every_hunk_has_a_step(self) -> None:
        coverages = build_file_coverages(build_sample_walkthrough(), build_sample_snapshot())

        self.assertFalse(coverages[0].has_unexplained_hunk)

    def test_should_report_hunk_no_step_explains(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"][0].update(start_line=1, end_line=1, notes=[])
        snapshot = RangeSnapshot(
            changes=build_sample_snapshot().changes,
            lines_by_path={"app.py": tuple(build_long_file_lines())},
        )

        coverages = build_file_coverages(walkthrough, snapshot)

        self.assertTrue(coverages[0].has_unexplained_hunk)


def build_paired_lines() -> list[AnnotatedLine]:
    kinds = ["delete", "add", "delete", "add"]
    return [
        AnnotatedLine(line=DiffLine(kind=kind, old_line=None, new_line=None, text=kind), step_numbers=(), note_ids=())
        for kind in kinds
    ]


class PairSplitRowsTest(unittest.TestCase):
    def pair_sample(self) -> list[SplitRow]:
        annotated = annotate_lines(parse_unified_diff(SAMPLE_DIFF), [])
        return pair_split_rows(annotated, list(range(len(annotated))))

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


class SplitHunksTest(unittest.TestCase):
    def test_should_mark_hunk_no_step_shows_as_unexplained(self) -> None:
        annotated = annotate_lines(build_long_file_lines(), [])

        hunks = split_hunks(annotated, select_visible_indexes(annotated))

        self.assertEqual(hunks, [Hunk(indexes=(6, 7, 8, 9, 10, 11, 12), is_explained=False, changed_count=1)])

    def test_should_mark_hunk_a_step_shows_as_explained(self) -> None:
        annotated = annotate_lines(build_long_file_lines(), [build_reference(10, 10)])

        hunks = split_hunks(annotated, select_visible_indexes(annotated))

        self.assertTrue(hunks[0].is_explained)

    def test_should_split_hunks_at_gaps(self) -> None:
        annotated = annotate_lines(build_long_file_lines(), [])

        hunks = split_hunks(annotated, [0, 1, 5, 6])

        self.assertEqual([hunk.indexes for hunk in hunks], [(0, 1), (5, 6)])

    def test_should_collapse_file_sections_of_a_large_change(self) -> None:
        self.assertTrue(should_collapse_file_sections(9))

    def test_should_open_file_sections_of_a_small_change(self) -> None:
        self.assertFalse(should_collapse_file_sections(2))


class FormatShortRevisionTest(unittest.TestCase):
    def test_should_shorten_resolved_commit_to_seven_characters(self) -> None:
        self.assertEqual(format_short_revision("0123456789abcdef", "HEAD"), "0123456")

    def test_should_fall_back_to_revision_name(self) -> None:
        self.assertEqual(format_short_revision("", "HEAD"), "HEAD")


class CheckWalkthroughTest(unittest.TestCase):
    def check_with_excerpt_fields(self, **fields: Any) -> list[str]:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"][0].update(fields)
        return check_walkthrough(walkthrough, build_sample_snapshot())

    def test_should_report_nothing_for_valid_walkthrough(self) -> None:
        problems = check_walkthrough(build_sample_walkthrough(), build_sample_snapshot())

        self.assertEqual(problems, [])

    def test_should_report_path_missing_from_head(self) -> None:
        problems = self.check_with_excerpt_fields(path="missing.py")

        self.assertIn("missing.py", problems[0])

    def check_excerpt_of_change(self, change: FileChange) -> list[str]:
        snapshot = build_sample_snapshot()
        with_change = RangeSnapshot(changes=(*snapshot.changes, change), lines_by_path=snapshot.lines_by_path)
        return self.check_with_excerpt_fields_on(with_change, path=change.path)

    def check_with_excerpt_fields_on(self, snapshot: RangeSnapshot, **fields: Any) -> list[str]:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"][0].update(fields)
        return check_walkthrough(walkthrough, snapshot)

    def test_should_report_excerpt_of_binary_file_as_binary(self) -> None:
        problems = self.check_excerpt_of_change(
            FileChange(path="logo.png", status="A", additions=0, deletions=0, is_binary=True)
        )

        self.assertIn("logo.png is a binary file", problems[0])

    def test_should_report_excerpt_of_deleted_file_as_deleted(self) -> None:
        problems = self.check_excerpt_of_change(
            FileChange(path="old.py", status="D", additions=0, deletions=3, is_binary=False)
        )

        self.assertIn("old.py is deleted", problems[0])

    def test_should_report_excerpt_of_file_without_changed_lines(self) -> None:
        problems = self.check_excerpt_of_change(
            FileChange(path="run.sh", status="M", additions=0, deletions=0, is_binary=False)
        )

        self.assertIn("run.sh changes no lines", problems[0])

    def test_should_report_range_past_end_of_file(self) -> None:
        problems = self.check_with_excerpt_fields(end_line=99)

        self.assertIn("4 lines", problems[0])

    def test_should_report_reversed_range(self) -> None:
        problems = self.check_with_excerpt_fields(start_line=3, end_line=2, notes=[])

        self.assertIn("start_line", problems[0])

    def test_should_report_note_outside_its_excerpt(self) -> None:
        problems = self.check_with_excerpt_fields(start_line=3, end_line=4)

        self.assertIn("note on line 2", problems[0])

    def test_should_report_changed_file_nobody_mentions(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["skipped"] = []

        problems = check_walkthrough(walkthrough, build_sample_snapshot())

        self.assertIn("uv.lock", problems[0])

    def test_should_report_skipped_path_outside_the_range(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["skipped"].append({"path": "README.md", "reason": "Untouched."})

        problems = check_walkthrough(walkthrough, build_sample_snapshot())

        self.assertIn("README.md", problems[0])

    def test_should_report_oversized_excerpt(self) -> None:
        long_text = "line\n" * (MAX_EXCERPT_LINE_COUNT + 1)
        snapshot = RangeSnapshot(
            changes=(),
            lines_by_path={"app.py": tuple(build_context_lines(long_text))},
        )
        walkthrough = build_sample_walkthrough()
        walkthrough["skipped"] = []
        walkthrough["steps"][0]["excerpts"][0].update(
            start_line=1, end_line=MAX_EXCERPT_LINE_COUNT + 1
        )

        problems = check_walkthrough(walkthrough, snapshot)

        self.assertIn("split", problems[0])


class FigureTestCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.directory = pathlib.Path(temporary_directory.name)

    def write_file(self, name: str, content: bytes) -> pathlib.Path:
        file_path = self.directory / name
        file_path.write_bytes(content)
        return file_path

    def build_walkthrough_with_figure(self, path: str) -> dict[str, Any]:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["figures"] = [{"path": path, "caption": "After <the> change"}]
        return walkthrough


class CheckFiguresTest(FigureTestCase):
    def test_should_accept_png_next_to_the_walkthrough(self) -> None:
        self.write_file("shot.png", TINY_PNG_BYTES)

        problems = check_figures(self.build_walkthrough_with_figure("shot.png"), self.directory)

        self.assertEqual(problems, [])

    def test_should_report_missing_file(self) -> None:
        problems = check_figures(self.build_walkthrough_with_figure("gone.png"), self.directory)

        self.assertIn("gone.png", problems[0])

    def test_should_report_unsupported_image_type(self) -> None:
        self.write_file("diagram.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>")

        problems = check_figures(self.build_walkthrough_with_figure("diagram.svg"), self.directory)

        self.assertIn("PNG, JPEG, GIF or WebP", problems[0])

    def test_should_report_oversized_image(self) -> None:
        self.write_file("big.png", TINY_PNG_BYTES + b"\0" * MAX_FIGURE_BYTES)

        problems = check_figures(self.build_walkthrough_with_figure("big.png"), self.directory)

        self.assertIn("larger than", problems[0])

    def test_should_embed_png_as_data_uri(self) -> None:
        figure_path = self.write_file("shot.png", TINY_PNG_BYTES)

        self.assertTrue(embed_figure(figure_path).startswith("data:image/png;base64,iVBORw0KGgo"))

    def test_should_render_figure_with_caption_as_alt_text(self) -> None:
        self.write_file("shot.png", TINY_PNG_BYTES)

        page = render_sample_page(self.build_walkthrough_with_figure("shot.png"), self.directory)

        self.assertIn('alt="After &lt;the&gt; change"', page)


class RenderHtmlPageTest(unittest.TestCase):
    def test_should_fill_every_template_placeholder(self) -> None:
        self.assertNotIn("${", render_sample_page())

    def test_should_write_a_standalone_document(self) -> None:
        self.assertIn("<!doctype html>", render_sample_page())

    def test_should_set_page_language(self) -> None:
        self.assertIn('<html lang="en">', render_sample_page())

    def test_should_declare_inline_icon_so_browser_requests_no_favicon(self) -> None:
        self.assertIn('<link rel="icon" href="data:,">', render_sample_page())

    def test_should_lead_with_summary_sentence(self) -> None:
        self.assertIn(
            '<p class="summary">Raise the retry limit to 3 and let the retry loop reuse it.</p>',
            render_sample_page(),
        )

    def test_should_show_short_head_revision(self) -> None:
        snapshot = build_sample_snapshot()
        resolved = RangeSnapshot(
            changes=snapshot.changes, lines_by_path=snapshot.lines_by_path,
            base_commit="aaaaaaa1111", head_commit="bbbbbbb2222",
        )

        page = render_html_page(
            build_sample_walkthrough(), resolved, read_template(), "now", pathlib.Path(".")
        )

        self.assertIn("<code>bbbbbbb</code>", page)

    def test_should_escape_note_text(self) -> None:
        self.assertIn("outage &lt;length&gt;.", render_sample_page())

    def test_should_escape_code_text(self) -> None:
        self.assertIn("print(&quot;bye&quot;)", render_sample_page())

    def test_should_make_noted_line_focusable_and_point_it_at_its_note(self) -> None:
        self.assertIn(
            '<tr class="line add has-note" data-new="2" data-steps="1" data-points="raise reuse" '
            'data-notes="note-1-1-1" tabindex="0">',
            render_sample_page(),
        )

    def test_should_render_split_table_beside_unified_one(self) -> None:
        self.assertIn('<table class="diff split">', render_sample_page())

    def test_should_put_added_line_on_new_side_of_split_row(self) -> None:
        self.assertIn(
            '<td class="line half new add has-note" data-new="2" data-steps="1" '
            'data-points="raise reuse" data-notes="note-1-1-1" tabindex="0">',
            render_sample_page(),
        )

    def test_should_put_deleted_line_on_old_side_of_split_row(self) -> None:
        self.assertIn(
            '<td class="line half old delete" data-old="2" data-steps="1" data-points="raise reuse">',
            render_sample_page(),
        )

    def test_should_mark_block_with_lines_on_both_sides_as_two_sided(self) -> None:
        self.assertIn('<div class="scroll"><table class="diff unified">', render_sample_page())

    def test_should_mark_block_with_only_added_lines_as_one_sided(self) -> None:
        snapshot = build_sample_snapshot()
        added = (DiffLine(kind="add", old_line=None, new_line=1, text="new"),)
        one_sided_snapshot = RangeSnapshot(changes=snapshot.changes, lines_by_path={"app.py": added})
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"][0].update(start_line=1, end_line=1, notes=[])

        page = render_html_page(walkthrough, one_sided_snapshot, read_template(), "now", pathlib.Path("."))

        self.assertIn('<div class="scroll one-sided"><table class="diff unified">', page)

    def test_should_fill_empty_side_of_split_row(self) -> None:
        self.assertIn('<td class="half filler"></td>', render_sample_page())

    def test_should_summarize_coverage_in_one_line(self) -> None:
        self.assertIn(
            '<p class="coverage">1 file explained, 1 skipped, 0 with unexplained hunks.</p>', render_sample_page()
        )

    def test_should_link_overview_to_full_diff_with_file_count(self) -> None:
        self.assertIn('<a href="#bottom-up" class="browse-all">Browse the full diff (2 files)</a>', render_sample_page())

    def test_should_mark_file_whose_lines_are_all_explained(self) -> None:
        self.assertIn('<span class="explained" title="4 of 4 changed lines explained">explained</span>', render_sample_page())

    def test_should_not_draw_a_change_map(self) -> None:
        self.assertNotIn("map-", render_sample_page())

    def test_should_stripe_code_line_in_its_point_colors(self) -> None:
        self.assertIn(
            '<td class="tones"><i class="tone-1"></i><i class="tone-2"></i></td>', render_sample_page()
        )

    def test_should_store_note_under_the_id_its_line_names(self) -> None:
        self.assertIn(
            '<div class="note" id="note-1-1-1"><p class="question">Why 3?</p>', render_sample_page()
        )

    def test_should_list_idea_as_clickable_row(self) -> None:
        self.assertIn('<button type="button" class="idea-row" data-point="raise">', render_sample_page())

    def test_should_show_full_idea_title_in_row(self) -> None:
        self.assertIn('<span class="idea-title">Raise the limit</span>', render_sample_page())

    def test_should_show_first_paragraph_of_idea_text_in_row(self) -> None:
        self.assertIn('<span class="idea-text">Three tries cover the outage.</span>', render_sample_page())

    def test_should_count_files_of_idea(self) -> None:
        self.assertIn('<span class="idea-files">1 file</span>', render_sample_page())

    def test_should_color_point_key_by_its_own_tone(self) -> None:
        self.assertIn('<span class="point-key tone-2">B</span>', render_sample_page())

    def test_should_not_list_steps_on_overview(self) -> None:
        self.assertNotIn("step-row", render_sample_page())

    def test_should_store_idea_context_for_detail_pane(self) -> None:
        self.assertIn(
            '<section class="detail-context" data-context="point-raise" hidden>', render_sample_page()
        )

    def test_should_not_store_step_context(self) -> None:
        self.assertNotIn('data-context="step-1"', render_sample_page())

    def test_should_group_excerpts_under_their_step(self) -> None:
        self.assertIn('<section class="step-section" data-step="1" data-points="raise reuse" hidden>', render_sample_page())

    def test_should_head_step_section_with_step_title(self) -> None:
        self.assertIn(
            '<h3 class="step-heading"><span class="step-label">Step 1</span>Raise the limit</h3>', render_sample_page()
        )

    def test_should_store_excerpt_as_open_collapsible_detail(self) -> None:
        self.assertIn(
            '<details class="excerpt" id="excerpt-1-1" data-step="1" data-points="raise reuse" '
            'data-path="app.py" data-start="1" data-end="4" open>',
            render_sample_page(),
        )

    def test_should_store_excerpt_with_its_own_points(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"][0]["points"] = ["reuse"]

        self.assertIn('id="excerpt-1-1" data-step="1" data-points="reuse"', render_sample_page(walkthrough))

    def test_should_stamp_page_with_generation_time(self) -> None:
        self.assertIn('<body data-mode="top-down" data-generated="2026-01-01 00:00 UTC">', render_sample_page())

    def test_should_render_point_card_for_bottom_up_chain(self) -> None:
        self.assertIn('<article class="chain-point" data-point="reuse" hidden>', render_sample_page())

    def test_should_render_step_card_for_bottom_up_chain(self) -> None:
        self.assertIn('<article class="chain-step" data-step="1" hidden>', render_sample_page())

    def test_should_list_skipped_files_in_one_group(self) -> None:
        self.assertIn('<details class="skipped-group"><summary>1 skipped file</summary>', render_sample_page())

    def test_should_give_file_section_a_toggle(self) -> None:
        self.assertIn(
            '<button type="button" class="file-toggle" aria-expanded="true" aria-controls="file-body-1">',
            render_sample_page(),
        )

    def test_should_draw_diagram(self) -> None:
        svg_match = re.search(r"<svg.*?</svg>", render_sample_page(), re.DOTALL)

        self.assertIn('data-point="raise"', svg_match.group(0) if svg_match else "")

    def test_should_skip_diagram_when_walkthrough_has_none(self) -> None:
        walkthrough = build_sample_walkthrough()
        del walkthrough["approach"]["diagram"]

        self.assertNotIn("<svg", render_sample_page(walkthrough))

    def test_should_render_pull_request_link(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["pull_request"] = "https://github.com/octo/repo/pull/12"

        self.assertIn('href="https://github.com/octo/repo/pull/12"', render_sample_page(walkthrough))

    def test_should_not_link_non_http_pull_request(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["pull_request"] = "javascript:alert(1)"

        self.assertNotIn('href="javascript:', render_sample_page(walkthrough))

    def test_should_load_no_external_resource(self) -> None:
        self.assertIsNone(re.search(r'<link (?!rel="icon" href="data:,")|@import|src="https?:|url\(https?:', render_sample_page()))

    def test_should_keep_literal_colors_inside_token_blocks(self) -> None:
        rules = extract_component_rules(render_sample_page())

        self.assertEqual(
            [rule for rule in rules if re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", rule)],
            [],
        )


def run_git(repository: pathlib.Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


class GitRepositoryTestCase(unittest.TestCase):
    """Build a two-commit repository: app.py changes, old.py goes, keep.py stays."""

    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.repository = pathlib.Path(temporary_directory.name)
        run_git(self.repository, "init", "-q")
        (self.repository / "app.py").write_text("import os\nlimit = 1\n", encoding="utf-8")
        (self.repository / "old.py").write_text("unused = True\n", encoding="utf-8")
        (self.repository / "keep.py").write_text("stable = True\n", encoding="utf-8")
        run_git(self.repository, "add", "app.py", "old.py", "keep.py")
        run_git(self.repository, "commit", "-q", "-m", "base")
        self.base = run_git(self.repository, "rev-parse", "HEAD")
        (self.repository / "app.py").write_text("import os\nlimit = 3\n", encoding="utf-8")
        run_git(self.repository, "rm", "-q", "old.py")
        run_git(self.repository, "add", "app.py")
        run_git(self.repository, "commit", "-q", "-m", "head")
        self.head = run_git(self.repository, "rev-parse", "HEAD")

    def read_snapshot(self, *paths: str) -> RangeSnapshot:
        return read_range_snapshot(self.base, self.head, paths, self.repository)

    def write_walkthrough(self, **overrides: Any) -> pathlib.Path:
        walkthrough = copy.deepcopy(build_sample_walkthrough())
        walkthrough.update(base=self.base, head=self.head)
        walkthrough["steps"][0]["excerpts"][0].update(start_line=1, end_line=2)
        walkthrough["skipped"] = [{"path": "old.py", "reason": "Dead code."}]
        walkthrough.update(overrides)
        walkthrough_path = self.repository / "walkthrough.json"
        walkthrough_path.write_text(json.dumps(walkthrough), encoding="utf-8")
        return walkthrough_path

    def run_main(self, *arguments: str) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            return render_walkthrough.main(
                [*arguments, "--repository", str(self.repository)]
            )


class ReadRangeSnapshotTest(GitRepositoryTestCase):
    def test_should_count_changed_lines_per_file(self) -> None:
        snapshot = self.read_snapshot()

        self.assertIn(
            FileChange(path="app.py", status="M", additions=1, deletions=1, is_binary=False),
            snapshot.changes,
        )

    def test_should_mark_deleted_file(self) -> None:
        snapshot = self.read_snapshot()

        self.assertIn(
            FileChange(path="old.py", status="D", additions=0, deletions=1, is_binary=False),
            snapshot.changes,
        )

    def test_should_read_changed_file_with_its_deletions(self) -> None:
        snapshot = self.read_snapshot("app.py")

        self.assertEqual(
            [line.kind for line in snapshot.lines_by_path["app.py"]],
            ["context", "delete", "add"],
        )

    def test_should_read_unchanged_file_as_context(self) -> None:
        snapshot = self.read_snapshot("keep.py")

        self.assertEqual(
            snapshot.lines_by_path["keep.py"],
            (DiffLine(kind="context", old_line=1, new_line=1, text="stable = True"),),
        )

    def test_should_omit_path_missing_from_head(self) -> None:
        snapshot = self.read_snapshot("old.py")

        self.assertNotIn("old.py", snapshot.lines_by_path)


class SpecialPathTest(unittest.TestCase):
    """Build a repository whose head adds oddly named files and changes a mode."""

    NON_ASCII_PATH = "caf\u00e9.py"
    QUOTED_PATH = 'say"hi".py'

    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.repository = pathlib.Path(temporary_directory.name)
        run_git(self.repository, "init", "-q")
        (self.repository / "run.sh").write_text("echo hi\n", encoding="utf-8")
        run_git(self.repository, "add", "run.sh")
        run_git(self.repository, "commit", "-q", "-m", "base")
        self.base = run_git(self.repository, "rev-parse", "HEAD")
        for path in (self.NON_ASCII_PATH, self.QUOTED_PATH):
            (self.repository / path).write_text("value = 1\n", encoding="utf-8")
            run_git(self.repository, "add", path)
        run_git(self.repository, "update-index", "--chmod=+x", "run.sh")
        run_git(self.repository, "commit", "-q", "-m", "head")
        self.head = run_git(self.repository, "rev-parse", "HEAD")

    def read_snapshot(self, *paths: str) -> RangeSnapshot:
        return read_range_snapshot(self.base, self.head, paths, self.repository)

    def test_should_report_non_ascii_path_as_written(self) -> None:
        paths = [change.path for change in self.read_snapshot().changes]

        self.assertIn(self.NON_ASCII_PATH, paths)

    def test_should_report_path_with_quote_as_written(self) -> None:
        paths = [change.path for change in self.read_snapshot().changes]

        self.assertIn(self.QUOTED_PATH, paths)

    def test_should_read_lines_of_non_ascii_path(self) -> None:
        snapshot = self.read_snapshot(self.NON_ASCII_PATH)

        self.assertEqual(snapshot.lines_by_path[self.NON_ASCII_PATH][0].text, "value = 1")

    def test_should_count_mode_only_change_as_changed_file(self) -> None:
        self.assertIn(
            FileChange(path="run.sh", status="M", additions=0, deletions=0, is_binary=False),
            self.read_snapshot().changes,
        )

    def test_should_report_excerpt_of_mode_only_change(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"][0].update(path="run.sh", start_line=1, end_line=1, notes=[])

        problems = check_walkthrough(walkthrough, self.read_snapshot("run.sh"))

        self.assertIn("run.sh changes no lines", problems[0])


class SeparatorCharacterFileTest(unittest.TestCase):
    """Build a repository with files holding form feeds and a lone carriage return."""

    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.repository = pathlib.Path(temporary_directory.name)
        run_git(self.repository, "init", "-q")
        self.write_bytes("lisp.el", b"(a)\n\x0c\n(b)\n")
        self.write_bytes("keep.el", b"(x)\x0c(y)\n\x0c\n(z)\n")
        self.write_bytes("mac.txt", b"one\rtwo\n")
        run_git(self.repository, "add", "lisp.el", "keep.el", "mac.txt")
        run_git(self.repository, "commit", "-q", "-m", "base")
        self.base = run_git(self.repository, "rev-parse", "HEAD")
        self.write_bytes("lisp.el", b"(a)\n\x0c\n(b)\x0c (c)\n(d)\n")
        self.write_bytes("mac.txt", b"one\rtwo\nthree\n")
        run_git(self.repository, "add", "lisp.el", "mac.txt")
        run_git(self.repository, "commit", "-q", "-m", "head")
        self.head = run_git(self.repository, "rev-parse", "HEAD")

    def write_bytes(self, path: str, content: bytes) -> None:
        (self.repository / path).write_bytes(content)

    def count_lines(self, path: str) -> int:
        snapshot = read_range_snapshot(self.base, self.head, [path], self.repository)
        return count_new_lines(snapshot.lines_by_path[path])

    def test_should_count_changed_file_with_form_feed_as_git_does(self) -> None:
        self.assertEqual(self.count_lines("lisp.el"), 4)

    def test_should_count_unchanged_file_with_form_feeds_as_git_does(self) -> None:
        self.assertEqual(self.count_lines("keep.el"), 3)

    def test_should_count_changed_file_with_lone_carriage_return_as_git_does(self) -> None:
        self.assertEqual(self.count_lines("mac.txt"), 2)

    def test_should_keep_lone_carriage_return_in_line_text(self) -> None:
        snapshot = read_range_snapshot(self.base, self.head, ["mac.txt"], self.repository)

        self.assertEqual(snapshot.lines_by_path["mac.txt"][0].text, "one\rtwo")


class MainTest(GitRepositoryTestCase):
    def test_should_write_html_page(self) -> None:
        walkthrough_path = self.write_walkthrough()
        output_dir = self.repository / "out"

        self.run_main(str(walkthrough_path), "--output-dir", str(output_dir))

        self.assertIn("limit = 3", (output_dir / HTML_REPORT_NAME).read_text(encoding="utf-8"))

    def test_should_fail_when_changed_file_is_unexplained(self) -> None:
        walkthrough_path = self.write_walkthrough(skipped=[])

        exit_status = self.run_main(
            str(walkthrough_path), "--output-dir", str(self.repository / "out")
        )

        self.assertEqual(exit_status, 1)

    def test_should_fail_when_figure_is_missing(self) -> None:
        walkthrough_path = self.write_walkthrough()
        walkthrough = json.loads(walkthrough_path.read_text(encoding="utf-8"))
        walkthrough["motivation"]["figures"] = [{"path": "gone.png", "caption": "Gone."}]
        walkthrough_path.write_text(json.dumps(walkthrough), encoding="utf-8")

        exit_status = self.run_main(str(walkthrough_path), "--check")

        self.assertEqual(exit_status, 1)

    def test_should_write_nothing_in_check_mode(self) -> None:
        walkthrough_path = self.write_walkthrough()

        self.run_main(str(walkthrough_path), "--check")

        self.assertFalse((self.repository / "out").exists())

    def test_should_fail_on_unresolvable_revision(self) -> None:
        walkthrough_path = self.write_walkthrough(head="no-such-revision")

        exit_status = self.run_main(str(walkthrough_path), "--check")

        self.assertEqual(exit_status, 1)


class DescribeExplainedShareTest(unittest.TestCase):
    def test_should_call_file_explained_when_every_changed_line_is(self) -> None:
        self.assertEqual(describe_explained_share(5, 5), "explained")

    def test_should_call_file_partly_explained_when_some_lines_are(self) -> None:
        self.assertEqual(describe_explained_share(2, 5), "partly explained")

    def test_should_call_file_not_explained_when_no_line_is(self) -> None:
        self.assertEqual(describe_explained_share(0, 5), "not explained")



if __name__ == "__main__":
    unittest.main()
