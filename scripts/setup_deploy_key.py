#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Give a GitHub repository a deploy key of its own on this machine.

A background job, such as the periodic Org sync, cannot get approval from the
1Password SSH agent, so its pushes fail. This script gives the repository a
per-machine deploy key that lives outside the agent:

1. Generates a key without a passphrase under ~/.ssh.
2. Registers the key on the repository with write access through gh.
3. Writes a host alias that uses the key and no agent, and includes it before
   the first Host block of ~/.ssh/config.
4. Points origin of the local clone at the alias.

Every step is idempotent, so the script is safe to run again.

Usage: scripts/setup_deploy_key.py --repository OWNER/NAME [--gh-host HOST]
"""

import argparse
import os
import re
import shutil
import socket
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_GH_HOST = "github.com"
NAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")


@dataclass(frozen=True)
class Repository:
    host: str
    owner: str
    name: str

    @property
    def gh_name(self) -> str:
        """Return the HOST/OWNER/NAME form that `gh --repo` accepts."""
        return f"{self.host}/{self.owner}/{self.name}"


@dataclass(frozen=True)
class SshLayout:
    key_file: Path
    host_config_file: Path
    ssh_config_file: Path
    include_line: str
    host_alias: str


@dataclass(frozen=True)
class Arguments:
    repository: Repository
    repo_dir: Path
    should_verify: bool


def parse_repository(text: str, host: str) -> Repository:
    """Return the repository that OWNER/NAME names on host.

    Raises ValueError when text is not OWNER/NAME or a part holds a character
    that GitHub does not allow, because the parts end up in file names.
    """
    parts = text.split("/")
    if len(parts) != 2 or not all(NAME_PATTERN.match(part) for part in parts):
        raise ValueError(f"expected OWNER/NAME, got {text!r}")
    if not NAME_PATTERN.match(host):
        raise ValueError(f"invalid host {host!r}")
    return Repository(host=host, owner=parts[0], name=parts[1])


def parse_arguments(argv: Sequence[str], environ: Mapping[str, str]) -> Arguments:
    """Return the parsed command line; environ supplies GH_HOST and HOME."""
    parser = argparse.ArgumentParser(
        description="Give a GitHub repository a per-machine deploy key.")
    parser.add_argument("--repository", required=True, metavar="OWNER/NAME")
    parser.add_argument(
        "--gh-host", default=environ.get("GH_HOST") or DEFAULT_GH_HOST,
        help="GitHub host (default: $GH_HOST or github.com)")
    parser.add_argument(
        "--repo-dir", type=Path,
        help="local clone (default: ~/ghq/HOST/OWNER/NAME)")
    parser.add_argument(
        "--skip-verify", action="store_true",
        help="do not test the connection at the end")
    namespace = parser.parse_args(argv)
    try:
        repository = parse_repository(namespace.repository, namespace.gh_host)
    except ValueError as error:
        parser.error(str(error))
    home = Path(environ.get("HOME") or Path.home())
    default_repo_dir = (
        home / "ghq" / repository.host / repository.owner / repository.name)
    return Arguments(
        repository=repository,
        repo_dir=namespace.repo_dir or default_repo_dir,
        should_verify=not namespace.skip_verify,
    )


def build_ssh_layout(repository: Repository, home: Path) -> SshLayout:
    """Return the ssh file names, unique per repository and host."""
    key_name = f"deploy_{repository.host}_{repository.owner}_{repository.name}"
    ssh_dir = home / ".ssh"
    return SshLayout(
        key_file=ssh_dir / key_name,
        host_config_file=ssh_dir / f"{key_name}.config",
        ssh_config_file=ssh_dir / "config",
        include_line=f"Include ~/.ssh/{key_name}.config",
        host_alias=f"deploy-{repository.host}-{repository.owner}-{repository.name}",
    )


def get_machine_name() -> str:
    return socket.gethostname().split(".")[0]


def generate_key_if_missing(layout: SshLayout) -> None:
    if layout.key_file.exists():
        print(f"Key exists: {layout.key_file}")
        return
    layout.key_file.parent.mkdir(mode=0o700, exist_ok=True)
    # No passphrase: the key must sign without a prompt from a background job.
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "",
         "-C", f"deploy-{get_machine_name()}", "-f", str(layout.key_file)],
        check=True,
    )
    print(f"Generated key: {layout.key_file}")


def register_deploy_key_if_missing(
    layout: SshLayout, repository: Repository,
) -> None:
    public_key_file = layout.key_file.with_name(f"{layout.key_file.name}.pub")
    public_key = " ".join(public_key_file.read_text().split()[:2])
    registered_keys = subprocess.run(
        ["gh", "repo", "deploy-key", "list", "--repo", repository.gh_name,
         "--json", "key", "--jq", ".[].key"],
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    if public_key in registered_keys:
        print(f"Deploy key already registered on {repository.gh_name}")
        return
    subprocess.run(
        ["gh", "repo", "deploy-key", "add", str(public_key_file),
         "--repo", repository.gh_name, "--allow-write",
         "--title", f"deploy-{get_machine_name()}"],
        check=True,
    )
    print(f"Registered deploy key on {repository.gh_name}")


def write_host_config(layout: SshLayout, repository: Repository) -> None:
    # IdentityAgent none keeps ssh away from the 1Password agent, which
    # ~/.ssh/config enables for every host.
    layout.host_config_file.write_text(
        f"Host {layout.host_alias}\n"
        f"  HostName {repository.host}\n"
        "  User git\n"
        f"  IdentityFile ~/.ssh/{layout.key_file.name}\n"
        "  IdentitiesOnly yes\n"
        "  IdentityAgent none\n"
    )
    layout.host_config_file.chmod(0o600)


def insert_include_line(config_text: str, include_line: str) -> str:
    """Return config_text with include_line before the first Host or Match.

    ssh keeps the first value it reads for each option, so the alias must
    come before a block such as "Host *" that sets the agent for every host.
    """
    lines = config_text.splitlines()
    for index, line in enumerate(lines):
        words = line.split()
        if words and words[0].lower() in ("host", "match"):
            return "\n".join([*lines[:index], include_line, "", *lines[index:]]) + "\n"
    return "\n".join([*lines, include_line]) + "\n"


def add_include_if_missing(layout: SshLayout) -> None:
    layout.ssh_config_file.touch()
    config_text = layout.ssh_config_file.read_text()
    if layout.include_line in config_text.splitlines():
        return
    # write_text keeps the mode and owner of the existing file.
    layout.ssh_config_file.write_text(
        insert_include_line(config_text, layout.include_line))
    print(f"Added '{layout.include_line}' to {layout.ssh_config_file}")


def point_origin_at_alias(
    repo_dir: Path, repository: Repository, layout: SshLayout,
) -> None:
    remote_url = f"git@{layout.host_alias}:{repository.owner}/{repository.name}.git"
    subprocess.run(
        ["git", "-C", str(repo_dir), "remote", "set-url", "origin", remote_url],
        check=True,
    )
    print(f"origin of {repo_dir}: {remote_url}")


def verify_connection(repo_dir: Path) -> None:
    # An empty SSH_AUTH_SOCK proves the push path works without any agent.
    env = {**os.environ, "SSH_AUTH_SOCK": "",
           "GIT_SSH_COMMAND": "ssh -oBatchMode=yes"}
    subprocess.run(
        ["git", "-C", str(repo_dir), "ls-remote", "origin", "HEAD"],
        env=env, stdout=subprocess.DEVNULL, check=True,
    )
    print(f"Connected to origin of {repo_dir} without an SSH agent")


def main() -> int:
    arguments = parse_arguments(sys.argv[1:], os.environ)
    if shutil.which("gh") is None:
        print("Error: 'gh' command not found.", file=sys.stderr)
        return 1
    layout = build_ssh_layout(arguments.repository, Path.home())
    try:
        generate_key_if_missing(layout)
        register_deploy_key_if_missing(layout, arguments.repository)
        write_host_config(layout, arguments.repository)
        add_include_if_missing(layout)
        point_origin_at_alias(arguments.repo_dir, arguments.repository, layout)
        if arguments.should_verify:
            verify_connection(arguments.repo_dir)
    except subprocess.CalledProcessError as error:
        print(f"Error: {' '.join(error.cmd)} exited with {error.returncode}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
