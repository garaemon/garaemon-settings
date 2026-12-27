"""Tests for dotfiles/dot_zsh/org-sync-functions.zsh.

The function uses only syntax that bash also accepts, so the tests source the
file from bash, as the tests of git-functions.zsh do.
"""

import os
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
ORG_SYNC_FUNCTIONS_ZSH = REPO_ROOT / "dotfiles" / "dot_zsh" / "org-sync-functions.zsh"


def run_show_failure(state_home: Path) -> str:
    return subprocess.run(
        ["bash", "-c", f'source "{ORG_SYNC_FUNCTIONS_ZSH}" && show_org_sync_failure'],
        env={**os.environ, "XDG_STATE_HOME": str(state_home)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_should_print_nothing_without_failure(tmp_path: Path) -> None:
    assert run_show_failure(tmp_path) == ""


def test_should_print_failure_message(tmp_path: Path) -> None:
    marker = tmp_path / "org-sync" / "failure"
    marker.parent.mkdir()
    marker.write_text("2026-12-16 21:00:00 conflict with origin/main\n")

    output = run_show_failure(tmp_path)

    assert "conflict with origin/main" in output
