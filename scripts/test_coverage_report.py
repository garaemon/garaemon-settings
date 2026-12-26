"""Tests for scripts/coverage_report.py that never start a real test suite."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import coverage_report
from coverage_report import (
    ChangedLines,
    CoverageSummary,
    CoverageTotal,
    Options,
    SuiteResult,
    TestSuite,
    TotalsOnly,
)

SAMPLE_COVERAGE_JSON = json.dumps(
    {
        "files": {
            "scripts/b.py": {"summary": {"covered_lines": 4, "num_statements": 4}},
            "scripts/c.py": {"summary": {"covered_lines": 1, "num_statements": 2}},
            "scripts/a.py": {"summary": {"covered_lines": 1, "num_statements": 2}},
        },
        "totals": {"covered_lines": 6, "num_statements": 8},
    }
)
SAMPLE_SUMMARY = CoverageSummary(
    total=CoverageTotal(name="Python", covered_lines=6, executable_lines=8),
    files=(
        CoverageTotal(name="scripts/b.py", covered_lines=4, executable_lines=4),
        CoverageTotal(name="scripts/c.py", covered_lines=1, executable_lines=2),
        CoverageTotal(name="scripts/a.py", covered_lines=1, executable_lines=2),
    ),
)
# lint.yml runs these tests without the dev dependency group.
HAS_DIFF_COVER = importlib.util.find_spec("diff_cover") is not None
SAMPLE_DIFF_COVER_OVERVIEW = (
    "# Diff Coverage\n## Diff: main\n\n- a.py (50%): Missing lines 3\n\n"
    "## Summary\n\n- **Coverage**: 50%\n"
)
SAMPLE_DIFF_COVER_MARKDOWN = (
    SAMPLE_DIFF_COVER_OVERVIEW
    + "\n\n## a.py\n\nsnippet a\n\n\n---\n\n"
    + "\n\n## b.py\n\nsnippet b\n\n\n---\n\n"
)
SAMPLE_SUITE = TestSuite(directory="scripts", arguments=("-m", "unittest"))
# Git hooks set variables such as GIT_DIR, which would point git at the real
# repository. coverage.py sets COVERAGE_ variables when it measures these tests,
# and a nested coverage.py would write into the outer measurement.
ISOLATED_ENVIRONMENT = {
    name: value
    for name, value in os.environ.items()
    if not name.startswith(("GIT_", "COVERAGE_"))
}


class ParseOptionsTest(unittest.TestCase):
    def test_should_report_totals_only_without_base_ref(self) -> None:
        self.assertEqual(
            coverage_report.parse_options([]),
            Options(request=TotalsOnly(), emacs_lisp_lcov_files=()),
        )

    def test_should_report_changed_lines_with_base_ref(self) -> None:
        self.assertEqual(
            coverage_report.parse_options(["origin/main"]).request,
            ChangedLines(base_ref="origin/main"),
        )

    def test_should_resolve_emacs_lisp_lcov_file(self) -> None:
        self.assertEqual(
            coverage_report.parse_options(
                ["--emacs-lisp-lcov", "ert.lcov"]
            ).emacs_lisp_lcov_files,
            (Path.cwd() / "ert.lcov",),
        )


class SummarizeLcovTest(unittest.TestCase):
    def test_should_count_lines_of_each_file(self) -> None:
        lcov = (
            "SF:/repo/emacs.d/lisp/a.el\nDA:1,2\nDA:2,0\nend_of_record\n"
            "SF:/repo/emacs.d/lisp/b.el\nDA:7,1\nend_of_record\n"
        )
        self.assertEqual(
            coverage_report.summarize_lcov("Emacs Lisp", lcov, Path("/repo")),
            CoverageSummary(
                total=CoverageTotal("Emacs Lisp", covered_lines=2, executable_lines=3),
                files=(
                    CoverageTotal("emacs.d/lisp/a.el", 1, 2),
                    CoverageTotal("emacs.d/lisp/b.el", 1, 1),
                ),
            ),
        )

    def test_should_reject_empty_report(self) -> None:
        with self.assertRaises(ValueError):
            coverage_report.summarize_lcov("Emacs Lisp", "", Path("/repo"))

    def test_should_reject_malformed_line_record(self) -> None:
        with self.assertRaises(ValueError):
            coverage_report.summarize_lcov(
                "Emacs Lisp", "SF:/repo/a.el\nDA:1\nend_of_record\n", Path("/repo")
            )


class ParseCoverageSummaryTest(unittest.TestCase):
    def test_should_read_totals_and_files(self) -> None:
        self.assertEqual(
            coverage_report.parse_coverage_summary(SAMPLE_COVERAGE_JSON),
            SAMPLE_SUMMARY,
        )

    def test_should_reject_text_count(self) -> None:
        malformed_json = SAMPLE_COVERAGE_JSON.replace(
            '"covered_lines": 6', '"covered_lines": "6"'
        )
        with self.assertRaises(ValueError):
            coverage_report.parse_coverage_summary(malformed_json)

    def test_should_reject_report_without_totals(self) -> None:
        with self.assertRaises(ValueError):
            coverage_report.parse_coverage_summary('{"files": {}}')


class RenderTest(unittest.TestCase):
    def test_should_round_half_up_to_one_decimal_place(self) -> None:
        # 1001 / 2000 is 0.5005, which a float holds just below the half.
        self.assertEqual(coverage_report.format_percent(1001, 2000), "50.1%")

    def test_should_treat_file_without_statements_as_fully_covered(self) -> None:
        self.assertEqual(coverage_report.format_percent(0, 0), "100.0%")

    def test_should_print_total(self) -> None:
        self.assertEqual(
            coverage_report.render_total(SAMPLE_SUMMARY.total),
            "**Python**: 75.0% (6 / 8 lines)",
        )

    def test_should_list_files_least_covered_first(self) -> None:
        table = coverage_report.render_file_table(SAMPLE_SUMMARY.files)
        self.assertEqual(
            [line for line in table if ".py" in line],
            [
                "| scripts/a.py | 50.0% | 1 / 2 |",
                "| scripts/c.py | 50.0% | 1 / 2 |",
                "| scripts/b.py | 100.0% | 4 / 4 |",
            ],
        )

    def test_should_list_files_without_coverage_data(self) -> None:
        self.assertEqual(
            coverage_report.render_unmeasured_files(
                ["scripts/a.py", "scripts/z.py"], SAMPLE_SUMMARY.files
            )[-3],
            "- scripts/z.py",
        )

    def test_should_omit_unmeasured_section_when_every_file_is_measured(self) -> None:
        self.assertEqual(
            coverage_report.render_unmeasured_files(
                ["scripts/a.py"], SAMPLE_SUMMARY.files
            ),
            [],
        )

    def test_should_demote_headings_only(self) -> None:
        self.assertEqual(
            coverage_report.demote_headings("# Diff Coverage\ntext\n"),
            ["### Diff Coverage", "text"],
        )

    def test_should_fold_snippets_of_each_file(self) -> None:
        self.assertEqual(
            coverage_report.fold_snippets(SAMPLE_DIFF_COVER_MARKDOWN, 1000),
            SAMPLE_DIFF_COVER_OVERVIEW
            + "\n<details>\n<summary>a.py</summary>\n\nsnippet a\n\n</details>\n"
            + "\n<details>\n<summary>b.py</summary>\n\nsnippet b\n\n</details>\n",
        )

    def test_should_drop_snippets_but_keep_overview_over_limit(self) -> None:
        self.assertEqual(
            coverage_report.fold_snippets(SAMPLE_DIFF_COVER_MARKDOWN, 10),
            SAMPLE_DIFF_COVER_OVERVIEW,
        )

    def test_should_keep_report_without_snippets(self) -> None:
        markdown = "# Diff Coverage\n## Diff: main\n\nNo lines.\n"
        self.assertEqual(coverage_report.fold_snippets(markdown, 1000), markdown)


class TestSuitesTest(unittest.TestCase):
    def test_should_name_existing_directories(self) -> None:
        missing_directories = [
            suite.directory
            for suite in coverage_report.TEST_SUITES
            if not (coverage_report.REPO_ROOT / suite.directory).is_dir()
        ]
        self.assertEqual(missing_directories, [])

    def test_should_cover_every_directory_with_python_tests(self) -> None:
        tracked_tests = subprocess.run(
            ["git", "ls-files", "--", "*/test_*.py", "test_*.py"],
            cwd=coverage_report.REPO_ROOT,
            env=ISOLATED_ENVIRONMENT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()
        test_directories = {
            Path(path).parent.as_posix()
            for path in tracked_tests
            if "/templates/" not in path
        }
        suite_directories = {
            Path(suite.directory, suite.arguments[-1]).as_posix()
            for suite in coverage_report.TEST_SUITES
        }
        self.assertEqual(test_directories, suite_directories)


class MainTest(unittest.TestCase):
    def run_main(self, suite_passed: bool) -> int:
        suite_result = SuiteResult(
            suite=SAMPLE_SUITE, passed=suite_passed, output="suite output"
        )
        self.standard_output = io.StringIO()
        self.standard_error = io.StringIO()
        with (
            mock.patch.object(
                coverage_report, "run_test_suites", return_value=[suite_result]
            ),
            mock.patch.object(
                coverage_report, "build_report", return_value=["## Report"]
            ),
            contextlib.redirect_stdout(self.standard_output),
            contextlib.redirect_stderr(self.standard_error),
        ):
            return coverage_report.main([])

    def test_should_succeed_when_every_suite_passes(self) -> None:
        self.assertEqual(self.run_main(suite_passed=True), 0)

    def test_should_fail_when_a_suite_fails(self) -> None:
        self.assertEqual(self.run_main(suite_passed=False), 1)

    def test_should_still_print_report_when_a_suite_fails(self) -> None:
        self.run_main(suite_passed=False)
        self.assertEqual(self.standard_output.getvalue(), "## Report\n")

    def test_should_print_output_of_failed_suite_to_stderr(self) -> None:
        self.run_main(suite_passed=False)
        self.assertIn("suite output", self.standard_error.getvalue())


class RepositoryTest(unittest.TestCase):
    """Uses a repository whose working tree adds two lines to a.py."""

    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        # git reports the resolved path, such as /private/var for /var on macOS.
        self.repository = Path(temporary_directory.name).resolve()
        environment_patch = mock.patch.dict(
            os.environ, ISOLATED_ENVIRONMENT, clear=True
        )
        environment_patch.start()
        self.addCleanup(environment_patch.stop)
        self.run_git("init", "--quiet")
        source_file = self.repository / "a.py"
        source_file.write_text("first = 1\n")
        self.run_git("add", "a.py")
        self.run_git("commit", "--quiet", "--message", "Commit")
        source_file.write_text("first = 1\nif first > 1:\n    third = 3\n")
        self.lcov_file = self.repository / "coverage.lcov"
        self.lcov_file.write_text("SF:a.py\nDA:1,1\nDA:2,1\nDA:3,0\nend_of_record\n")

    def run_git(self, *arguments: str) -> None:
        # The options replace the user's global identity, signing, and hooks.
        subprocess.run(
            [
                "git",
                "-c", "user.name=Test",
                "-c", "user.email=test@example.com",
                "-c", "commit.gpgsign=false",
                "-c", "core.hooksPath=/dev/null",
                *arguments,
            ],
            cwd=self.repository,
            check=True,
        )  # fmt: skip

    def test_should_list_tracked_files_only(self) -> None:
        (self.repository / "untracked.py").write_text("first = 1\n")
        self.assertEqual(
            coverage_report.list_source_files(self.repository, ("*.py",)), ["a.py"]
        )

    @unittest.skipUnless(HAS_DIFF_COVER, "diff-cover is not installed")
    def test_should_count_changed_lines_only(self) -> None:
        markdown = coverage_report.measure_changed_lines(
            [self.lcov_file], "HEAD", self.repository
        )
        self.assertIn("**Coverage**: 50%", markdown)

    @unittest.skipUnless(HAS_DIFF_COVER, "diff-cover is not installed")
    def test_should_match_absolute_paths_of_lcov(self) -> None:
        self.lcov_file.write_text(
            f"SF:{self.repository / 'a.py'}\nDA:2,1\nDA:3,0\nend_of_record\n"
        )
        markdown = coverage_report.measure_changed_lines(
            [self.lcov_file], "HEAD", self.repository
        )
        self.assertIn("**Coverage**: 50%", markdown)

    @unittest.skipUnless(HAS_DIFF_COVER, "diff-cover is not installed")
    def test_should_raise_on_unknown_base_ref(self) -> None:
        with self.assertRaises(subprocess.CalledProcessError):
            coverage_report.measure_changed_lines(
                [self.lcov_file], "no-such-ref", self.repository
            )

    def run_sample_suite(self, script: str) -> SuiteResult:
        """Run a script of the repository under coverage.py as a test suite."""
        (self.repository / "pyproject.toml").write_text(
            "[tool.coverage.run]\nparallel = true\n"
        )
        with mock.patch.object(coverage_report, "REPO_ROOT", self.repository):
            return coverage_report.run_test_suites(
                [TestSuite(directory=".", arguments=(script,))], self.repository
            )[0]

    def build_sample_report(self, *arguments: str) -> list[str]:
        self.run_sample_suite("a.py")
        with mock.patch.object(coverage_report, "REPO_ROOT", self.repository):
            return coverage_report.build_report(
                coverage_report.parse_options(arguments), self.repository
            )

    @unittest.skipUnless(HAS_DIFF_COVER, "the dev group is not installed")
    def test_should_mark_suite_with_nonzero_exit_as_failed(self) -> None:
        (self.repository / "broken.py").write_text("raise SystemExit(1)\n")
        self.assertFalse(self.run_sample_suite("broken.py").passed)

    @unittest.skipUnless(HAS_DIFF_COVER, "the dev group is not installed")
    def test_should_report_measured_total(self) -> None:
        self.assertIn("**Python**: 66.7% (2 / 3 lines)", self.build_sample_report())

    @unittest.skipUnless(HAS_DIFF_COVER, "the dev group is not installed")
    def test_should_omit_changed_lines_without_base_ref(self) -> None:
        self.assertNotIn("### Diff Coverage", self.build_sample_report())

    @unittest.skipUnless(HAS_DIFF_COVER, "the dev group is not installed")
    def test_should_order_sections_with_base_ref(self) -> None:
        expected_order = [
            "**Python**: 66.7% (2 / 3 lines)",
            "### Diff Coverage",
            "- **Coverage**: 50%",
            "<summary>a&#46;py</summary>",
            "! 3     third = 3",
            "<summary>Coverage by file</summary>",
            "| a.py | 66.7% | 2 / 3 |",
        ]
        report = self.build_sample_report("HEAD")
        self.assertEqual(
            [line.strip() for line in report if line.strip() in expected_order],
            expected_order,
        )

    @unittest.skipUnless(HAS_DIFF_COVER, "the dev group is not installed")
    def test_should_merge_emacs_lisp_into_report(self) -> None:
        lisp_directory = self.repository / "emacs.d/lisp"
        lisp_directory.mkdir(parents=True)
        for name in ("measured.el", "unloaded.el"):
            (lisp_directory / name).write_text("(message)\n(ignore)\n")
        self.run_git("add", "emacs.d")
        ert_lcov_file = self.repository / "ert.lcov"
        ert_lcov_file.write_text(
            f"SF:{lisp_directory / 'measured.el'}\nDA:1,1\nDA:2,0\nend_of_record\n"
        )
        expected_order = [
            "**Python**: 66.7% (2 / 3 lines)",
            "**Emacs Lisp**: 50.0% (1 / 2 lines)",
            "- emacs&#46;d/lisp/measured&#46;el (50.0%): Missing lines 2",
            "| emacs.d/lisp/measured.el | 50.0% | 1 / 2 |",
            "| a.py | 66.7% | 2 / 3 |",
            "- emacs.d/lisp/unloaded.el",
        ]
        report = self.build_sample_report(
            "HEAD", "--emacs-lisp-lcov", str(ert_lcov_file)
        )
        self.assertEqual(
            [line for line in report if line in expected_order], expected_order
        )

    @unittest.skipUnless(HAS_DIFF_COVER, "the dev group is not installed")
    def test_should_exit_with_1_when_diff_cover_fails(self) -> None:
        standard_error = io.StringIO()
        (self.repository / "pyproject.toml").write_text(
            "[tool.coverage.run]\nparallel = true\n"
        )
        with (
            mock.patch.object(coverage_report, "REPO_ROOT", self.repository),
            mock.patch.object(
                coverage_report, "TEST_SUITES", (TestSuite(".", ("a.py",)),)
            ),
            contextlib.redirect_stderr(standard_error),
        ):
            status = coverage_report.main(["no-such-ref"])
        # The ref appears in the output only when diff-cover is what failed.
        self.assertEqual(
            (status, "no-such-ref" in standard_error.getvalue()), (1, True)
        )


if __name__ == "__main__":
    unittest.main()
