"""Tests for scripts/setup_deploy_key.py.

The end-to-end tests run the script against a temporary HOME, a temporary
repository, and a stub `gh` on PATH that records the deploy keys it is asked
to add.
"""

import importlib.util
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
SETUP_SCRIPT = REPO_ROOT / "scripts" / "setup_deploy_key.py"

FAKE_GH = """#!/bin/bash
set -euo pipefail
echo "$*" >> "$FAKE_GH_CALLS"
registry="$FAKE_GH_REGISTRY"
touch "$registry"
if [ "$1 $2 $3" = "repo deploy-key list" ]; then
  cut -d ' ' -f 1,2 "$registry"
elif [ "$1 $2 $3" = "repo deploy-key add" ]; then
  cut -d ' ' -f 1,2 "$4" >> "$registry"
else
  echo "unexpected gh call: $*" >&2
  exit 1
fi
"""

ORIGINAL_SSH_CONFIG = """Include ~/.orbstack/ssh/config

Host *
  IdentityAgent "~/agent.sock"
"""

KEY_NAME = "deploy_github.example.com_owner_notes"
HOST_ALIAS = "deploy-github.example.com-owner-notes"
INCLUDE_LINE = f"Include ~/.ssh/{KEY_NAME}.config"


def load_setup_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("setup_deploy_key", SETUP_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["setup_deploy_key"] = module
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True)
class SetupEnvironment:
    home: Path
    repo_dir: Path
    gh_registry: Path
    gh_calls: Path
    env: dict[str, str]


@pytest.fixture
def setup_environment(tmp_path: Path) -> SetupEnvironment:
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "config").write_text(ORIGINAL_SSH_CONFIG)
    repo_dir = tmp_path / "notes"
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "remote", "add", "origin",
         "ssh://git@github.example.com/owner/notes"],
        check=True,
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_gh = fake_bin / "gh"
    fake_gh.write_text(FAKE_GH)
    fake_gh.chmod(0o755)
    gh_registry = tmp_path / "gh-registry"
    gh_calls = tmp_path / "gh-calls"
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    env["FAKE_GH_REGISTRY"] = str(gh_registry)
    env["FAKE_GH_CALLS"] = str(gh_calls)
    env.pop("GH_HOST", None)
    return SetupEnvironment(home, repo_dir, gh_registry, gh_calls, env)


def run_setup(environment: SetupEnvironment) -> None:
    subprocess.run(
        [sys.executable, str(SETUP_SCRIPT),
         "--repository", "owner/notes",
         "--gh-host", "github.example.com",
         "--repo-dir", str(environment.repo_dir),
         "--skip-verify"],
        env=environment.env,
        capture_output=True,
        text=True,
        check=True,
    )


def read_ssh_config(environment: SetupEnvironment) -> str:
    return (environment.home / ".ssh" / "config").read_text()


def test_should_parse_owner_and_name() -> None:
    setup_module = load_setup_module()

    repository = setup_module.parse_repository("owner/notes", "github.com")

    assert (repository.owner, repository.name) == ("owner", "notes")


def test_should_reject_repository_without_owner() -> None:
    setup_module = load_setup_module()

    with pytest.raises(ValueError):
        setup_module.parse_repository("notes", "github.com")


def test_should_default_host_to_gh_host_variable() -> None:
    setup_module = load_setup_module()

    arguments = setup_module.parse_arguments(
        ["--repository", "owner/notes"], {"GH_HOST": "ghe.example.com"})

    assert arguments.repository.host == "ghe.example.com"


def test_should_default_host_to_github_com() -> None:
    setup_module = load_setup_module()

    arguments = setup_module.parse_arguments(["--repository", "owner/notes"], {})

    assert arguments.repository.host == "github.com"


def test_should_default_repo_dir_to_ghq_layout() -> None:
    setup_module = load_setup_module()

    arguments = setup_module.parse_arguments(
        ["--repository", "owner/notes"], {"HOME": "/home/user"})

    assert arguments.repo_dir == Path("/home/user/ghq/github.com/owner/notes")


def test_should_generate_key_without_passphrase(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)

    result = subprocess.run(
        ["ssh-keygen", "-y", "-P", "", "-f",
         str(setup_environment.home / ".ssh" / KEY_NAME)],
        capture_output=True,
    )
    assert result.returncode == 0


def test_should_register_key_on_given_host(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)

    add_calls = [line for line in setup_environment.gh_calls.read_text().splitlines()
                 if line.startswith("repo deploy-key add")]
    assert "--repo github.example.com/owner/notes" in add_calls[0]


def test_should_register_public_key_once_when_run_twice(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)
    run_setup(setup_environment)

    assert len(setup_environment.gh_registry.read_text().splitlines()) == 1


def test_should_keep_key_when_run_twice(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)
    public_key = setup_environment.home / ".ssh" / f"{KEY_NAME}.pub"
    first_key = public_key.read_text()

    run_setup(setup_environment)

    assert public_key.read_text() == first_key


def test_should_include_host_config_before_first_host_block(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)

    lines = read_ssh_config(setup_environment).splitlines()
    assert lines.index(INCLUDE_LINE) < lines.index("Host *")


def test_should_include_host_config_once_when_run_twice(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)
    run_setup(setup_environment)

    assert read_ssh_config(setup_environment).count(INCLUDE_LINE) == 1


def test_should_resolve_alias_to_host_without_agent(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)

    # ssh expands ~ in Include from the passwd entry, not $HOME, so the test
    # reads the alias file directly instead of going through ~/.ssh/config.
    resolved = subprocess.run(
        ["ssh", "-G", "-F",
         str(setup_environment.home / ".ssh" / f"{KEY_NAME}.config"),
         HOST_ALIAS],
        env=setup_environment.env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert {"identityagent none", "hostname github.example.com"} <= set(resolved)


def test_should_point_origin_at_host_alias(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)

    url = subprocess.run(
        ["git", "-C", str(setup_environment.repo_dir), "remote", "get-url",
         "origin"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert url == f"git@{HOST_ALIAS}:owner/notes.git"
