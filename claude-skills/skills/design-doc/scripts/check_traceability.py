#!/usr/bin/env python3
"""Find gaps in the traceability matrix of a design document.

Without --base, the script checks the design alone: every requirement needs a
matrix row, a design element, and a verification method. With --base, it also
compares the matrix with the commits since that base: referenced files and
names must exist, and every changed file must be linked to a requirement.

The script never runs the tests that the matrix names, so a "pass" is the
author's claim.

Exit status: 0 without gaps, 1 with gaps, 2 when the input cannot be read.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Union

REQUIREMENT_COLUMNS = ("ID", "Requirement", "Assumption", "Origin")
MATRIX_COLUMNS = ("ID", "Design", "Code", "Verification", "Result")
SUPPORTING_ROW_ID = "-"

REQUIREMENT_ID_PATTERN = re.compile(r"R\d+")
DERIVED_ORIGIN_PATTERN = re.compile(r"from (R\d+(?:, *R\d+)*)")
METHOD_PATTERN = re.compile(r"(test|analysis|inspection|demo)\b")
REFERENCE_PATTERN = re.compile(r"`([^`]+)`")
CELL_SEPARATOR_PATTERN = re.compile(r"(?<!\\)\|")
FENCE_PATTERN = re.compile(r" {0,3}(```|~~~)")


class DesignFormatError(Exception):
    """The document does not hold two well-formed tables."""


class GitError(Exception):
    """Git could not list the changed files."""


class Result(Enum):
    PLANNED = "planned"
    PASS = "pass"
    FAIL = "fail"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class Requested:
    """The user asked for the requirement."""


@dataclass(frozen=True)
class Proposed:
    """The author added the requirement, and the user has to confirm it."""


@dataclass(frozen=True)
class Derived:
    """The requirement follows from other requirements."""

    parent_ids: tuple[str, ...]


Origin = Union[Requested, Proposed, Derived]


@dataclass(frozen=True)
class Requirement:
    id: str
    statement: str
    origin: Origin


@dataclass(frozen=True)
class Reference:
    """A file, a directory that ends in "/", or a name inside a file.

    The name is empty when the reference covers the whole path.
    """

    path: str
    name: str

    def covers(self, changed_path: str) -> bool:
        if self.path.endswith("/"):
            return changed_path.startswith(self.path)
        return changed_path == self.path


@dataclass(frozen=True)
class Trace:
    """The matrix row of one requirement."""

    requirement_id: str
    design: str
    code: tuple[Reference, ...]
    verification: str
    result: Result

    def is_verified_by_test(self) -> bool:
        return self.verification.startswith("test")

    def list_test_references(self) -> tuple[Reference, ...]:
        # The backticks of a demo or an inspection hold commands, not paths.
        return parse_references(self.verification) if self.is_verified_by_test() else ()


@dataclass(frozen=True)
class SupportingChange:
    """A matrix row for files that serve no requirement, such as a changelog."""

    reason: str
    code: tuple[Reference, ...]


@dataclass(frozen=True)
class Design:
    requirements: tuple[Requirement, ...]
    traces: tuple[Trace, ...]
    supporting_changes: tuple[SupportingChange, ...]


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Find gaps in a traceability matrix.")
    parser.add_argument("document", help='a Markdown file, or "-" for standard input')
    parser.add_argument(
        "--base", default="", help="also check the commits since this git revision"
    )
    options = parser.parse_args(arguments)
    try:
        design = parse_design(read_document(options.document))
        gaps = find_design_gaps(design)
        if options.base:
            repository = Path(run_git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
            changed_paths = list_changed_paths(repository, options.base)
            gaps += find_change_gaps(design, repository, changed_paths)
    except (DesignFormatError, GitError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print_report(design, gaps)
    return 1 if gaps else 0


def read_document(name: str) -> str:
    return sys.stdin.read() if name == "-" else Path(name).read_text(encoding="utf-8")


def print_report(design: Design, gaps: Sequence[str]) -> None:
    for gap in gaps:
        print(gap)
    unverified_ids = [
        trace.requirement_id for trace in design.traces if trace.result is Result.UNVERIFIED
    ]
    if unverified_ids:
        print(f"Unverified: {', '.join(unverified_ids)}")
    print(f"{len(design.requirements)} requirements, {len(gaps)} gaps")


def parse_design(document: str) -> Design:
    """Read both tables. Raises DesignFormatError when one is missing or malformed."""
    matrix_rows = read_table(document, MATRIX_COLUMNS)
    requirements = tuple(
        parse_requirement(row) for row in read_table(document, REQUIREMENT_COLUMNS)
    )
    traces = tuple(parse_trace(row) for row in matrix_rows if row["ID"] != SUPPORTING_ROW_ID)
    reject_duplicates([requirement.id for requirement in requirements])
    reject_duplicates([trace.requirement_id for trace in traces])
    return Design(
        requirements=requirements,
        traces=traces,
        supporting_changes=tuple(
            SupportingChange(reason=row["Design"], code=parse_references(row["Code"]))
            for row in matrix_rows
            if row["ID"] == SUPPORTING_ROW_ID
        ),
    )


def read_table(document: str, columns: Sequence[str]) -> list[dict[str, str]]:
    """Return the rows of the first table whose header is exactly the columns."""
    lines = drop_fenced_blocks(document.splitlines())
    for index, line in enumerate(lines):
        if split_cells(line) != list(columns):
            continue
        rows: list[dict[str, str]] = []
        # The line after the header is the "| --- |" delimiter row.
        for row_line in lines[index + 2 :]:
            if not row_line.lstrip().startswith("|"):
                break
            cells = split_cells(row_line)
            if len(cells) != len(columns):
                raise DesignFormatError(
                    f"expected {len(columns)} cells, found {len(cells)} cells: {row_line}"
                )
            rows.append(dict(zip(columns, cells)))
        return rows
    raise DesignFormatError(f"no table with the columns {', '.join(columns)}")


def drop_fenced_blocks(lines: Sequence[str]) -> list[str]:
    """Remove code blocks, so that an example table is not read as the matrix."""
    kept_lines: list[str] = []
    open_fence = ""
    for line in lines:
        fence = FENCE_PATTERN.match(line)
        if fence and not open_fence:
            open_fence = fence.group(1)
        elif fence and fence.group(1) == open_fence:
            open_fence = ""
        elif not open_fence:
            kept_lines.append(line)
    return kept_lines


def split_cells(line: str) -> list[str]:
    stripped_line = line.strip()
    if not stripped_line.startswith("|"):
        return []
    cells = CELL_SEPARATOR_PATTERN.split(stripped_line)[1:]
    if cells and not cells[-1].strip():
        cells.pop()
    return [cell.strip().replace(r"\|", "|") for cell in cells]


def parse_requirement(row: Mapping[str, str]) -> Requirement:
    requirement_id = parse_requirement_id(row["ID"])
    return Requirement(
        id=requirement_id,
        statement=row["Requirement"],
        origin=parse_origin(requirement_id, row["Origin"]),
    )


def parse_requirement_id(text: str) -> str:
    if not REQUIREMENT_ID_PATTERN.fullmatch(text):
        raise DesignFormatError(f"expected an ID such as R1, found {text!r}")
    return text


def parse_origin(requirement_id: str, text: str) -> Origin:
    if text == "request":
        return Requested()
    if text == "proposed":
        return Proposed()
    derived = DERIVED_ORIGIN_PATTERN.fullmatch(text)
    if derived:
        return Derived(parent_ids=tuple(REQUIREMENT_ID_PATTERN.findall(derived.group(1))))
    raise DesignFormatError(
        f"{requirement_id}: unknown origin {text!r} (use request, proposed, or from R1)"
    )


def parse_trace(row: Mapping[str, str]) -> Trace:
    requirement_id = parse_requirement_id(row["ID"])
    try:
        result = Result(row["Result"])
    except ValueError:
        known_results = ", ".join(result.value for result in Result)
        raise DesignFormatError(
            f"{requirement_id}: unknown result {row['Result']!r} (use {known_results})"
        ) from None
    return Trace(
        requirement_id=requirement_id,
        design=row["Design"],
        code=parse_references(row["Code"]),
        verification=row["Verification"],
        result=result,
    )


def parse_references(cell: str) -> tuple[Reference, ...]:
    references: list[Reference] = []
    for text in REFERENCE_PATTERN.findall(cell):
        path, _, name = text.partition("::")
        references.append(Reference(path=path, name=name))
    return tuple(references)


def reject_duplicates(ids: Sequence[str]) -> None:
    for index, requirement_id in enumerate(ids):
        if requirement_id in ids[:index]:
            raise DesignFormatError(f"{requirement_id} appears twice in one table")


def find_design_gaps(design: Design) -> list[str]:
    """Return one message per broken link between requirement, design, and check."""
    requirement_ids = {requirement.id for requirement in design.requirements}
    traced_ids = {trace.requirement_id for trace in design.traces}
    gaps: list[str] = []
    for requirement in design.requirements:
        if requirement.id not in traced_ids:
            gaps.append(f"{requirement.id}: no row in the traceability matrix")
        if isinstance(requirement.origin, Derived):
            gaps += [
                f"{requirement.id}: derived from {parent_id}, which does not exist"
                for parent_id in requirement.origin.parent_ids
                if parent_id not in requirement_ids
            ]
    for trace in design.traces:
        if trace.requirement_id not in requirement_ids:
            gaps.append(f"{trace.requirement_id}: in the matrix, but not in the requirements")
        if not trace.design:
            gaps.append(f"{trace.requirement_id}: no design element")
        if not METHOD_PATTERN.match(trace.verification):
            gaps.append(
                f"{trace.requirement_id}: verification must start with"
                " test, analysis, inspection, or demo"
            )
    for change in design.supporting_changes:
        if not change.reason:
            paths = ", ".join(reference.path for reference in change.code)
            gaps.append(f"{paths}: supports no requirement, and the Design cell gives no reason")
    return gaps


def find_change_gaps(
    design: Design, repository: Path, changed_paths: Sequence[str]
) -> list[str]:
    """Return one message per mismatch between the matrix and the change."""
    gaps: list[str] = []
    linked_references = [
        reference for change in design.supporting_changes for reference in change.code
    ]
    for trace in design.traces:
        test_references = trace.list_test_references()
        references = (*trace.code, *test_references)
        linked_references += references
        if not trace.code:
            gaps.append(f"{trace.requirement_id}: names no code in backticks")
        if trace.is_verified_by_test() and not test_references:
            gaps.append(f"{trace.requirement_id}: names no test in backticks")
        if trace.result in (Result.PLANNED, Result.FAIL):
            gaps.append(f"{trace.requirement_id}: result is {trace.result.value}")
        gaps += [
            f"{trace.requirement_id}: {problem}"
            for reference in references
            for problem in find_reference_problems(reference, repository, changed_paths)
        ]
    gaps += [
        f"{path}: changed, but linked to no requirement"
        for path in changed_paths
        if not any(reference.covers(path) for reference in linked_references)
    ]
    return gaps


def find_reference_problems(
    reference: Reference, repository: Path, changed_paths: Sequence[str]
) -> list[str]:
    path = repository / reference.path
    if not path.exists():
        is_deleted_by_change = not reference.name and reference.path in changed_paths
        return [] if is_deleted_by_change else [f"{reference.path} does not exist"]
    if not reference.name:
        return []
    if not path.is_file():
        return [f"{reference.path} is not a file"]
    # "Class::method" names each part, and each part must occur as a whole word.
    content = path.read_text(encoding="utf-8", errors="replace")
    return [
        f"{reference.path} does not contain {part}"
        for part in reference.name.split("::")
        if not re.search(rf"(?<!\w){re.escape(part)}(?!\w)", content)
    ]


def list_changed_paths(repository: Path, base: str) -> list[str]:
    """Return the paths, deleted ones included, that commits since base touch."""
    output = run_git(
        repository, "diff", "--name-only", "--no-renames", "-z", f"{base}...HEAD", "--"
    )
    return [path for path in output.split("\0") if path]


def run_git(directory: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments], cwd=directory, capture_output=True, text=True, check=False
    )
    if completed.returncode != 0:
        raise GitError(completed.stderr.strip())
    return completed.stdout


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
