"""Tests for scripts/lint.py that run without any linter installed."""

import contextlib
import dataclasses
import io
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import lint
from lint import LintTarget


class ParseTargetsTest(unittest.TestCase):
    def test_should_return_all_targets_when_no_argument_is_given(self) -> None:
        self.assertEqual(lint.parse_targets([]), tuple(LintTarget))

    def test_should_return_given_targets_in_order(self) -> None:
        self.assertEqual(
            lint.parse_targets(["yaml", "shell"]),
            (LintTarget.YAML, LintTarget.SHELL),
        )

    def test_should_exit_with_status_2_on_unknown_target(self) -> None:
        with self.assertRaises(SystemExit) as raised:
            lint.parse_targets(["shell", "cobol"])
        self.assertEqual(raised.exception.code, 2)


class IsShellFileTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def write_file(self, relative_path: str, content: bytes) -> Path:
        file_path = self.root / relative_path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_bytes(content)
        return file_path

    def test_should_accept_sh_extension(self) -> None:
        self.write_file("tools/run.sh", b"echo hi\n")
        self.assertTrue(lint.is_shell_file(self.root, "tools/run.sh"))

    def test_should_accept_zsh_startup_file_without_shebang(self) -> None:
        self.write_file("dotfiles/dot_zshrc", b"setopt nobeep\n")
        self.assertTrue(lint.is_shell_file(self.root, "dotfiles/dot_zshrc"))

    def test_should_accept_bash_shebang(self) -> None:
        self.write_file("bin/tool", b"#!/bin/bash\necho hi\n")
        self.assertTrue(lint.is_shell_file(self.root, "bin/tool"))

    def test_should_accept_env_sh_shebang(self) -> None:
        self.write_file("bin/tool", b"#!/usr/bin/env sh\n")
        self.assertTrue(lint.is_shell_file(self.root, "bin/tool"))

    def test_should_reject_python_shebang(self) -> None:
        self.write_file("bin/tool", b"#!/usr/bin/env python3\n")
        self.assertFalse(lint.is_shell_file(self.root, "bin/tool"))

    def test_should_reject_fish_shebang(self) -> None:
        self.write_file("bin/tool", b"#!/usr/bin/fish\n")
        self.assertFalse(lint.is_shell_file(self.root, "bin/tool"))

    def test_should_reject_binary_file(self) -> None:
        self.write_file("image.png", b"\x89PNG\r\n\x1a\n\x00\xff")
        self.assertFalse(lint.is_shell_file(self.root, "image.png"))

    def test_should_reject_deleted_file(self) -> None:
        self.assertFalse(lint.is_shell_file(self.root, "gone.sh"))

    def test_should_reject_directory(self) -> None:
        (self.root / "submodule.sh").mkdir()
        self.assertFalse(lint.is_shell_file(self.root, "submodule.sh"))


class IsTemplatePathTest(unittest.TestCase):
    def test_should_match_top_level_templates_directory(self) -> None:
        self.assertTrue(lint.is_template_path("templates/README.md"))

    def test_should_match_nested_templates_directory(self) -> None:
        self.assertTrue(lint.is_template_path("skills/init/templates/a.md"))

    def test_should_not_match_name_ending_with_templates(self) -> None:
        self.assertFalse(lint.is_template_path("mytemplates/README.md"))


class BuildUvRunCommandTest(unittest.TestCase):
    def test_should_run_the_locked_dev_tool(self) -> None:
        self.assertEqual(
            lint.build_uv_run_command(lint.DevTool.RUFF, ["check", "a.py"]),
            ["uv", "run", "--locked", "ruff", "check", "a.py"],
        )


class DevToolTest(unittest.TestCase):
    def test_should_declare_every_dev_tool_in_the_dev_group(self) -> None:
        pyproject = tomllib.loads((lint.REPO_ROOT / "pyproject.toml").read_text())
        dev_requirements = " ".join(pyproject["dependency-groups"]["dev"])
        missing_tools = [
            tool.value
            for tool in lint.DevTool
            if f"{tool.value}==" not in dev_requirements
        ]
        self.assertEqual(missing_tools, [])


class BuildChildEnvironmentTest(unittest.TestCase):
    def test_should_drop_virtual_env(self) -> None:
        with mock.patch.dict(lint.os.environ, {"VIRTUAL_ENV": "/script-env"}):
            self.assertNotIn("VIRTUAL_ENV", lint.build_child_environment())


class BuildUvxCommandTest(unittest.TestCase):
    def test_should_pin_package_version(self) -> None:
        tool = lint.PythonTool(package="ruff", version="1.2.3")
        self.assertEqual(
            lint.build_uvx_command(tool, ["check", "a.py"]),
            ["uvx", "--from", "ruff==1.2.3", "ruff", "check", "a.py"],
        )

    def test_should_place_uvx_options_before_the_package(self) -> None:
        tool = lint.PythonTool(
            package="ansible-lint", version="1.0.0", uvx_options=("--python", "3.14")
        )
        self.assertEqual(
            lint.build_uvx_command(tool, []),
            [
                "uvx",
                "--python",
                "3.14",
                "--from",
                "ansible-lint==1.0.0",
                "ansible-lint",
            ],
        )


@dataclasses.dataclass(frozen=True)
class MainRun:
    exit_status: int
    lint_target_call_count: int


class MainTest(unittest.TestCase):
    def run_main_with_results(self, results: list[bool]) -> MainRun:
        with (
            mock.patch.object(lint, "run_lint_target", side_effect=results) as runner,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            exit_status = lint.main(["shell", "yaml"])
        return MainRun(
            exit_status=exit_status, lint_target_call_count=runner.call_count
        )

    def test_should_run_remaining_targets_after_a_failure(self) -> None:
        main_run = self.run_main_with_results([False, True])
        self.assertEqual(main_run.lint_target_call_count, 2)

    def test_should_return_1_when_any_target_fails(self) -> None:
        main_run = self.run_main_with_results([False, True])
        self.assertEqual(main_run.exit_status, 1)

    def test_should_return_0_when_every_target_passes(self) -> None:
        main_run = self.run_main_with_results([True, True])
        self.assertEqual(main_run.exit_status, 0)


class LintPythonTest(unittest.TestCase):
    def run_lint_python(self, results: list[bool]) -> mock.MagicMock:
        python_files = ["a.py", "skills/init/templates/python/app.py"]
        with (
            mock.patch.object(lint, "require_command", return_value=True),
            mock.patch.object(lint, "list_git_files", return_value=python_files),
            mock.patch.object(lint, "run_command", side_effect=results) as runner,
        ):
            self.lint_python_result = lint.lint_python()
        return runner

    def test_should_type_check_after_ruff_fails(self) -> None:
        runner = self.run_lint_python([False, True])
        self.assertEqual(runner.call_count, 2)

    def test_should_fail_when_the_type_check_fails(self) -> None:
        self.run_lint_python([True, False])
        self.assertFalse(self.lint_python_result)

    def test_should_type_check_with_pyright(self) -> None:
        runner = self.run_lint_python([True, True])
        type_check_command = runner.call_args_list[1].args[0]
        self.assertEqual(type_check_command[:4], ["uv", "run", "--locked", "pyright"])

    def test_should_leave_templates_out_of_the_type_check(self) -> None:
        runner = self.run_lint_python([True, True])
        type_check_command = runner.call_args_list[1].args[0]
        self.assertNotIn("skills/init/templates/python/app.py", type_check_command)


class LintWhitespaceTest(unittest.TestCase):
    def run_with_git_grep_status(self, returncode: int) -> bool:
        completed = subprocess.CompletedProcess(args=[], returncode=returncode)
        with (
            mock.patch.object(lint.subprocess, "run", return_value=completed),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            return lint.lint_whitespace()

    def test_should_pass_when_git_grep_finds_nothing(self) -> None:
        self.assertTrue(self.run_with_git_grep_status(1))

    def test_should_fail_when_git_grep_finds_trailing_whitespace(self) -> None:
        self.assertFalse(self.run_with_git_grep_status(0))

    def test_should_fail_when_git_grep_itself_fails(self) -> None:
        self.assertFalse(self.run_with_git_grep_status(128))


if __name__ == "__main__":
    unittest.main()
