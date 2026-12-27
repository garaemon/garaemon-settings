#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Repository-wide lint entry point.

Linters are grouped by language, not by subdirectory, so a file gets the same
checks wherever it lives in the monorepo. Every job in
.github/workflows/lint.yml runs one target of this script, so CI and a local
run report the same violations.

Usage: scripts/lint.py [target ...]  (default: all targets)
"""

import argparse
import dataclasses
import enum
import fnmatch
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import assert_never

REPO_ROOT = Path(__file__).resolve().parent.parent


class DevTool(enum.StrEnum):
    """A console script of the dev dependency group in pyproject.toml.

    uv.lock pins its version, along with every transitive dependency.
    """

    RUFF = "ruff"
    PYRIGHT = "pyright"
    YAMLLINT = "yamllint"


@dataclasses.dataclass(frozen=True)
class PythonTool:
    """A linter that uvx fetches at a pinned version, outside uv.lock.

    The console script shares the package name. uvx_options go before the
    package, such as ("--python", "3.14") to pick the interpreter.
    """

    package: str
    version: str
    uvx_options: tuple[str, ...] = ()


# Pinned so a new upstream rule does not turn a green branch red on its own.
MARKDOWNLINT_CLI2_VERSION = "0.23.2"
# ansible-lint stays out of uv.lock: ansible-core supports Python up to 3.14,
# and ansible-lint fails on 3.15 with "module 'dataclasses' has no attribute
# '_is_type'", while the dev group follows requires-python upward.
ANSIBLE_LINT = PythonTool(
    package="ansible-lint", version="26.11.1", uvx_options=("--python", "3.14")
)

# Skill templates hold placeholders such as __PROJECT_DESCRIPTION__ that
# markdownlint reads as malformed prose, so every templates/ directory is
# excluded from the Markdown lint.
TEMPLATE_DIRECTORY_PATTERN = re.compile(r"(^|/)templates/")

SHELL_FILE_GLOBS = (
    "*.sh",
    "*.bash",
    "*.zsh",
    # chezmoi's zsh startup files carry neither an extension nor a shebang.
    "dotfiles/dot_z*",
)
SHELL_SHEBANG_PATTERN = re.compile(rb"^#!.*[ /](ba|da|k|z)?sh( |$)")


class LintTarget(enum.Enum):
    SHELL = "shell"
    MARKDOWN = "markdown"
    JAVASCRIPT = "javascript"
    YAML = "yaml"
    PYTHON = "python"
    ANSIBLE = "ansible"
    WHITESPACE = "whitespace"


def main(arguments: Sequence[str]) -> int:
    """Run every requested target, even after one fails, and return the status.

    Returns 0 when every target passed and 1 otherwise.
    """
    targets = parse_targets(arguments)
    # A list, not a generator, so all() does not stop at the first failure.
    target_results = [run_announced_lint_target(target) for target in targets]
    return 0 if all(target_results) else 1


def run_announced_lint_target(target: LintTarget) -> bool:
    print(f"==> {target.value}", flush=True)
    return run_lint_target(target)


def parse_targets(arguments: Sequence[str]) -> tuple[LintTarget, ...]:
    """Return the requested targets, or every target when none is given.

    Exits with status 2 on an unknown target before any linter runs.
    """
    known_names = [target.value for target in LintTarget]
    parser = argparse.ArgumentParser(description="Lint the repository.")
    # Python 3.11 argparse rejects an empty list against choices with
    # nargs="*", so the names are checked by hand instead.
    # https://github.com/python/cpython/issues/53834
    parser.add_argument(
        "targets",
        nargs="*",
        metavar="target",
        help="one of: " + " ".join(known_names),
    )
    target_names: list[str] = parser.parse_args(arguments).targets
    unknown_names = [name for name in target_names if name not in known_names]
    if unknown_names:
        parser.error(
            f"unknown lint target: {' '.join(unknown_names)}"
            f" (known targets: {' '.join(known_names)})"
        )
    if not target_names:
        return tuple(LintTarget)
    return tuple(LintTarget(name) for name in target_names)


def run_lint_target(target: LintTarget) -> bool:
    """Run one linter from the repository root and return whether it passed."""
    match target:
        case LintTarget.SHELL:
            return lint_shell()
        case LintTarget.MARKDOWN:
            return lint_markdown()
        case LintTarget.JAVASCRIPT:
            return lint_javascript()
        case LintTarget.YAML:
            return run_dev_tool_on_files(DevTool.YAMLLINT, ["*.yml", "*.yaml"])
        case LintTarget.PYTHON:
            return lint_python()
        case LintTarget.ANSIBLE:
            return lint_ansible()
        case LintTarget.WHITESPACE:
            return lint_whitespace()
        case _:
            assert_never(target)


def lint_shell() -> bool:
    if not require_command("shellcheck"):
        return False
    shell_files = sorted(
        path for path in list_git_files([]) if is_shell_file(REPO_ROOT, path)
    )
    return run_command(["shellcheck", *shell_files])


def lint_markdown() -> bool:
    if not require_command("npx"):
        return False
    markdown_files = [
        path for path in list_git_files(["*.md"]) if not is_template_path(path)
    ]
    return run_command(
        [
            "npx",
            "--yes",
            f"markdownlint-cli2@{MARKDOWNLINT_CLI2_VERSION}",
            *markdown_files,
        ]
    )


def lint_javascript() -> bool:
    # ESLint loads eslint-plugin-html through Node's module lookup from
    # eslint.config.mjs, so the plugin has to sit in this repository's own
    # node_modules. npx would install the CLI alone, hence the npm ci.
    eslint_executable = REPO_ROOT / "node_modules" / ".bin" / "eslint"
    if not os.access(eslint_executable, os.X_OK):
        print("error: ESLint is not installed; run npm ci", file=sys.stderr)
        return False
    javascript_files = list_git_files(["*.js", "*.mjs", "*.cjs", "*.html"])
    # eslint.config.mjs holds the only ignore list, so the scaffolds it skips
    # still reach ESLint here and would otherwise warn once per file.
    return run_command([str(eslint_executable), "--no-warn-ignored", *javascript_files])


def lint_ansible() -> bool:
    if not require_command("uvx"):
        return False
    return run_command(
        build_uvx_command(ANSIBLE_LINT, []),
        working_directory=REPO_ROOT / "ansible",
    )


def lint_whitespace() -> bool:
    # -I skips binary files, and git grep never descends into a submodule.
    grep_result = subprocess.run(
        ["git", "grep", "-nIE", "[[:blank:]]+$", "--", "."], cwd=REPO_ROOT
    )
    # git grep exits 1 when nothing matches and above 1 on its own failure.
    if grep_result.returncode == 1:
        return True
    if grep_result.returncode == 0:
        print("error: trailing whitespace found", file=sys.stderr)
    return False


def lint_python() -> bool:
    """Run ruff, then the pyright type check even when ruff fails.

    pyright resolves the pytest import of the tests from the uv environment.
    Skill templates are left out of the type check: they import modules of
    the project they scaffold, which this repository never installs.
    """
    if not require_command("uv"):
        return False
    python_files = list_git_files(["*.py"])
    ruff_passed = run_command(
        build_uv_run_command(DevTool.RUFF, ["check", *python_files])
    )
    type_checked_files = [path for path in python_files if not is_template_path(path)]
    pyright_passed = run_command(
        build_uv_run_command(DevTool.PYRIGHT, type_checked_files)
    )
    return ruff_passed and pyright_passed


def run_dev_tool_on_files(tool: DevTool, pathspecs: list[str]) -> bool:
    """Run a dev tool on the tracked files that match the given pathspecs."""
    if not require_command("uv"):
        return False
    return run_command(build_uv_run_command(tool, list_git_files(pathspecs)))


def build_uv_run_command(tool: DevTool, arguments: list[str]) -> list[str]:
    """Return a uv command line that runs a dev tool at its uv.lock version.

    --locked fails when uv.lock is out of date with pyproject.toml, instead of
    resolving the tools again.
    """
    return ["uv", "run", "--locked", tool.value, *arguments]


def build_uvx_command(tool: PythonTool, arguments: list[str]) -> list[str]:
    """Return a uvx command line that runs the pinned version of a PyPI tool."""
    return [
        "uvx",
        *tool.uvx_options,
        "--from",
        f"{tool.package}=={tool.version}",
        tool.package,
        *arguments,
    ]


def is_shell_file(root: Path, relative_path: str) -> bool:
    """Return whether a tracked path is a shell script that still exists."""
    file_path = root / relative_path
    if not file_path.is_file():
        return False
    if any(fnmatch.fnmatchcase(relative_path, glob) for glob in SHELL_FILE_GLOBS):
        return True
    with file_path.open("rb") as file:
        first_line = file.readline().rstrip(b"\n")
    return SHELL_SHEBANG_PATTERN.search(first_line) is not None


def is_template_path(relative_path: str) -> bool:
    return TEMPLATE_DIRECTORY_PATTERN.search(relative_path) is not None


def list_git_files(pathspecs: list[str]) -> list[str]:
    """Return tracked paths relative to the repository root.

    An empty pathspec list returns every tracked path.
    """
    nul_separated_paths = subprocess.run(
        ["git", "ls-files", "-z", "--", *pathspecs],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    ).stdout
    return [path for path in nul_separated_paths.decode().split("\0") if path]


def require_command(command_name: str) -> bool:
    """Return whether a command is on the PATH, reporting a miss on stderr."""
    if shutil.which(command_name) is None:
        print(f"error: {command_name} is not installed", file=sys.stderr)
        return False
    return True


def run_command(command: list[str], working_directory: Path = REPO_ROOT) -> bool:
    return (
        subprocess.run(
            command, cwd=working_directory, env=build_child_environment()
        ).returncode
        == 0
    )


def build_child_environment() -> dict[str, str]:
    """Return this process's environment without VIRTUAL_ENV.

    `uv run --script` points VIRTUAL_ENV at the environment of this script, and
    a nested `uv run` warns on every call that it ignores that environment.
    """
    return {
        name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"
    }


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
