"""Tests for the pure helpers of scripts/lint.py."""

import contextlib
import io
import subprocess
import tempfile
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
