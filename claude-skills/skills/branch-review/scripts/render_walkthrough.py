#!/usr/bin/env python3
"""Render a walkthrough.json file into WALKTHROUGH.html.

A walkthrough explains a change rather than judging it: why the change is
needed, how the idea lands in the code, and why each condition is there. The
pr-walkthrough skill writes the JSON; this script reads the code from git.

    {
      "title": "Walkthrough: retry flaky uploads",
      "language": "en",
      "branch": "feature/retry",
      "range": "whole branch against main",
      "pull_request": "https://github.com/octo/repo/pull/12",
      "base": "1a2b3c4",
      "head": "5d6e7f8",
      "summary": "One line of at most 160 characters that names the change.",
      "motivation": {
        "text": "Why the change is needed, in markdown.",
        "figures": [{"path": "before.png", "caption": "Uploads fail at noon."}]
      },
      "approach": {
        "points": [
          {"id": "bound", "title": "Bound the retries", "text": "Markdown."}
        ],
        "diagram": {"caption": "...", "nodes": [...], "edges": [...]}
      },
      "steps": [
        {
          "title": "Bound the retry loop",
          "summary": "What this step does and why, in markdown.",
          "points": ["bound"],
          "excerpts": [
            {
              "path": "src/upload.py",
              "start_line": 40,
              "end_line": 62,
              "notes": [
                {
                  "line": 47,
                  "question": "Why stop after three attempts?",
                  "answer": "Markdown answer."
                }
              ]
            }
          ]
        }
      ],
      "skipped": [{"path": "uv.lock", "reason": "Generated lockfile."}]
    }

"title", "base", "head", "summary", "motivation", "approach" and "steps" are
required. "summary" heads the overview and must be one line.
"base" and "head" are the two revisions of the range, as git names them. An
approach point is one idea of the design; every step names the points it
implements, and every point needs a step. The page gives each point a color
and uses it wherever the point appears. "diagram" is optional; its format is
described in walkthrough_diagram.py. "figures" may sit on the motivation, on
a point, or on a step; a figure path is relative to the walkthrough file.

An excerpt names lines of the file as it is at "head"; lines the range
deleted appear next to the lines that replaced them. A note sits under the
line it names. Text fields use the markdown subset of render_review.py.

The script never copies code from the JSON: it reads every excerpt from git,
so the page cannot show code that differs from the change. Before writing it
checks what a schema-valid file can still get wrong:

  - an excerpt path that "head" does not contain, or lines past the file end
  - an excerpt of a binary file, a deleted file, or a change with no changed
    lines, such as a mode change; such a file can only be "skipped"
  - a note outside its excerpt
  - an excerpt longer than MAX_EXCERPT_LINE_COUNT lines
  - a changed file that no excerpt shows and "skipped" does not list
  - a figure that is missing, too large, or not a PNG, JPEG, GIF or WebP file

Usage:
    render_walkthrough.py walkthrough.json --output-dir DIR
    render_walkthrough.py walkthrough.json --output-dir DIR --open
    render_walkthrough.py walkthrough.json --check

Run from anywhere inside the repository checkout, or name it with --repository.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import webbrowser
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import zip_longest
from datetime import datetime
from pathlib import Path
from typing import Any

from commands import run_command
from render_review import (
    escape_html,
    find_repository_root,
    render_inline_markdown,
    render_markdown_subset,
    substitute_template,
)
from walkthrough_diagram import format_point_key, render_diagram_svg
from walkthrough_schema import validate_walkthrough

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "templates" / "walkthrough.html"
HTML_REPORT_NAME = "WALKTHROUGH.html"

# A longer excerpt reads as a file dump, not as one step of an explanation.
MAX_EXCERPT_LINE_COUNT = 120

# Wider than any source file, so git prints the whole file as one hunk and an
# excerpt can show unchanged lines around the change.
FULL_FILE_CONTEXT = 1000000

# Unchanged lines the code-first view keeps around each change, as git does.
CONTEXT_LINE_COUNT = 3

# Figures are embedded as base64, which grows them by a third; these caps keep
# the page small enough to open quickly.
MAX_FIGURE_BYTES = 1536 * 1024
MAX_TOTAL_FIGURE_BYTES = 8 * 1024 * 1024
IMAGE_TYPE_BY_SIGNATURE = {
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF87a": "image/gif",
    b"GIF89a": "image/gif",
}

HUNK_HEADER_PATTERN = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
LINE_KIND_BY_PREFIX = {" ": "context", "+": "add", "-": "delete"}
SIGN_BY_LINE_KIND = {"context": "", "add": "+", "delete": "-"}
DELETED_STATUS = "D"
CODE_TABLE_COLUMN_COUNT = 6
SPLIT_TABLE_COLUMN_COUNT = 2
SHORT_COMMIT_LENGTH = 7

# The full diff opens with every file folded once it holds more files than
# a reader can scan at once.
COLLAPSE_FILE_THRESHOLD = 8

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
class FileChange:
    """One file the range touched, with git's name-status letter and line counts."""

    path: str
    status: str
    additions: int
    deletions: int
    is_binary: bool


@dataclass(frozen=True)
class RangeSnapshot:
    """What git reports for the range.

    lines_by_path holds only the requested paths that exist at the head
    revision, so a missing key means the path cannot be excerpted.
    """

    changes: tuple[FileChange, ...]
    lines_by_path: Mapping[str, tuple[DiffLine, ...]]
    base_commit: str = ""
    head_commit: str = ""


def parse_unified_diff(diff_text: str) -> list[DiffLine]:
    """Return the numbered lines of a one-file unified diff.

    Everything before the first hunk header is dropped, as is the
    "\\ No newline at end of file" marker.
    """
    lines: list[DiffLine] = []
    old_line = 0
    new_line = 0
    is_inside_hunk = False
    for raw_line in diff_text.splitlines():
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
        for number, text in enumerate(file_text.splitlines(), start=1)
    ]


def count_new_lines(lines: Sequence[DiffLine]) -> int:
    """Return how many lines the file has at the head revision."""
    return sum(1 for line in lines if line.new_line is not None)


def anchor_deletions(lines: Sequence[DiffLine]) -> list[int]:
    """Return, per line, the head-side line number that decides its excerpt.

    A deleted line has no number of its own, so it borrows the number of the
    line that follows it, or of the last line when the deletion ends the file.
    """
    anchors: list[int] = []
    following_anchor = count_new_lines(lines)
    for line in reversed(lines):
        if line.new_line is not None:
            following_anchor = line.new_line
        anchors.append(following_anchor)
    anchors.reverse()
    return anchors


def slice_excerpt(lines: Sequence[DiffLine], start_line: int, end_line: int) -> list[DiffLine]:
    """Return the lines numbered start_line to end_line at the head revision.

    Both ends are inclusive. Deleted lines come along with the line that
    follows them.
    """
    anchors = anchor_deletions(lines)
    return [line for line, anchor in zip(lines, anchors) if start_line <= anchor <= end_line]


def load_walkthrough(walkthrough_path: Path) -> dict[str, Any]:
    """Read and validate a walkthrough file; raise ValueError when it is malformed."""
    try:
        walkthrough = json.loads(walkthrough_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{walkthrough_path} is not valid JSON: {error}") from error
    validate_walkthrough(walkthrough)
    return walkthrough


def list_excerpt_paths(walkthrough: Mapping[str, Any]) -> list[str]:
    """Return every path an excerpt shows, without duplicates, in reading order."""
    paths = [excerpt["path"] for step in walkthrough["steps"] for excerpt in step["excerpts"]]
    return list(dict.fromkeys(paths))


def has_no_changed_lines(change: FileChange) -> bool:
    """Return whether a text change has no hunk: a mode change or an empty file."""
    return not change.is_binary and change.additions == 0 and change.deletions == 0


def describe_unexcerptable_change(change: FileChange) -> str | None:
    """Return why the range's change to a file cannot be excerpted, or None when it can."""
    if change.is_binary:
        return f'{change.path} is a binary file; list it under "skipped" instead'
    if change.status == DELETED_STATUS:
        return f'{change.path} is deleted in the head revision; list it under "skipped" instead'
    if has_no_changed_lines(change):
        return f'{change.path} changes no lines (only its mode, or it is empty); list it under "skipped" instead'
    return None


def check_excerpt(excerpt: Mapping[str, Any], snapshot: RangeSnapshot, where: str) -> list[str]:
    """Return the problems of one excerpt; empty when git can show it as written."""
    path, start_line, end_line = excerpt["path"], excerpt["start_line"], excerpt["end_line"]
    change = next((candidate for candidate in snapshot.changes if candidate.path == path), None)
    reason = describe_unexcerptable_change(change) if change is not None else None
    if reason is not None:
        return [f"{where}: {reason}"]
    lines = snapshot.lines_by_path.get(path)
    if lines is None:
        return [f"{where}: {path} is not a text file in the head revision"]
    if start_line < 1 or start_line > end_line:
        return [f"{where}: start_line {start_line} and end_line {end_line} do not form a range"]
    line_count = count_new_lines(lines)
    if end_line > line_count:
        return [f"{where}: end_line {end_line} is past the end of {path} ({line_count} lines)"]
    problems: list[str] = []
    if end_line - start_line + 1 > MAX_EXCERPT_LINE_COUNT:
        problems.append(
            f"{where}: {end_line - start_line + 1} lines is too long to read as one "
            f"excerpt; split it at {MAX_EXCERPT_LINE_COUNT} lines or fewer"
        )
    for note in excerpt.get("notes", []):
        if not start_line <= note["line"] <= end_line:
            problems.append(
                f"{where}: note on line {note['line']} is outside lines {start_line}-{end_line}"
            )
    return problems


def check_coverage(walkthrough: Mapping[str, Any], snapshot: RangeSnapshot) -> list[str]:
    """Return a problem per changed file the walkthrough stays silent about."""
    changed_paths = {change.path for change in snapshot.changes}
    skipped_paths = {entry["path"] for entry in walkthrough.get("skipped", [])}
    explained_paths = set(list_excerpt_paths(walkthrough)) | skipped_paths
    problems = [
        f"{change.path} changed in the range, but no excerpt shows it and "
        '"skipped" does not list it'
        for change in snapshot.changes
        if change.path not in explained_paths
    ]
    problems.extend(
        f'"skipped" lists {path}, which the range does not change'
        for path in sorted(skipped_paths - changed_paths)
    )
    return problems


def check_walkthrough(walkthrough: Mapping[str, Any], snapshot: RangeSnapshot) -> list[str]:
    """Return every problem that would make the page wrong or incomplete."""
    problems: list[str] = []
    for step_number, step in enumerate(walkthrough["steps"], start=1):
        for excerpt_number, excerpt in enumerate(step["excerpts"], start=1):
            where = f"step {step_number}, excerpt {excerpt_number}"
            problems.extend(check_excerpt(excerpt, snapshot, where))
    problems.extend(check_coverage(walkthrough, snapshot))
    return problems


def run_git(repository: Path, *args: str, check: bool = True) -> str:
    """Run git inside the repository and return its stdout."""
    # core.quotePath=false keeps non-ASCII bytes of a path as they are, so a
    # path git prints equals the path a walkthrough names.
    return run_command(["git", "-C", str(repository), "-c", "core.quotePath=false", *args], check=check)


def resolve_commit(repository: Path, revision: str) -> str:
    """Return the full hash of the commit a revision names; raise RuntimeError otherwise."""
    return run_git(repository, "rev-parse", "--verify", f"{revision}^{{commit}}").strip()


def read_changes(repository: Path, base: str, head: str) -> tuple[FileChange, ...]:
    """Return every file the range touched.

    Renames are reported as a deletion plus an addition, so each path maps to
    one side of the range. Paths are read NUL-separated (-z), so git prints
    them unquoted, whatever characters they hold.
    """
    range_arguments = ("-z", "--no-renames", "--no-ext-diff", base, head)
    status_fields = run_git(repository, "diff", "--name-status", *range_arguments).split("\0")
    status_by_path = dict(zip(status_fields[1::2], status_fields[0::2]))
    changes: list[FileChange] = []
    for row in run_git(repository, "diff", "--numstat", *range_arguments).split("\0"):
        if not row:
            continue
        additions, deletions, path = row.split("\t", 2)
        # git prints "-" for both counts of a binary file.
        is_binary = additions == "-"
        changes.append(
            FileChange(
                path=path,
                status=status_by_path.get(path, "M"),
                additions=0 if is_binary else int(additions),
                deletions=0 if is_binary else int(deletions),
                is_binary=is_binary,
            )
        )
    return tuple(changes)


def read_file_lines(
    repository: Path, base: str, head: str, path: str, change: FileChange | None
) -> tuple[DiffLine, ...] | None:
    """Return the lines of one file at head, or None when head has no such text file."""
    if change is not None and describe_unexcerptable_change(change) is not None:
        return None
    if change is None:
        if not run_git(repository, "cat-file", "-t", f"{head}:{path}", check=False).startswith("blob"):
            return None
        return tuple(build_context_lines(run_git(repository, "show", f"{head}:{path}")))
    diff_text = run_git(
        repository, "diff", f"-U{FULL_FILE_CONTEXT}", "--no-color", "--no-renames",
        "--no-ext-diff", base, head, "--", path,
    )
    return tuple(parse_unified_diff(diff_text))


def read_range_snapshot(
    base: str, head: str, paths: Sequence[str], repository: Path
) -> RangeSnapshot:
    """Return the changed files of base..head and the lines of the given paths.

    Raises RuntimeError when a revision does not name a commit.
    """
    base_commit = resolve_commit(repository, base)
    head_commit = resolve_commit(repository, head)
    changes = read_changes(repository, base_commit, head_commit)
    change_by_path = {change.path: change for change in changes}
    lines_by_path: dict[str, tuple[DiffLine, ...]] = {}
    for path in paths:
        lines = read_file_lines(repository, base_commit, head_commit, path, change_by_path.get(path))
        if lines is not None:
            lines_by_path[path] = lines
    return RangeSnapshot(
        changes=changes, lines_by_path=lines_by_path, base_commit=base_commit, head_commit=head_commit
    )


def detect_image_type(head_bytes: bytes) -> str | None:
    """Return the media type of a PNG, JPEG, GIF or WebP file from its first bytes."""
    for signature, media_type in IMAGE_TYPE_BY_SIGNATURE.items():
        if head_bytes.startswith(signature):
            return media_type
    if head_bytes[:4] == b"RIFF" and head_bytes[8:12] == b"WEBP":
        return "image/webp"
    return None


def list_figures(walkthrough: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return every figure of the walkthrough, in reading order."""
    holders = [
        walkthrough["motivation"],
        *walkthrough["approach"]["points"],
        *walkthrough["steps"],
    ]
    return [figure for holder in holders for figure in holder.get("figures", [])]


def resolve_figure_path(figure: Mapping[str, Any], figure_directory: Path) -> Path:
    """Return the file a figure names; a relative path starts at figure_directory."""
    return figure_directory / Path(figure["path"]).expanduser()


def check_figure_file(figure_path: Path) -> str | None:
    """Return why a figure file cannot be embedded, or None when it can."""
    if not figure_path.is_file():
        return f"figure {figure_path} does not exist"
    if figure_path.stat().st_size > MAX_FIGURE_BYTES:
        return f"figure {figure_path} is larger than {MAX_FIGURE_BYTES // 1024} KiB; shrink or crop it"
    with figure_path.open("rb") as figure_file:
        if detect_image_type(figure_file.read(16)) is None:
            return f"figure {figure_path} is not a PNG, JPEG, GIF or WebP image"
    return None


def check_figures(walkthrough: Mapping[str, Any], figure_directory: Path) -> list[str]:
    """Return a problem per figure the page cannot embed, and one when all are too large together."""
    figure_paths = [resolve_figure_path(figure, figure_directory) for figure in list_figures(walkthrough)]
    problems = [problem for problem in map(check_figure_file, figure_paths) if problem]
    if problems:
        return problems
    total_bytes = sum(figure_path.stat().st_size for figure_path in figure_paths)
    if total_bytes > MAX_TOTAL_FIGURE_BYTES:
        return [
            f"the figures add up to {total_bytes // 1024} KiB, more than "
            f"{MAX_TOTAL_FIGURE_BYTES // 1024} KiB; use fewer or smaller images"
        ]
    return []


def embed_figure(figure_path: Path) -> str:
    """Return a figure file as a data: URI; the file must pass check_figure_file."""
    content = figure_path.read_bytes()
    media_type = detect_image_type(content[:16])
    return f"data:{media_type};base64,{base64.b64encode(content).decode('ascii')}"


@dataclass(frozen=True)
class ExcerptReference:
    """Where one excerpt sits: its step, its file, its lines, its points and notes.

    note_ids_by_line maps a head-side line number to the HTML ids of the notes
    written for that line. point_ids are the points the excerpt serves, and
    note_points_by_line narrows them for a line whose note names its own.
    """

    step_number: int
    excerpt_number: int
    path: str
    start_line: int
    end_line: int
    note_ids_by_line: Mapping[int, tuple[str, ...]]
    point_ids: tuple[str, ...] = ()
    note_points_by_line: Mapping[int, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class AnnotatedLine:
    """One code line with the steps, points and notes that explain it."""

    line: DiffLine
    step_numbers: tuple[int, ...]
    note_ids: tuple[str, ...]
    point_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Hunk:
    """A run of adjacent shown lines; is_explained is true when a step shows one of them."""

    indexes: tuple[int, ...]
    is_explained: bool
    changed_count: int


@dataclass(frozen=True)
class FileCoverage:
    """How much of one changed file the walkthrough explains.

    explained_count is how many of its changed lines an excerpt covers;
    has_unexplained_hunk is true when the full diff folds a hunk of it away;
    skip_reason is set for a file that "skipped" lists.
    """

    path: str
    change: FileChange
    explained_count: int
    has_unexplained_hunk: bool
    skip_reason: str | None


@dataclass(frozen=True)
class SplitRow:
    """One row of a side-by-side diff: indexes of the old-side and new-side lines.

    A context line fills both sides with the same index; None leaves a side empty.
    """

    left: int | None
    right: int | None


@dataclass(frozen=True)
class PageContext:
    """What every part of the page needs to color a point and find its figures.

    tone_by_point maps a point id to its color class ("tone-1").
    """

    tone_by_point: Mapping[str, str]
    figure_directory: Path


def build_note_id(step_number: int, excerpt_number: int, note_number: int) -> str:
    """Return the HTML id of one note; unique within the page."""
    return f"note-{step_number}-{excerpt_number}-{note_number}"


def build_excerpt_id(step_number: int, excerpt_number: int) -> str:
    """Return the HTML id of one excerpt of the detail pane."""
    return f"excerpt-{step_number}-{excerpt_number}"


def build_excerpt_reference(
    step_number: int, excerpt_number: int, step: Mapping[str, Any], excerpt: Mapping[str, Any]
) -> ExcerptReference:
    """Return the reference of one excerpt, with the points it and its notes serve."""
    note_ids_by_line: dict[int, tuple[str, ...]] = {}
    note_points_by_line: dict[int, tuple[str, ...]] = {}
    for note_number, note in enumerate(excerpt.get("notes", []), start=1):
        note_id = build_note_id(step_number, excerpt_number, note_number)
        note_ids_by_line[note["line"]] = (*note_ids_by_line.get(note["line"], ()), note_id)
        if "points" in note:
            merged = (*note_points_by_line.get(note["line"], ()), *note["points"])
            note_points_by_line[note["line"]] = tuple(dict.fromkeys(merged))
    return ExcerptReference(
        step_number=step_number,
        excerpt_number=excerpt_number,
        path=excerpt["path"],
        start_line=excerpt["start_line"],
        end_line=excerpt["end_line"],
        note_ids_by_line=note_ids_by_line,
        point_ids=tuple(excerpt.get("points", step["points"])),
        note_points_by_line=note_points_by_line,
    )


def list_excerpt_references(walkthrough: Mapping[str, Any]) -> list[ExcerptReference]:
    """Return one reference per excerpt, in reading order."""
    return [
        build_excerpt_reference(step_number, excerpt_number, step, excerpt)
        for step_number, step in enumerate(walkthrough["steps"], start=1)
        for excerpt_number, excerpt in enumerate(step["excerpts"], start=1)
    ]


def list_line_points(line: DiffLine, covering: Sequence[ExcerptReference]) -> tuple[str, ...]:
    """Return the points a line serves: its note's points when the note names them."""
    points: list[str] = []
    for reference in covering:
        narrowed = reference.note_points_by_line.get(line.new_line) if line.new_line is not None else None
        points.extend(narrowed or reference.point_ids)
    return tuple(dict.fromkeys(points))


def annotate_lines(
    lines: Sequence[DiffLine], references: Sequence[ExcerptReference]
) -> list[AnnotatedLine]:
    """Return every line of one file with the steps, points and notes of the given excerpts.

    The references must all name the file the lines come from.
    """
    annotated: list[AnnotatedLine] = []
    for line, anchor in zip(lines, anchor_deletions(lines)):
        covering = [reference for reference in references if reference.start_line <= anchor <= reference.end_line]
        note_ids = [
            note_id
            for reference in covering
            if line.new_line is not None
            for note_id in reference.note_ids_by_line.get(line.new_line, ())
        ]
        step_numbers = dict.fromkeys(reference.step_number for reference in covering)
        annotated.append(
            AnnotatedLine(
                line=line,
                step_numbers=tuple(step_numbers),
                note_ids=tuple(note_ids),
                point_ids=list_line_points(line, covering),
            )
        )
    return annotated


def select_visible_indexes(annotated: Sequence[AnnotatedLine]) -> list[int]:
    """Return the indexes worth showing when the whole file would be too much.

    A line is shown when a step shows it, or when it sits within
    CONTEXT_LINE_COUNT lines of a change.
    """
    visible: set[int] = set()
    for index, entry in enumerate(annotated):
        if entry.step_numbers:
            visible.add(index)
        if entry.line.kind != "context":
            first = max(0, index - CONTEXT_LINE_COUNT)
            last = min(len(annotated) - 1, index + CONTEXT_LINE_COUNT)
            visible.update(range(first, last + 1))
    return sorted(visible)


def split_hunks(annotated: Sequence[AnnotatedLine], indexes: Sequence[int]) -> list[Hunk]:
    """Return the shown lines cut into runs of adjacent lines."""
    return [
        Hunk(
            indexes=tuple(run),
            is_explained=any(annotated[index].step_numbers for index in run),
            changed_count=sum(1 for index in run if annotated[index].line.kind != "context"),
        )
        for run in split_runs(indexes)
    ]


def should_collapse_file_sections(file_count: int) -> bool:
    """Return whether the full diff opens with every file folded, as it does for a large change."""
    return file_count > COLLAPSE_FILE_THRESHOLD


def count_unexplained_additions(walkthrough: Mapping[str, Any], snapshot: RangeSnapshot) -> int:
    """Return how many added lines of the excerpted files no step shows."""
    references = list_excerpt_references(walkthrough)
    return sum(
        1
        for path, lines in snapshot.lines_by_path.items()
        for entry in annotate_lines(lines, [reference for reference in references if reference.path == path])
        if entry.line.kind == "add" and not entry.step_numbers
    )


def assign_tones(points: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Return the color class of each point; the classes follow the reading order."""
    return {point["id"]: f"tone-{index}" for index, point in enumerate(points, start=1)}


def build_page_context(walkthrough: Mapping[str, Any], figure_directory: Path) -> PageContext:
    """Return the point colors and the figure directory the page is drawn with."""
    return PageContext(
        tone_by_point=assign_tones(walkthrough["approach"]["points"]), figure_directory=figure_directory
    )


def order_points(point_ids: Sequence[str], context: PageContext) -> list[str]:
    """Return the given points once each, in reading order."""
    return [point for point in context.tone_by_point if point in point_ids]


def render_tone_marks(point_ids: Sequence[str], context: PageContext) -> str:
    """Return one colored mark per point, for a gutter or a change-map segment."""
    return "".join(f'<i class="{context.tone_by_point[point]}"></i>' for point in point_ids)


def count_explained_lines(lines: Sequence[DiffLine], references: Sequence[ExcerptReference]) -> int:
    """Return how many changed lines of one file at least one of the excerpts covers."""
    return sum(
        1 for entry in annotate_lines(lines, references) if entry.line.kind != "context" and entry.step_numbers
    )


def build_file_coverage(
    change: FileChange, references: Sequence[ExcerptReference], snapshot: RangeSnapshot,
    skip_reason: str | None,
) -> FileCoverage:
    """Return how much of one changed file the walkthrough explains."""
    lines = snapshot.lines_by_path.get(change.path, ())
    annotated = annotate_lines(lines, references) if lines else []
    hunks = split_hunks(annotated, select_visible_indexes(annotated)) if annotated else []
    return FileCoverage(
        path=change.path,
        change=change,
        explained_count=count_explained_lines(lines, references) if lines else 0,
        has_unexplained_hunk=skip_reason is None and any(not hunk.is_explained for hunk in hunks),
        skip_reason=skip_reason,
    )


def build_file_coverages(walkthrough: Mapping[str, Any], snapshot: RangeSnapshot) -> list[FileCoverage]:
    """Return the coverage of every changed file, sorted by path."""
    references = list_excerpt_references(walkthrough)
    reason_by_path = {entry["path"]: entry["reason"] for entry in walkthrough.get("skipped", [])}
    return [
        build_file_coverage(
            change, [reference for reference in references if reference.path == change.path], snapshot,
            reason_by_path.get(change.path),
        )
        for change in sorted(snapshot.changes, key=lambda change: change.path)
    ]


def format_delta(change: FileChange) -> str:
    """Return the added and deleted line counts of a file as short text."""
    return "binary" if change.is_binary else f"+{change.additions} / -{change.deletions}"


def render_coverage_summary(coverages: Sequence[FileCoverage]) -> str:
    """Return the one-line account of which files the walkthrough explains and which it skips."""
    explained = sum(1 for entry in coverages if entry.skip_reason is None)
    skipped = len(coverages) - explained
    unexplained = sum(1 for entry in coverages if entry.has_unexplained_hunk)
    return (
        f'<p class="coverage">{explained} {"file" if explained == 1 else "files"} explained, '
        f"{skipped} skipped, {unexplained} with unexplained hunks.</p>"
    )


def render_browse_link(snapshot: RangeSnapshot) -> str:
    """Return the overview's link to the full diff, with the number of changed files."""
    count = len(snapshot.changes)
    return f'<a href="#bottom-up" class="browse-all">Browse the full diff ({count} {"file" if count == 1 else "files"})</a>'


def describe_explained_share(explained_count: int, changed_count: int) -> str:
    """Return "explained", "partly explained" or "not explained" for a file's changed lines."""
    if explained_count == 0:
        return "not explained"
    return "explained" if explained_count >= changed_count else "partly explained"


def format_line_number(number: int | None) -> str:
    """Return a line number for a gutter cell, blank on the side that lacks the line."""
    return "" if number is None else str(number)


def render_line_attributes(entry: AnnotatedLine, context: PageContext, has_notes: bool) -> str:
    """Return the attributes that identify a code line and name its steps, points and notes.

    The page script reads data-old and data-new to find the line, and
    data-steps, data-points and data-notes to decide what a hover shows. A
    line with a note takes keyboard focus.
    """
    line = entry.line
    attributes = ""
    if line.old_line is not None:
        attributes += f' data-old="{line.old_line}"'
    if line.new_line is not None:
        attributes += f' data-new="{line.new_line}"'
    if entry.step_numbers:
        attributes += f' data-steps="{" ".join(str(number) for number in entry.step_numbers)}"'
        attributes += f' data-points="{" ".join(order_points(entry.point_ids, context))}"'
    if entry.note_ids and has_notes:
        attributes += f' data-notes="{" ".join(entry.note_ids)}" tabindex="0"'
    return attributes


def render_code_row(entry: AnnotatedLine, context: PageContext) -> str:
    """Return one code line as a row of the unified table."""
    line = entry.line
    row_class = f"line {line.kind} has-note" if entry.note_ids else f"line {line.kind}"
    return (
        f'<tr class="{row_class}"{render_line_attributes(entry, context, True)}>'
        f'<td class="tones">{render_tone_marks(order_points(entry.point_ids, context), context)}</td>'
        f'<td class="num">{format_line_number(line.old_line)}</td>'
        f'<td class="num">{format_line_number(line.new_line)}</td>'
        f'<td class="mark">{"?" if entry.note_ids else ""}</td>'
        f'<td class="sign">{SIGN_BY_LINE_KIND[line.kind]}</td>'
        f'<td class="code">{escape_html(line.text)}</td>'
        "</tr>"
    )


def render_split_half(entry: AnnotatedLine | None, side: str, context: PageContext) -> str:
    """Return one side of a split row; the new side carries a context line's notes.

    Notes name new-side line numbers, so a line shown on the old side never
    carries them and a context line does not take keyboard focus twice.
    """
    if entry is None:
        return '<td class="half filler"></td>'
    line = entry.line
    has_notes = side == "new" and bool(entry.note_ids)
    half_class = f"line half {side} {line.kind}" + (" has-note" if has_notes else "")
    number = line.old_line if side == "old" else line.new_line
    return (
        f'<td class="{half_class}"{render_line_attributes(entry, context, has_notes)}>'
        f'<span class="tones">{render_tone_marks(order_points(entry.point_ids, context), context)}</span>'
        f'<span class="num">{format_line_number(number)}</span>'
        f'<span class="mark">{"?" if has_notes else ""}</span>'
        f'<span class="sign">{SIGN_BY_LINE_KIND[line.kind]}</span>'
        f'<span class="code">{escape_html(line.text)}</span></td>'
    )


def render_split_row(row: SplitRow, annotated: Sequence[AnnotatedLine], context: PageContext) -> str:
    """Return one aligned row of the side-by-side table."""
    left = annotated[row.left] if row.left is not None else None
    right = annotated[row.right] if row.right is not None else None
    return f'<tr class="split-row">{render_split_half(left, "old", context)}{render_split_half(right, "new", context)}</tr>'


def pair_split_rows(annotated: Sequence[AnnotatedLine], indexes: Sequence[int]) -> list[SplitRow]:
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
        kind = annotated[index].line.kind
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
    """Return whether every row leaves the same side empty, as in an added or deleted file."""
    return all(row.left is None for row in rows) or all(row.right is None for row in rows)


def render_both_tables(unified: str, split: str, is_block_one_sided: bool) -> str:
    """Return the unified and the side-by-side table of one block of code; the page shows one.

    A one-sided block keeps its unified table even in split view, because
    half of the split table would stay empty.
    """
    scroll_class = "scroll one-sided" if is_block_one_sided else "scroll"
    return (
        f'<div class="{scroll_class}"><table class="diff unified">\n{unified}\n</table>'
        f'<table class="diff split"><colgroup><col><col></colgroup>\n{split}\n</table></div>'
    )


def render_code_table(
    annotated: Sequence[AnnotatedLine], indexes: Sequence[int], context: PageContext
) -> str:
    """Return the chosen lines as a unified and a split table, with gap rows where lines are left out."""
    unified_rows: list[str] = []
    split_rows: list[str] = []
    paired: list[SplitRow] = []
    for position, run in enumerate(split_runs(indexes)):
        if position:
            unified_rows.append(render_gap_row(CODE_TABLE_COLUMN_COUNT))
            split_rows.append(render_gap_row(SPLIT_TABLE_COLUMN_COUNT))
        unified_rows.extend(render_code_row(annotated[index], context) for index in run)
        run_rows = pair_split_rows(annotated, run)
        paired.extend(run_rows)
        split_rows.extend(render_split_row(row, annotated, context) for row in run_rows)
    return render_both_tables("\n".join(unified_rows), "\n".join(split_rows), is_one_sided(paired))


def render_hunk_bodies(rows: str, hunk: Hunk, number: int, column_count: int) -> str:
    """Return one hunk as a table body, folded behind a toggle when no step explains it.

    data-hunk pairs the toggle of the unified table with the one of the
    split table, so unfolding a hunk in one view unfolds it in both.
    """
    if hunk.is_explained:
        return f'<tbody class="hunk">\n{rows}\n</tbody>'
    noun = "line" if hunk.changed_count == 1 else "lines"
    return (
        f'<tbody class="hunk-toggle" data-hunk="{number}"><tr><td colspan="{column_count}">'
        f'<button type="button" class="hunk-show" aria-expanded="false">Show {hunk.changed_count} unexplained changed {noun}</button>'
        f'</td></tr></tbody><tbody class="hunk is-unexplained" hidden>\n{rows}\n</tbody>'
    )


def render_hunked_table(annotated: Sequence[AnnotatedLine], context: PageContext) -> str:
    """Return the shown lines of a file, unified and split, with every hunk no step explains folded away."""
    unified_bodies: list[str] = []
    split_bodies: list[str] = []
    paired: list[SplitRow] = []
    for number, hunk in enumerate(split_hunks(annotated, select_visible_indexes(annotated))):
        if number:
            unified_bodies.append(f'<tbody class="gap">{render_gap_row(CODE_TABLE_COLUMN_COUNT)}</tbody>')
            split_bodies.append(f'<tbody class="gap">{render_gap_row(SPLIT_TABLE_COLUMN_COUNT)}</tbody>')
        unified_rows = "\n".join(render_code_row(annotated[index], context) for index in hunk.indexes)
        hunk_rows = pair_split_rows(annotated, hunk.indexes)
        paired.extend(hunk_rows)
        split_rows = "\n".join(render_split_row(row, annotated, context) for row in hunk_rows)
        unified_bodies.append(render_hunk_bodies(unified_rows, hunk, number, CODE_TABLE_COLUMN_COUNT))
        split_bodies.append(render_hunk_bodies(split_rows, hunk, number, SPLIT_TABLE_COLUMN_COUNT))
    return render_both_tables("\n".join(unified_bodies), "\n".join(split_bodies), is_one_sided(paired))


def render_note_store(walkthrough: Mapping[str, Any]) -> str:
    """Return every note once, hidden; the page script copies a note where it is asked for."""
    notes: list[str] = []
    for step_number, step in enumerate(walkthrough["steps"], start=1):
        for excerpt_number, excerpt in enumerate(step["excerpts"], start=1):
            for note_number, note in enumerate(excerpt.get("notes", []), start=1):
                notes.append(
                    f'<div class="note" id="{build_note_id(step_number, excerpt_number, note_number)}">'
                    f'<p class="question">{render_inline_markdown(note["question"])}</p>'
                    f'{render_markdown_subset(note["answer"])}</div>'
                )
    return "\n".join(notes)


def render_figures(holder: Mapping[str, Any], context: PageContext) -> str:
    """Return the figures of a motivation, point or step as thumbnails that enlarge on click."""
    figures = [
        '<figure class="shot">'
        f'<button type="button" class="thumb" aria-label="Enlarge: {escape_html(figure["caption"])}">'
        f'<img src="{embed_figure(resolve_figure_path(figure, context.figure_directory))}" '
        f'alt="{escape_html(figure["caption"])}" loading="lazy"></button>'
        f"<figcaption>{render_inline_markdown(figure['caption'])}</figcaption></figure>"
        for figure in holder.get("figures", [])
    ]
    return f'<div class="figures">{"".join(figures)}</div>' if figures else ""


def render_point_key(point_id: str, context: PageContext) -> str:
    """Return the colored letter that names a point."""
    tone = context.tone_by_point[point_id]
    return f'<span class="point-key {tone}">{format_point_key(tone)}</span>'


def count_files_by_point(walkthrough: Mapping[str, Any]) -> dict[str, int]:
    """Return how many distinct files the excerpts of each point show."""
    paths_by_point: dict[str, set[str]] = {}
    for reference in list_excerpt_references(walkthrough):
        for point_id in reference.point_ids:
            paths_by_point.setdefault(point_id, set()).add(reference.path)
    return {point_id: len(paths) for point_id, paths in paths_by_point.items()}


def extract_first_paragraph(text: str) -> str:
    """Return the first paragraph of markdown text as one line."""
    return " ".join(text.strip().split("\n\n")[0].split())


def render_idea_row(point: Mapping[str, Any], file_count: int, context: PageContext) -> str:
    """Return the overview row of an approach point: letter, full title, first paragraph, file count."""
    point_id = point["id"]
    return (
        f'<li><button type="button" class="idea-row" data-point="{point_id}">'
        f"{render_point_key(point_id, context)}"
        f'<span class="idea-body"><span class="idea-title">{escape_html(point["title"])}</span>'
        f'<span class="idea-text">{render_inline_markdown(extract_first_paragraph(point["text"]))}</span></span>'
        f'<span class="idea-files">{file_count} {"file" if file_count == 1 else "files"}</span>'
        '<span class="chevron" aria-hidden="true">&rsaquo;</span></button></li>'
    )


def render_point_context(point: Mapping[str, Any], context: PageContext) -> str:
    """Return what the detail pane shows above the code of a selected point."""
    point_id = point["id"]
    return (
        f'<section class="detail-context" data-context="point-{point_id}" hidden>'
        f'<div class="prose">{render_markdown_subset(point["text"])}</div>'
        f"{render_figures(point, context)}</section>"
    )


def render_excerpt_detail(reference: ExcerptReference, snapshot: RangeSnapshot, context: PageContext) -> str:
    """Return one excerpt as a collapsible block: a one-line summary, then its code."""
    annotated = annotate_lines(snapshot.lines_by_path[reference.path], [reference])
    indexes = [index for index, entry in enumerate(annotated) if entry.step_numbers]
    points = order_points(reference.point_ids, context)
    return (
        f'<details class="excerpt" id="{build_excerpt_id(reference.step_number, reference.excerpt_number)}" '
        f'data-step="{reference.step_number}" data-points="{" ".join(points)}" '
        f'data-path="{escape_html(reference.path)}" data-start="{reference.start_line}" '
        f'data-end="{reference.end_line}" open>'
        f'<summary><span class="excerpt-path">{escape_html(reference.path)}</span>'
        f'<span class="lines">L{reference.start_line}-{reference.end_line}</span>'
        f'<button type="button" class="to-diff" data-path="{escape_html(reference.path)}" '
        f'data-start="{reference.start_line}">Full diff</button></summary>'
        f"{render_code_table(annotated, indexes, context)}</details>"
    )


def render_step_section(
    step_number: int, step: Mapping[str, Any], references: Sequence[ExcerptReference], snapshot: RangeSnapshot,
    context: PageContext,
) -> str:
    """Return one step of the reading view: its title and summary, then its excerpts.

    The page shows the section under every idea the step serves.
    """
    excerpts = "\n".join(render_excerpt_detail(reference, snapshot, context) for reference in references)
    return (
        f'<section class="step-section" data-step="{step_number}" data-points="{" ".join(step["points"])}" hidden>'
        f'<h3 class="step-heading"><span class="step-label">Step {step_number}</span>{escape_html(step["title"])}</h3>'
        f'<div class="prose step-summary">{render_markdown_subset(step["summary"])}</div>'
        f'{render_figures(step, context)}<p class="also" hidden></p>\n{excerpts}</section>'
    )


def render_step_sections(walkthrough: Mapping[str, Any], snapshot: RangeSnapshot, context: PageContext) -> str:
    """Return every step of the reading view in reading order."""
    references = list_excerpt_references(walkthrough)
    return "\n".join(
        render_step_section(
            number, step, [reference for reference in references if reference.step_number == number], snapshot, context
        )
        for number, step in enumerate(walkthrough["steps"], start=1)
    )


def render_chain_step(step_number: int, step: Mapping[str, Any]) -> str:
    """Return the bottom-up card of one step, shown when a line of that step is hovered."""
    return (
        f'<article class="chain-step" data-step="{step_number}" hidden>'
        f'<h4><span class="step-number">{step_number}</span>{escape_html(step["title"])}</h4>'
        f'<div class="prose">{render_markdown_subset(step["summary"])}</div></article>'
    )


def render_chain_point(point: Mapping[str, Any], context: PageContext) -> str:
    """Return the bottom-up card of one point, shown when a line of its steps is hovered."""
    point_id = point["id"]
    return (
        f'<article class="chain-point" data-point="{point_id}" hidden>'
        f"<h4>{render_point_key(point_id, context)}{escape_html(point['title'])}</h4>"
        f'<div class="prose">{render_markdown_subset(point["text"])}</div></article>'
    )


def render_file_section(
    number: int, entry: FileCoverage, annotated: Sequence[AnnotatedLine], is_collapsed: bool,
    context: PageContext,
) -> str:
    """Return the full-diff section of one file: a sticky header that folds its code."""
    changed = entry.change.additions + entry.change.deletions
    share = describe_explained_share(entry.explained_count, changed)
    return (
        f'<section class="file" data-path="{escape_html(entry.path)}" id="file-{number}">\n'
        f'<h3 class="file-head"><button type="button" class="file-toggle" '
        f'aria-expanded="{"false" if is_collapsed else "true"}" aria-controls="file-body-{number}">'
        f'<span class="status">{escape_html(entry.change.status)}</span>'
        f"<code>{escape_html(entry.path)}</code>"
        f'<span class="delta">{format_delta(entry.change)}</span>'
        f'<span class="explained" title="{entry.explained_count} of {changed} changed lines explained">'
        f"{share}</span></button></h3>\n"
        f'<div class="file-body" id="file-body-{number}"{" hidden" if is_collapsed else ""}>'
        f"{render_hunked_table(annotated, context)}</div>\n</section>"
    )


def render_file_sections(
    walkthrough: Mapping[str, Any], snapshot: RangeSnapshot, coverages: Sequence[FileCoverage],
    context: PageContext,
) -> str:
    """Return a full-diff section per explained file, in path order."""
    references = list_excerpt_references(walkthrough)
    shown = [entry for entry in coverages if entry.skip_reason is None and entry.path in snapshot.lines_by_path]
    is_collapsed = should_collapse_file_sections(len(shown))
    return "\n".join(
        render_file_section(
            number, entry,
            annotate_lines(snapshot.lines_by_path[entry.path], [reference for reference in references if reference.path == entry.path]),
            is_collapsed, context,
        )
        for number, entry in enumerate(shown, start=1)
    )


def render_skipped_group(coverages: Sequence[FileCoverage]) -> str:
    """Return the skipped files as one folded list at the end of the full diff."""
    skipped = [entry for entry in coverages if entry.skip_reason is not None]
    if not skipped:
        return ""
    items = "".join(
        f'<li><code>{escape_html(entry.path)}</code> <span class="delta">{format_delta(entry.change)}</span> '
        f"{render_inline_markdown(entry.skip_reason or '')}</li>"
        for entry in skipped
    )
    noun = "file" if len(skipped) == 1 else "files"
    return (
        f'<details class="skipped-group"><summary>{len(skipped)} skipped {noun}</summary>'
        f'<ul class="skipped-list">{items}</ul></details>'
    )


def render_pull_request(reference: str) -> str:
    """Return the pull request as a link, or as plain text when it is no web URL."""
    escaped = escape_html(reference)
    if reference.startswith(("https://", "http://")):
        return f'<a href="{escaped}">{escaped}</a>'
    return escaped


def format_short_revision(commit: str, revision: str) -> str:
    """Return the first 7 characters of a resolved commit, or the revision as written."""
    return commit[:SHORT_COMMIT_LENGTH] if commit else revision


def render_meta_rows(walkthrough: Mapping[str, Any], snapshot: RangeSnapshot, generated_at: str) -> str:
    """Return the <dt>/<dd> pairs of the folded details about the range."""
    value_by_label = {
        "Branch": escape_html(walkthrough.get("branch", "")),
        "Range": escape_html(walkthrough.get("range", "")),
        "Pull request": render_pull_request(walkthrough.get("pull_request", "")),
        "Base": f'<code>{escape_html(snapshot.base_commit or walkthrough["base"])}</code>',
        "Head": f'<code>{escape_html(snapshot.head_commit or walkthrough["head"])}</code>',
        "Generated": escape_html(generated_at),
    }
    return "\n".join(
        f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in value_by_label.items() if value
    )


def render_size(snapshot: RangeSnapshot) -> str:
    """Return the size of the change as short text: files and added/deleted lines."""
    additions = sum(change.additions for change in snapshot.changes)
    deletions = sum(change.deletions for change in snapshot.changes)
    noun = "file" if len(snapshot.changes) == 1 else "files"
    return (
        f'{len(snapshot.changes)} {noun} <span class="plus">+{additions}</span> '
        f'<span class="minus">-{deletions}</span>'
    )


def render_overview_values(walkthrough: Mapping[str, Any], context: PageContext) -> dict[str, str]:
    """Return the template values of the overview: summary, why, flowchart, ideas."""
    approach = walkthrough["approach"]
    diagram = approach.get("diagram")
    file_count_by_point = count_files_by_point(walkthrough)
    return {
        "summary": render_inline_markdown(walkthrough["summary"]),
        "motivation": render_markdown_subset(walkthrough["motivation"]["text"]),
        "motivation_figures": render_figures(walkthrough["motivation"], context),
        "idea_rows": "\n".join(
            render_idea_row(point, file_count_by_point.get(point["id"], 0), context) for point in approach["points"]
        ),
        "diagram": render_diagram_svg(diagram, context.tone_by_point) if diagram else "",
    }


def render_detail_values(
    walkthrough: Mapping[str, Any], snapshot: RangeSnapshot, context: PageContext
) -> dict[str, str]:
    """Return the template values the detail pane and the bottom-up chain draw from."""
    points = walkthrough["approach"]["points"]
    numbered_steps = list(enumerate(walkthrough["steps"], start=1))
    return {
        "detail_contexts": "\n".join(render_point_context(point, context) for point in points),
        "step_sections": render_step_sections(walkthrough, snapshot, context),
        "chain_steps": "\n".join(render_chain_step(number, step) for number, step in numbered_steps),
        "chain_points": "\n".join(render_chain_point(point, context) for point in points),
        "note_store": render_note_store(walkthrough),
    }


def render_html_page(
    walkthrough: Mapping[str, Any],
    snapshot: RangeSnapshot,
    template_text: str,
    generated_at: str,
    figure_directory: Path,
) -> str:
    """Return the HTML page; the walkthrough must already pass check_walkthrough and check_figures."""
    context = build_page_context(walkthrough, figure_directory)
    language = walkthrough.get("language", "")
    coverages = build_file_coverages(walkthrough, snapshot)
    values = {
        "title": escape_html(walkthrough["title"]),
        "lang_attribute": f' lang="{escape_html(language)}"' if language else "",
        "size": render_size(snapshot),
        "short_base": escape_html(format_short_revision(snapshot.base_commit, walkthrough["base"])),
        "short_head": escape_html(format_short_revision(snapshot.head_commit, walkthrough["head"])),
        "meta_rows": render_meta_rows(walkthrough, snapshot, generated_at),
        **render_overview_values(walkthrough, context),
        "coverage_summary": render_coverage_summary(coverages),
        "browse_link": render_browse_link(snapshot),
        **render_detail_values(walkthrough, snapshot, context),
        "file_sections": render_file_sections(walkthrough, snapshot, coverages, context),
        "skipped_group": render_skipped_group(coverages),
        "generated_at": escape_html(generated_at),
    }
    return substitute_template(template_text, values)


def read_template(template_path: Path = TEMPLATE_PATH) -> str:
    """Return the HTML template text."""
    return template_path.read_text(encoding="utf-8")


def report_problems(walkthrough_path: Path, problems: Sequence[str]) -> None:
    """Print the problems to stderr, one per line."""
    print(f"error: {walkthrough_path} has {len(problems)} problem(s):", file=sys.stderr)
    for problem in problems:
        print(f"  - {problem}", file=sys.stderr)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("walkthrough", help="path to walkthrough.json")
    parser.add_argument(
        "--check", action="store_true", help="check the walkthrough and write nothing"
    )
    parser.add_argument("--output-dir", help=f"directory to write {HTML_REPORT_NAME} into")
    parser.add_argument(
        "--open", action="store_true", help="open the written page in the default browser"
    )
    parser.add_argument(
        "--repository", help="checkout to read the code from (default: the current one)"
    )
    parser.add_argument("--template", help=f"HTML template to use (default: {TEMPLATE_PATH})")
    args = parser.parse_args(argv)
    if not args.check and not args.output_dir:
        parser.error("--output-dir is required unless --check is given")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    walkthrough_path = Path(args.walkthrough)
    figure_directory = walkthrough_path.resolve().parent
    generated_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    try:
        walkthrough = load_walkthrough(walkthrough_path)
        repository = Path(args.repository) if args.repository else find_repository_root()
        snapshot = read_range_snapshot(
            walkthrough["base"], walkthrough["head"], list_excerpt_paths(walkthrough), repository
        )
        problems = [
            *check_walkthrough(walkthrough, snapshot),
            *check_figures(walkthrough, figure_directory),
        ]
        if problems:
            report_problems(walkthrough_path, problems)
            return 1
        if args.check:
            print(f"OK: {walkthrough_path} passes every check")
            return 0
        template_text = read_template(Path(args.template) if args.template else TEMPLATE_PATH)
        page = render_html_page(walkthrough, snapshot, template_text, generated_at, figure_directory)
        output_dir = Path(args.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        page_path = (output_dir / HTML_REPORT_NAME).resolve()
        page_path.write_text(page, encoding="utf-8")
    except (ValueError, OSError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"wrote {page_path}")
    unexplained_count = count_unexplained_additions(walkthrough, snapshot)
    if unexplained_count:
        print(
            f"NOTE: {unexplained_count} added line(s) in the excerpted files belong to no "
            "step; the code-first view shows them without an explanation"
        )
    if args.open and not webbrowser.open(page_path.as_uri()):
        print(f"NOTE: no browser could be started; open {page_path} by hand")
    return 0


if __name__ == "__main__":
    sys.exit(main())
