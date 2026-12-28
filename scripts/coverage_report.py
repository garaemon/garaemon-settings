#!/usr/bin/env python3
"""Runs the Python tests under coverage.py and prints the coverage as Markdown.

Usage: uv run --locked scripts/coverage_report.py [base ref]
           [--emacs-lisp-lcov FILE]

The report lists the totals and a table of files. With a base ref, diff-cover
adds the coverage of the lines changed since the merge base with that ref. The
Emacs Lisp coverage comes from an LCOV file of emacs.d/scripts/ert-coverage.el.
.github/workflows/coverage.yml posts the report to the pull request.

The script still prints the report when a test suite fails, then exits with 1.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import cast

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class TestSuite:
    """A test run, given as the arguments that follow `coverage run`.

    The last argument is the test directory, relative to directory.
    """

    # Relative to the repository root.
    directory: str
    arguments: tuple[str, ...]


PYTEST_ARGUMENTS = ("-m", "pytest", "tests")
UNITTEST_ARGUMENTS = ("-m", "unittest", "discover", "-s", "scripts")
# GitHub rejects a comment above 65536 characters. The rest of the report needs
# the difference.
MAX_CHANGED_LINES_LENGTH = 40_000
DA_PATTERN = re.compile(r"DA:\d+,\d+")
# The scripts under dot_local/bin carry no .py extension.
PYTHON_PATHSPECS = ("*.py", "dotfiles/dot_local/bin/*")
EMACS_LISP_PATHSPECS = (
    "emacs.d/init.el",
    "emacs.d/early-init.el",
    "emacs.d/lisp/*.el",
    "emacs.d/benchmarks/*.el",
)
TEST_SUITES = (
    TestSuite(".", PYTEST_ARGUMENTS),
    TestSuite("dotfiles", PYTEST_ARGUMENTS),
    TestSuite("emacs.d", PYTEST_ARGUMENTS),
    TestSuite(".", UNITTEST_ARGUMENTS),
    TestSuite("claude-skills", ("-m", "unittest", "discover", "-s", "scripts/tests")),
    TestSuite("claude-skills/skills/branch-review", UNITTEST_ARGUMENTS),
    TestSuite("claude-skills/skills/design-doc", UNITTEST_ARGUMENTS),
    TestSuite("claude-skills/skills/gist-report", UNITTEST_ARGUMENTS),
    TestSuite("claude-skills/skills/review-bot-prs", UNITTEST_ARGUMENTS),
)


@dataclass(frozen=True)
class SuiteResult:
    suite: TestSuite
    passed: bool
    # The standard output and the standard error, interleaved.
    output: str


@dataclass(frozen=True)
class TotalsOnly:
    """Report the total coverage without the changed lines."""


@dataclass(frozen=True)
class ChangedLines:
    """Also report the lines changed since the merge base with base_ref."""

    base_ref: str


ReportRequest = TotalsOnly | ChangedLines


@dataclass(frozen=True)
class Options:
    request: ReportRequest
    # Absolute.
    emacs_lisp_lcov_files: tuple[Path, ...]


@dataclass(frozen=True)
class CoverageTotal:
    """The line coverage of one file or of all files in one language."""

    name: str
    covered_lines: int
    executable_lines: int


@dataclass(frozen=True)
class CoverageSummary:
    """The coverage of the files in one language."""

    total: CoverageTotal
    files: tuple[CoverageTotal, ...]


def main(arguments: Sequence[str]) -> int:
    """Print the report and return 0, or 1 when a suite or a command fails."""
    options = parse_options(arguments)
    with tempfile.TemporaryDirectory() as work_directory:
        suite_results = run_test_suites(TEST_SUITES, Path(work_directory))
        failed_results = [result for result in suite_results if not result.passed]
        for result in failed_results:
            print(result.output, file=sys.stderr)
            print(f"error: tests failed: {result.suite}", file=sys.stderr)
        try:
            report = build_report(options, Path(work_directory))
        except subprocess.CalledProcessError as error:
            print(f"error: {error}\n{error.stdout}{error.stderr}", file=sys.stderr)
            return 1
    print("\n".join(report))
    return 1 if failed_results else 0


def parse_options(arguments: Sequence[str]) -> Options:
    parser = argparse.ArgumentParser(description="Report the test coverage.")
    parser.add_argument(
        "base_ref",
        nargs="?",
        default="",
        help="also report the lines changed since the merge base with this ref",
    )
    parser.add_argument(
        "--emacs-lisp-lcov",
        action="append",
        default=[],
        metavar="FILE",
        help="also report the Emacs Lisp coverage in this LCOV file",
    )
    parsed_arguments = parser.parse_args(arguments)
    base_ref: str = parsed_arguments.base_ref
    lcov_files: list[str] = parsed_arguments.emacs_lisp_lcov
    return Options(
        request=ChangedLines(base_ref=base_ref) if base_ref else TotalsOnly(),
        emacs_lisp_lcov_files=tuple(Path(file).absolute() for file in lcov_files),
    )


def run_test_suites(
    suites: Sequence[TestSuite], work_directory: Path
) -> list[SuiteResult]:
    """Run the suites in parallel, each writing data files to work_directory."""
    with ThreadPoolExecutor(max_workers=os.cpu_count()) as executor:
        return list(
            executor.map(lambda suite: run_test_suite(suite, work_directory), suites)
        )


def run_test_suite(suite: TestSuite, work_directory: Path) -> SuiteResult:
    # coverage.py resolves a relative source against the directory of the
    # suite, so pyproject.toml cannot name the repository root.
    command = build_coverage_command("run", f"--source={REPO_ROOT}", *suite.arguments)
    completed = subprocess.run(
        command,
        cwd=REPO_ROOT / suite.directory,
        env=build_coverage_environment(work_directory),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return SuiteResult(
        suite=suite, passed=completed.returncode == 0, output=completed.stdout
    )


def build_report(options: Options, work_directory: Path) -> list[str]:
    """Return the Markdown lines for the Python data files in work_directory.

    The Emacs Lisp files of options join the same report.
    """
    python_lcov_file = work_directory / "coverage.lcov"
    summaries = [summarize_python(work_directory, python_lcov_file)]
    unmeasured_section: list[str] = []
    for lcov_file in options.emacs_lisp_lcov_files:
        summary = summarize_lcov("Emacs Lisp", lcov_file.read_text(), REPO_ROOT)
        summaries.append(summary)
        source_files = list_source_files(REPO_ROOT, EMACS_LISP_PATHSPECS)
        unmeasured_section += render_unmeasured_files(source_files, summary.files)
    all_files = [file for summary in summaries for file in summary.files]
    # The blank line keeps GitHub from joining two totals into one paragraph.
    totals = [
        line for summary in summaries for line in (render_total(summary.total), "")
    ]
    heading = ["## Test Coverage", "", *totals]
    file_sections = [*render_file_table(all_files), *unmeasured_section]
    request = options.request
    match request:
        case TotalsOnly():
            return [*heading, *file_sections]
        case ChangedLines(base_ref):
            lcov_files = [python_lcov_file, *options.emacs_lisp_lcov_files]
            markdown = measure_changed_lines(lcov_files, base_ref, REPO_ROOT)
            folded_markdown = fold_snippets(markdown, MAX_CHANGED_LINES_LENGTH)
            return [*heading, *demote_headings(folded_markdown), "", *file_sections]


def summarize_python(work_directory: Path, lcov_file: Path) -> CoverageSummary:
    """Combine the data files in work_directory, and also write them to lcov_file."""
    json_file = work_directory / "coverage.json"
    environment = build_coverage_environment(work_directory)
    # Leave out untracked files, such as the Emacs packages in emacs.d/elpa.
    source_files = list_source_files(REPO_ROOT, PYTHON_PATHSPECS)
    include_option = f"--include={','.join(source_files)}"
    for command in (
        build_coverage_command("combine"),
        build_coverage_command("json", include_option, "-o", str(json_file)),
        build_coverage_command("lcov", include_option, "-o", str(lcov_file)),
    ):
        run_command(command, REPO_ROOT, environment)
    return parse_coverage_summary(json_file.read_text())


def list_source_files(repository: Path, pathspecs: Sequence[str]) -> list[str]:
    """Return the tracked paths that match, relative to the repository root."""
    return subprocess.run(
        ["git", "ls-files", "--", *pathspecs],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()


def build_coverage_command(subcommand: str, *arguments: str) -> list[str]:
    rcfile_option = f"--rcfile={REPO_ROOT / 'pyproject.toml'}"
    return [sys.executable, "-m", "coverage", subcommand, rcfile_option, *arguments]


def build_coverage_environment(work_directory: Path) -> dict[str, str]:
    return {**os.environ, "COVERAGE_FILE": str(work_directory / ".coverage")}


def run_command(
    command: Sequence[str], directory: Path, environment: dict[str, str]
) -> None:
    """Run a command quietly. Raises CalledProcessError, which holds the output."""
    subprocess.run(
        command,
        cwd=directory,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )


def measure_changed_lines(
    lcov_files: Sequence[Path], base_ref: str, repository: Path
) -> str:
    """Return the diff-cover Markdown for the lines changed since base_ref.

    Raises CalledProcessError when diff-cover fails, such as for an unknown ref.
    """
    with tempfile.TemporaryDirectory() as output_directory:
        markdown_file = Path(output_directory, "diff-cover.md")
        run_command(
            [
                sys.executable,
                "-m",
                "diff_cover.diff_cover_tool",
                *map(str, lcov_files),
                f"--compare-branch={base_ref}",
                "--format",
                f"markdown:{markdown_file}",
            ],
            repository,
            dict(os.environ),
        )
        return markdown_file.read_text()


def parse_coverage_summary(report_json: str) -> CoverageSummary:
    """Parse the output of `coverage json`. Raises ValueError when malformed."""
    report = read_object(json.loads(report_json), "report")
    files = read_object(report.get("files"), "files")
    return CoverageSummary(
        total=parse_total("Python", report.get("totals")),
        files=tuple(
            parse_total(path, read_object(file, path).get("summary"))
            for path, file in files.items()
        ),
    )


def summarize_lcov(language: str, lcov: str, repository: Path) -> CoverageSummary:
    """Count the lines of an LCOV report whose paths lie in repository.

    Raises ValueError for a malformed report, or for one without any file.
    """
    records = [record for record in lcov.split("end_of_record") if record.strip()]
    if not records:
        raise ValueError(f"the {language} LCOV report lists no file")
    files = tuple(summarize_lcov_record(record, repository) for record in records)
    return CoverageSummary(
        total=CoverageTotal(
            name=language,
            covered_lines=sum(file.covered_lines for file in files),
            executable_lines=sum(file.executable_lines for file in files),
        ),
        files=files,
    )


def summarize_lcov_record(record: str, repository: Path) -> CoverageTotal:
    lines = record.strip().splitlines()
    source_paths = [
        line.removeprefix("SF:") for line in lines if line.startswith("SF:")
    ]
    if len(source_paths) != 1:
        raise ValueError(f"expected one SF line in the LCOV record: {record:.200}")
    # A line record is DA:<line number>,<hits>.
    hits = [int(line.split(",")[1]) for line in lines if DA_PATTERN.fullmatch(line)]
    if len(hits) != sum(line.startswith("DA:") for line in lines):
        raise ValueError(f"malformed DA line in the LCOV record of {source_paths[0]}")
    return CoverageTotal(
        name=Path(source_paths[0]).relative_to(repository).as_posix(),
        covered_lines=sum(hit > 0 for hit in hits),
        executable_lines=len(hits),
    )


def parse_total(name: str, value: object) -> CoverageTotal:
    counts = read_object(value, name)
    return CoverageTotal(
        name=name,
        covered_lines=read_count(counts, "covered_lines"),
        executable_lines=read_count(counts, "num_statements"),
    )


def read_object(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} is not a JSON object")
    # json.loads makes objects with string keys, which isinstance cannot narrow.
    return cast(dict[str, object], value)


def read_count(container: dict[str, object], key: str) -> int:
    value = container.get(key)
    if not isinstance(value, int):
        raise ValueError(f"JSON field {key!r} is not an integer")
    return value


def format_percent(covered: int, executable: int) -> str:
    """Return the share as a percent with one decimal place, such as `9.0%`.

    Integer arithmetic rounds half up exactly, where a float share such as
    0.5005 sits just below the half. No executable lines count as 100.0%.
    """
    if executable == 0:
        return "100.0%"
    permille = (2000 * covered + executable) // (2 * executable)
    return f"{permille // 10}.{permille % 10}%"


def render_total(total: CoverageTotal) -> str:
    percent = format_percent(total.covered_lines, total.executable_lines)
    return (
        f"**{total.name}**: {percent}"
        f" ({total.covered_lines} / {total.executable_lines} lines)"
    )


def render_file_table(files: Sequence[CoverageTotal]) -> list[str]:
    """Return a collapsible table of the files, least covered first."""
    sorted_files = sorted(
        files,
        key=lambda file: (
            file.covered_lines / max(file.executable_lines, 1),
            file.name,
        ),
    )
    rows = [
        f"| {file.name} | {format_percent(file.covered_lines, file.executable_lines)}"
        f" | {file.covered_lines} / {file.executable_lines} |"
        for file in sorted_files
    ]
    return [
        "<details>",
        "<summary>Coverage by file</summary>",
        "",
        "| File | Coverage | Covered lines |",
        "| --- | ---: | ---: |",
        *rows,
        "",
        "</details>",
    ]


def render_unmeasured_files(
    source_files: Sequence[str], measured_files: Sequence[CoverageTotal]
) -> list[str]:
    """Return a collapsible list of the source files missing from the coverage."""
    measured_names = {file.name for file in measured_files}
    unmeasured_files = [path for path in source_files if path not in measured_names]
    if not unmeasured_files:
        return []
    return [
        "",
        "<details>",
        f"<summary>{len(unmeasured_files)} Emacs Lisp files without coverage data"
        " (not in the total)</summary>",
        "",
        *(f"- {path}" for path in unmeasured_files),
        "",
        "</details>",
    ]


def fold_snippets(markdown: str, max_length: int) -> str:
    """Fold the source snippets of diff-cover into one collapsible per file.

    The list of missing line numbers and the summary stay visible. The snippets
    are dropped when markdown exceeds max_length.
    """
    file_list, summary_heading, rest = markdown.partition("## Summary\n")
    # A heading with the path starts the snippets of each file. Every source
    # line carries a line number, so no source line looks like a heading.
    summary, *file_sections = rest.split("\n## ")
    overview = (file_list + summary_heading + summary).rstrip("\n") + "\n"
    if not file_sections or len(markdown) > max_length:
        return overview
    folded_sections = [fold_file_section(section) for section in file_sections]
    return "\n".join([overview, *folded_sections])


def fold_file_section(section: str) -> str:
    """Turn the path line and the snippets that follow into a collapsible."""
    path, _, snippets = section.partition("\n")
    body = snippets.strip().removesuffix("---").rstrip()
    return f"<details>\n<summary>{path}</summary>\n\n{body}\n\n</details>\n"


def demote_headings(markdown: str) -> list[str]:
    """Move the headings of diff-cover below the heading of this report."""
    return [
        "##" + line if line.startswith("#") else line for line in markdown.splitlines()
    ]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
