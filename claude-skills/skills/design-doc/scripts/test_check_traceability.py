"""Tests for check_traceability.py.

The change checks run against a throwaway git repository.

Run with: python3 -m unittest discover -s scripts
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path

import check_traceability

SCRIPT_PATH = Path(__file__).resolve().parent / "check_traceability.py"

REQUIREMENTS_HEADER = """\
| ID | Requirement | Assumption | Origin |
| --- | --- | --- | --- |
"""
MATRIX_HEADER = """\
| ID | Design | Code | Verification | Result |
| --- | --- | --- | --- | --- |
"""
REQUEST_ROW = "| R1 | Opens a URL within 1 s | SSH is up | request |\n"
PLANNED_ROW = "| R1 | Shim | `src/shim.py` | test: `tests/test_shim.py` | planned |\n"
PASSED_ROW = (
    "| R1 | Shim | `src/shim.py::open_url` | test: `tests/test_shim.py::test_open` | pass |\n"
)


def build_document(requirement_rows: str, matrix_rows: str) -> str:
    return (
        f"# Design\n\n{REQUIREMENTS_HEADER}{requirement_rows}\n"
        f"## Traceability\n\n{MATRIX_HEADER}{matrix_rows}"
    )


def find_design_gaps(requirement_rows: str, matrix_rows: str) -> Sequence[str]:
    design = check_traceability.parse_design(build_document(requirement_rows, matrix_rows))
    return check_traceability.find_design_gaps(design)


class ParseDesignTest(unittest.TestCase):
    def assert_rejected(self, document: str, message: str) -> None:
        with self.assertRaisesRegex(check_traceability.DesignFormatError, message):
            check_traceability.parse_design(document)

    def test_should_reject_document_without_matrix(self) -> None:
        self.assert_rejected(REQUIREMENTS_HEADER + REQUEST_ROW, "no table with the columns")

    def test_should_ignore_table_inside_code_fence(self) -> None:
        example = f"```markdown\n{build_document(REQUEST_ROW, PLANNED_ROW)}```\n"
        self.assert_rejected(example, "no table with the columns")

    def test_should_reject_duplicate_requirement(self) -> None:
        self.assert_rejected(build_document(REQUEST_ROW * 2, PLANNED_ROW), "R1 appears twice")

    def test_should_reject_unknown_origin(self) -> None:
        row = "| R1 | Opens a URL | SSH is up | maybe |\n"
        self.assert_rejected(build_document(row, PLANNED_ROW), "R1: unknown origin")

    def test_should_reject_unknown_result(self) -> None:
        row = "| R1 | Shim | `a.py` | test: `t.py` | done |\n"
        self.assert_rejected(build_document(REQUEST_ROW, row), "R1: unknown result")

    def test_should_reject_row_with_missing_cell(self) -> None:
        self.assert_rejected(build_document("| R1 | Opens a URL |\n", PLANNED_ROW), "2 cells")

    def test_should_keep_escaped_pipe_in_cell(self) -> None:
        row = r"| R1 | Accepts a \| b | SSH is up | request |" + "\n"
        design = check_traceability.parse_design(build_document(row, PLANNED_ROW))
        self.assertEqual(design.requirements[0].statement, "Accepts a | b")


class FindDesignGapsTest(unittest.TestCase):
    def test_should_accept_complete_design(self) -> None:
        self.assertEqual(find_design_gaps(REQUEST_ROW, PLANNED_ROW), [])

    def test_should_report_requirement_without_matrix_row(self) -> None:
        extra_row = "| R2 | Rejects file URLs | None | proposed |\n"
        self.assertEqual(
            find_design_gaps(REQUEST_ROW + extra_row, PLANNED_ROW),
            ["R2: no row in the traceability matrix"],
        )

    def test_should_report_matrix_row_without_requirement(self) -> None:
        extra_row = PLANNED_ROW.replace("R1", "R9")
        self.assertEqual(
            find_design_gaps(REQUEST_ROW, PLANNED_ROW + extra_row),
            ["R9: in the matrix, but not in the requirements"],
        )

    def test_should_report_origin_that_does_not_exist(self) -> None:
        row = "| R1 | Opens a URL | SSH is up | from R7 |\n"
        self.assertEqual(
            find_design_gaps(row, PLANNED_ROW), ["R1: derived from R7, which does not exist"]
        )

    def test_should_report_requirement_without_design(self) -> None:
        row = "| R1 | | `src/shim.py` | test: `t.py` | planned |\n"
        self.assertEqual(find_design_gaps(REQUEST_ROW, row), ["R1: no design element"])

    def test_should_report_requirement_without_verification(self) -> None:
        row = "| R1 | Shim | `src/shim.py` | | planned |\n"
        self.assertEqual(
            find_design_gaps(REQUEST_ROW, row),
            ["R1: verification must start with test, analysis, inspection, or demo"],
        )

    def test_should_report_supporting_row_without_reason(self) -> None:
        row = "| - | | `README.md` | | |\n"
        self.assertEqual(
            find_design_gaps(REQUEST_ROW, PLANNED_ROW + row),
            ["README.md: supports no requirement, and the Design cell gives no reason"],
        )


class ChangeCheckTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.repository = Path(temporary_directory.name)
        self.run_git("init", "--quiet", "--initial-branch=main")
        self.commit_file("src/old.py", "")
        self.run_git("switch", "--quiet", "--create", "topic")
        self.commit_file("src/shim.py", "def open_url(): ...\n")
        self.commit_file("tests/test_shim.py", "def test_open(): ...\n")

    def run_git(self, *arguments: str) -> None:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        signing = ("-c", "commit.gpgsign=false")
        subprocess.run(
            ["git", *identity, *signing, *arguments], cwd=self.repository, check=True
        )

    def commit_file(self, name: str, content: str) -> None:
        path = self.repository / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.run_git("add", name)
        self.run_git("commit", "--quiet", "--message", name)

    def run_script(self, matrix_rows: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "-", "--base", "main"],
            cwd=self.repository,
            input=build_document(REQUEST_ROW, matrix_rows),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_should_accept_complete_change(self) -> None:
        self.assertEqual(self.run_script(PASSED_ROW).returncode, 0)

    def test_should_report_changed_file_without_requirement(self) -> None:
        self.commit_file("src/extra.py", "")
        self.assertIn(
            "src/extra.py: changed, but linked to no requirement",
            self.run_script(PASSED_ROW).stdout,
        )

    def test_should_accept_changed_file_in_supporting_row(self) -> None:
        self.commit_file("docs/a.md", "")
        supporting_row = "| - | Documents the shim | `docs/` | | |\n"
        self.assertEqual(self.run_script(PASSED_ROW + supporting_row).returncode, 0)

    def test_should_accept_reference_to_deleted_file(self) -> None:
        self.run_git("rm", "--quiet", "src/old.py")
        self.run_git("commit", "--quiet", "--message", "delete")
        row = PASSED_ROW.replace("`src/shim.py::open_url`", "`src/shim.py`, `src/old.py`")
        self.assertEqual(self.run_script(row).returncode, 0)

    def test_should_report_missing_file(self) -> None:
        row = PASSED_ROW.replace("src/shim.py::open_url", "src/gone.py")
        self.assertIn("R1: src/gone.py does not exist", self.run_script(row).stdout)

    def test_should_report_missing_test_name(self) -> None:
        row = PASSED_ROW.replace("::test_open", "::test_ope")
        self.assertIn(
            "R1: tests/test_shim.py does not contain test_ope", self.run_script(row).stdout
        )

    def test_should_report_test_without_reference(self) -> None:
        row = PASSED_ROW.replace("`tests/test_shim.py::test_open`", "unit test")
        self.assertIn("R1: names no test in backticks", self.run_script(row).stdout)

    def test_should_not_read_command_of_demo_as_path(self) -> None:
        row = PASSED_ROW.replace("test: `tests/test_shim.py::test_open`", "demo: `gh auth login`")
        self.assertNotIn("gh auth login", self.run_script(row).stdout)

    def test_should_report_result_that_is_still_planned(self) -> None:
        row = PASSED_ROW.replace("| pass |", "| planned |")
        self.assertIn("R1: result is planned", self.run_script(row).stdout)

    def test_should_fail_on_failed_requirement(self) -> None:
        self.assertEqual(self.run_script(PASSED_ROW.replace("| pass |", "| fail |")).returncode, 1)

    def test_should_list_unverified_requirement_without_failing(self) -> None:
        completed = self.run_script(PASSED_ROW.replace("| pass |", "| unverified |"))
        self.assertEqual(
            (completed.returncode, "Unverified: R1" in completed.stdout), (0, True)
        )

    def test_should_exit_with_2_when_base_is_unknown(self) -> None:
        self.run_git("branch", "--quiet", "--delete", "--force", "main")
        self.assertEqual(self.run_script(PASSED_ROW).returncode, 2)


if __name__ == "__main__":
    unittest.main()
