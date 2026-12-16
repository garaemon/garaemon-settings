"""Tests for scripts/setup-org-deploy-key.sh.

The script runs against a temporary HOME, a temporary Org repository, and a
stub `gh` on PATH that records the deploy keys it is asked to add.
"""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
SETUP_SCRIPT = REPO_ROOT / "scripts" / "setup-org-deploy-key.sh"

FAKE_GH = """#!/bin/bash
set -euo pipefail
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


@dataclass(frozen=True)
class SetupEnvironment:
    home: Path
    org_repo: Path
    gh_registry: Path
    env: dict[str, str]


@pytest.fixture
def setup_environment(tmp_path: Path) -> SetupEnvironment:
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "config").write_text(ORIGINAL_SSH_CONFIG)
    org_repo = tmp_path / "org"
    subprocess.run(["git", "init", "-q", str(org_repo)], check=True)
    subprocess.run(
        ["git", "-C", str(org_repo), "remote", "add", "origin",
         "ssh://git@github.com/garaemon/org"],
        check=True,
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_gh = fake_bin / "gh"
    fake_gh.write_text(FAKE_GH)
    fake_gh.chmod(0o755)
    gh_registry = tmp_path / "gh-registry"
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    env["FAKE_GH_REGISTRY"] = str(gh_registry)
    return SetupEnvironment(home, org_repo, gh_registry, env)


def run_setup(environment: SetupEnvironment) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SETUP_SCRIPT), "--org-dir", str(environment.org_repo),
         "--skip-verify"],
        env=environment.env,
        capture_output=True,
        text=True,
        check=True,
    )


def read_ssh_config(environment: SetupEnvironment) -> str:
    return (environment.home / ".ssh" / "config").read_text()


def test_should_generate_key_without_passphrase(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)

    key_file = setup_environment.home / ".ssh" / "org_deploy_key"
    result = subprocess.run(
        ["ssh-keygen", "-y", "-P", "", "-f", str(key_file)],
        capture_output=True,
    )
    assert result.returncode == 0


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
    public_key = setup_environment.home / ".ssh" / "org_deploy_key.pub"
    first_key = public_key.read_text()

    run_setup(setup_environment)

    assert public_key.read_text() == first_key


def test_should_include_host_config_before_first_host_block(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)

    lines = read_ssh_config(setup_environment).splitlines()
    include_index = lines.index("Include ~/.ssh/org_deploy_config")
    assert include_index < lines.index("Host *")


def test_should_include_host_config_once_when_run_twice(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)
    run_setup(setup_environment)

    assert read_ssh_config(setup_environment).count(
        "Include ~/.ssh/org_deploy_config") == 1


def test_should_bypass_agent_for_host_alias(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)

    # ssh expands ~ in Include from the passwd entry, not $HOME, so the test
    # reads the alias file directly instead of going through ~/.ssh/config.
    resolved = subprocess.run(
        ["ssh", "-G", "-F",
         str(setup_environment.home / ".ssh" / "org_deploy_config"),
         "github-org"],
        env=setup_environment.env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert "identityagent none" in resolved


def test_should_point_origin_at_host_alias(
    setup_environment: SetupEnvironment,
) -> None:
    run_setup(setup_environment)

    url = subprocess.run(
        ["git", "-C", str(setup_environment.org_repo), "remote", "get-url",
         "origin"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert url == "git@github-org:garaemon/org.git"
