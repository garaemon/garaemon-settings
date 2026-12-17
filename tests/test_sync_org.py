"""Tests for scripts/sync_org.py.

Each test builds a bare remote and two clones of it, one per simulated
machine, so a sync can meet commits that another machine pushed.
"""

import fcntl
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
SYNC_SCRIPT = REPO_ROOT / "scripts" / "sync_org.py"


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


def get_state_home(repo: Path) -> Path:
    return repo.parent / "state"


def get_failure_marker(repo: Path) -> Path:
    return get_state_home(repo) / "org-sync" / "failure"


def run_sync(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--org-dir", str(repo), "--no-notify"],
        env={**os.environ, "XDG_STATE_HOME": str(get_state_home(repo))},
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
    (machines.local / "daily.org").write_text("* Today\n")

    with (machines.local / ".git" / "sync-org.lock").open("w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run_sync(machines.local)

    assert run_git(machines.local, "status", "--porcelain") == "?? daily.org"


def test_should_sync_when_lock_file_is_left_unlocked(machines: Machines) -> None:
    (machines.local / ".git" / "sync-org.lock").write_text("")
    (machines.local / "daily.org").write_text("* Today\n")

    run_sync(machines.local)

    assert read_remote_file(machines, "daily.org") == "* Today"


def test_should_exit_zero_after_sync(machines: Machines) -> None:
    (machines.local / "daily.org").write_text("* Today\n")

    result = run_sync(machines.local)

    assert result.returncode == 0


def test_should_release_lock_after_sync(machines: Machines) -> None:
    run_sync(machines.local)

    with (machines.local / ".git" / "sync-org.lock").open("w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def make_conflict(machines: Machines) -> None:
    commit_file(machines.other, "notes.org", "* Other edit\n")
    run_git(machines.other, "push", "-q", "origin", "main")
    (machines.local / "notes.org").write_text("* Local edit\n")


def test_should_record_failure_on_conflict(machines: Machines) -> None:
    make_conflict(machines)

    run_sync(machines.local)

    assert "conflict" in get_failure_marker(machines.local).read_text()


def test_should_clear_failure_after_sync_succeeds(machines: Machines) -> None:
    marker = get_failure_marker(machines.local)
    marker.parent.mkdir(parents=True)
    marker.write_text("conflict\n")

    run_sync(machines.local)

    assert not marker.exists()


def test_should_keep_failure_while_another_sync_holds_lock(
    machines: Machines,
) -> None:
    marker = get_failure_marker(machines.local)
    marker.parent.mkdir(parents=True)
    marker.write_text("conflict\n")

    with (machines.local / ".git" / "sync-org.lock").open("w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run_sync(machines.local)

    assert marker.exists()


def test_should_keep_failure_while_git_index_is_locked(machines: Machines) -> None:
    marker = get_failure_marker(machines.local)
    marker.parent.mkdir(parents=True)
    marker.write_text("conflict\n")
    (machines.local / ".git" / "index.lock").write_text("")

    run_sync(machines.local)

    assert marker.exists()


def test_should_report_conflict_when_state_dir_is_unwritable(
    machines: Machines,
) -> None:
    get_state_home(machines.local).write_text("not a directory")
    make_conflict(machines)

    result = run_sync(machines.local)

    assert "conflict" in result.stderr


def run_sync_with_undeletable_marker(
    machines: Machines,
) -> subprocess.CompletedProcess[str]:
    marker = get_failure_marker(machines.local)
    marker.parent.mkdir(parents=True)
    marker.write_text("conflict\n")
    marker.parent.chmod(0o500)
    try:
        return run_sync(machines.local)
    finally:
        marker.parent.chmod(0o700)


# Root ignores directory permissions, so the marker would be removed anyway.
requires_non_root = pytest.mark.skipif(
    os.geteuid() == 0, reason="root can remove files from a read-only directory")


@requires_non_root
def test_should_report_marker_that_cannot_be_removed(machines: Machines) -> None:
    result = run_sync_with_undeletable_marker(machines)

    assert "cannot remove" in result.stderr


@requires_non_root
def test_should_fail_when_marker_cannot_be_removed(machines: Machines) -> None:
    result = run_sync_with_undeletable_marker(machines)

    assert result.returncode == 1
