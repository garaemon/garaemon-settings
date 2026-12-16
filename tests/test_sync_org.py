"""Tests for scripts/sync-org.sh.

Each test builds a bare remote and two clones of it, one per simulated
machine, so a sync can meet commits that another machine pushed.
"""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
SYNC_SCRIPT = REPO_ROOT / "scripts" / "sync-org.sh"


@dataclass(frozen=True)
class Machines:
    remote: Path
    local: Path
    other: Path


def run_git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def clone_machine(remote: Path, clone: Path) -> None:
    subprocess.run(
        ["git", "clone", "-q", str(remote), str(clone)],
        capture_output=True,
        check=True,
    )
    run_git(clone, "config", "user.name", "test")
    run_git(clone, "config", "user.email", "test@example.com")


def commit_file(repo: Path, name: str, content: str) -> None:
    (repo / name).write_text(content)
    run_git(repo, "add", name)
    run_git(repo, "commit", "-q", "-m", f"Edit {name}")


@pytest.fixture
def machines(tmp_path: Path) -> Machines:
    remote = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True
    )
    seed = tmp_path / "seed"
    clone_machine(remote, seed)
    run_git(seed, "switch", "-q", "-c", "main")
    commit_file(seed, "notes.org", "* Notes\n")
    run_git(seed, "push", "-q", "origin", "main")
    local = tmp_path / "local"
    other = tmp_path / "other"
    clone_machine(remote, local)
    clone_machine(remote, other)
    return Machines(remote, local, other)


def run_sync(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SYNC_SCRIPT), "--org-dir", str(repo), "--no-notify"],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )


def read_remote_file(machines: Machines, name: str) -> str:
    return run_git(machines.remote, "show", f"main:{name}")


def test_should_push_new_file_to_remote(machines: Machines) -> None:
    (machines.local / "daily.org").write_text("* Today\n")

    run_sync(machines.local)

    assert read_remote_file(machines, "daily.org") == "* Today"


def test_should_not_commit_when_tree_is_clean(machines: Machines) -> None:
    head_before = run_git(machines.local, "rev-parse", "HEAD")

    run_sync(machines.local)

    assert run_git(machines.local, "rev-parse", "HEAD") == head_before


def test_should_pull_commit_of_other_machine(machines: Machines) -> None:
    commit_file(machines.other, "other.org", "* Other\n")
    run_git(machines.other, "push", "-q", "origin", "main")

    run_sync(machines.local)

    assert (machines.local / "other.org").read_text() == "* Other\n"


def test_should_rebase_local_change_onto_other_machine(
    machines: Machines,
) -> None:
    commit_file(machines.other, "other.org", "* Other\n")
    run_git(machines.other, "push", "-q", "origin", "main")
    (machines.local / "daily.org").write_text("* Today\n")

    run_sync(machines.local)

    assert read_remote_file(machines, "daily.org") == "* Today"


def test_should_fail_on_conflict(machines: Machines) -> None:
    commit_file(machines.other, "notes.org", "* Other edit\n")
    run_git(machines.other, "push", "-q", "origin", "main")
    (machines.local / "notes.org").write_text("* Local edit\n")

    result = run_sync(machines.local)

    assert result.returncode != 0


def test_should_abort_rebase_on_conflict(machines: Machines) -> None:
    commit_file(machines.other, "notes.org", "* Other edit\n")
    run_git(machines.other, "push", "-q", "origin", "main")
    (machines.local / "notes.org").write_text("* Local edit\n")

    run_sync(machines.local)

    assert (machines.local / "notes.org").read_text() == "* Local edit\n"
    assert not (machines.local / ".git" / "rebase-merge").exists()


def test_should_skip_while_another_sync_holds_lock(machines: Machines) -> None:
    lock_dir = machines.local / ".git" / "sync-org.lock"
    lock_dir.mkdir()
    (lock_dir / "pid").write_text(f"{os.getpid()}\n")
    (machines.local / "daily.org").write_text("* Today\n")

    run_sync(machines.local)

    assert run_git(machines.local, "status", "--porcelain") == "?? daily.org"


def test_should_take_over_lock_of_dead_process(machines: Machines) -> None:
    lock_dir = machines.local / ".git" / "sync-org.lock"
    lock_dir.mkdir()
    dead_process = subprocess.Popen(["true"])
    dead_process.wait()
    (lock_dir / "pid").write_text(f"{dead_process.pid}\n")
    (machines.local / "daily.org").write_text("* Today\n")

    run_sync(machines.local)

    assert read_remote_file(machines, "daily.org") == "* Today"


def test_should_exit_zero_after_sync(machines: Machines) -> None:
    (machines.local / "daily.org").write_text("* Today\n")

    result = run_sync(machines.local)

    assert result.returncode == 0


def test_should_release_lock_after_sync(machines: Machines) -> None:
    run_sync(machines.local)

    assert not (machines.local / ".git" / "sync-org.lock").exists()
