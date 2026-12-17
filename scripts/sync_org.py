#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Commit, rebase, and push the Org repository once.

Emacs and coding agents both write to the Org repository on several machines.
launchd or a systemd timer runs this script every few minutes (see
install_org_sync.py), so every write reaches the other machines whichever
program made it. A rebase conflict is aborted and reported; resolve it by
hand.

A failed run writes its message to $XDG_STATE_HOME/org-sync/failure
(~/.local/state by default), and the next successful run removes the file.
The shell and the tmux status line show a warning while the file exists.

Usage: scripts/sync_org.py [--org-dir DIR] [--no-notify]
"""

import argparse
import fcntl
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import assert_never

LOCK_NAME = "sync-org.lock"


class SyncFailure(Exception):
    """A state that needs a person, such as a rebase conflict."""


class SyncResult(Enum):
    """Outcome of a run that raised no failure.

    Only SYNCED proves that the repository syncs again, so only SYNCED
    clears the failure marker.
    """

    SYNCED = "synced"
    # Another sync or another git command was running; nothing was checked.
    SKIPPED = "skipped"


@dataclass(frozen=True)
class Arguments:
    org_dir: Path
    should_notify: bool
    failure_marker: Path


@dataclass(frozen=True)
class GitRunner:
    """Runs git in one repository without any prompt.

    A prompt from git or ssh would hang a job that has no terminal.
    """

    repo_dir: Path

    def run(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0",
               "GIT_SSH_COMMAND": "ssh -oBatchMode=yes"}
        return subprocess.run(
            ["git", *arguments], cwd=self.repo_dir, env=env,
            capture_output=True, text=True)

    def check(self, *arguments: str) -> str:
        """Return the stdout of git; raise CalledProcessError on failure."""
        result = self.run(*arguments)
        if result.returncode != 0:
            raise subprocess.CalledProcessError(
                result.returncode, ["git", *arguments], result.stdout, result.stderr)
        return result.stdout.strip()


def parse_arguments(argv: Sequence[str], environ: Mapping[str, str]) -> Arguments:
    """Return the parsed command line; environ supplies ORG_DIR, HOME, and XDG_STATE_HOME."""
    home = Path(environ.get("HOME") or Path.home())
    default_org_dir = environ.get("ORG_DIR") or str(
        home / "ghq" / "github.com" / "garaemon" / "org")
    parser = argparse.ArgumentParser(
        description="Commit, rebase, and push the Org repository once.")
    parser.add_argument(
        "--org-dir", type=Path, default=Path(default_org_dir),
        help="Org repository (default: $ORG_DIR or ~/ghq/github.com/garaemon/org)")
    parser.add_argument(
        "--no-notify", action="store_true",
        help="do not show a desktop notification on failure")
    namespace = parser.parse_args(argv)
    state_home = Path(environ.get("XDG_STATE_HOME") or home / ".local" / "state")
    return Arguments(org_dir=namespace.org_dir,
                     should_notify=not namespace.no_notify,
                     failure_marker=state_home / "org-sync" / "failure")


def notify_failure(message: str, should_notify: bool) -> None:
    print(f"sync-org: {message}", file=sys.stderr)
    if not should_notify:
        return
    if shutil.which("osascript"):
        # Passing the message as an argument keeps quotes in it from breaking
        # the AppleScript source.
        subprocess.run(
            ["osascript", "-e", "on run argv",
             "-e", 'display notification (item 1 of argv) with title "Org sync failed"',
             "-e", "end run", message],
            check=False)
    elif shutil.which("notify-send"):
        subprocess.run(["notify-send", "Org sync failed", message], check=False)


def commit_local_changes(git: GitRunner) -> None:
    git.check("add", "--all")
    if git.run("diff", "--cached", "--quiet").returncode == 0:
        return
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    machine_name = socket.gethostname().split(".")[0]
    git.check("commit", "--quiet", "-m",
              f"Auto-commit org changes at {timestamp} on {machine_name}")


def rebase_onto_remote(git: GitRunner, branch: str) -> None:
    git.check("fetch", "--quiet", "origin")
    upstream = f"origin/{branch}"
    if git.run("merge-base", "--is-ancestor", upstream, "HEAD").returncode == 0:
        return
    if git.run("rebase", "--quiet", upstream).returncode == 0:
        return
    git.check("rebase", "--abort")
    raise SyncFailure(
        f"conflict with {upstream} in {git.repo_dir}; resolve it by hand")


def push_if_ahead(git: GitRunner, branch: str) -> None:
    if not git.check("rev-list", f"origin/{branch}..HEAD"):
        return
    git.check("push", "--quiet", "origin", f"HEAD:{branch}")


def sync_repository(git: GitRunner, git_dir: Path) -> SyncResult:
    """Commit, rebase, and push; raise SyncFailure when a person must act."""
    if (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists():
        raise SyncFailure(f"a rebase is in progress in {git.repo_dir}; finish it by hand")
    # Emacs or a person is running git; the next run picks the changes up.
    if (git_dir / "index.lock").exists():
        print("sync-org: index.lock exists, skipping this run", file=sys.stderr)
        return SyncResult.SKIPPED
    branch_result = git.run("symbolic-ref", "--quiet", "--short", "HEAD")
    if branch_result.returncode != 0:
        raise SyncFailure(f"HEAD is detached in {git.repo_dir}")
    branch = branch_result.stdout.strip()
    commit_local_changes(git)
    rebase_onto_remote(git, branch)
    push_if_ahead(git, branch)
    return SyncResult.SYNCED


def sync_with_lock(git: GitRunner) -> SyncResult:
    """Sync unless another run holds the lock of the repository."""
    git_dir = Path(git.check("rev-parse", "--absolute-git-dir"))
    # The kernel drops a flock when its holder dies, so no lock outlives a
    # killed run.
    with (git_dir / LOCK_NAME).open("w") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("sync-org: another sync is running, skipping this run",
                  file=sys.stderr)
            return SyncResult.SKIPPED
        return sync_repository(git, git_dir)


def record_failure(arguments: Arguments, message: str) -> None:
    """Notify about a failed run and leave its message in the failure marker.

    The shell and the tmux status line read the marker. A marker that cannot
    be written is reported on stderr only, so the notification still goes out.
    """
    notify_failure(message, arguments.should_notify)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        arguments.failure_marker.parent.mkdir(parents=True, exist_ok=True)
        arguments.failure_marker.write_text(f"{timestamp} {message}\n")
    except OSError as error:
        print(f"sync-org: cannot write {arguments.failure_marker}: {error}",
              file=sys.stderr)


def clear_failure(arguments: Arguments) -> bool:
    """Remove the failure marker; return False when it stays behind.

    A marker left behind keeps the shell and tmux warning about a sync that
    works again, so the caller reports it as a failed run.
    """
    try:
        arguments.failure_marker.unlink(missing_ok=True)
    except OSError as error:
        print(f"sync-org: cannot remove {arguments.failure_marker}: {error}",
              file=sys.stderr)
        return False
    return True


def main() -> int:
    arguments = parse_arguments(sys.argv[1:], os.environ)
    try:
        result = sync_with_lock(GitRunner(arguments.org_dir))
    except SyncFailure as failure:
        record_failure(arguments, str(failure))
        return 1
    except subprocess.CalledProcessError as error:
        record_failure(arguments, f"{' '.join(error.cmd)} failed: {error.stderr.strip()}")
        return 1
    match result:
        case SyncResult.SYNCED:
            if not clear_failure(arguments):
                return 1
        case SyncResult.SKIPPED:
            pass
        case _:
            assert_never(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
