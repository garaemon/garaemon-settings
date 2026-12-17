"""Tests for the Org sync badge in dotfiles/dot_tmux.conf.

The test extracts the #() command of the badge from status-right and runs it
through /bin/sh -c, as tmux does, so a broken quote or a moved failure file
fails here instead of leaving the badge silently empty.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
TMUX_CONF = REPO_ROOT / "dotfiles" / "dot_tmux.conf"
BADGE_COMMAND_PATTERN = re.compile(r"#\((test -e [^)]*org-sync/failure[^)]*)\)")


@pytest.fixture
def badge_command() -> str:
    match = BADGE_COMMAND_PATTERN.search(TMUX_CONF.read_text())
    assert match is not None
    return match.group(1)


def run_badge(command: str, state_home: Path) -> str:
    return subprocess.run(
        ["/bin/sh", "-c", command],
        env={**os.environ, "XDG_STATE_HOME": str(state_home)},
        capture_output=True,
        text=True,
    ).stdout


def test_should_show_nothing_without_failure(
    badge_command: str, tmp_path: Path,
) -> None:
    assert run_badge(badge_command, tmp_path) == ""


def test_should_show_badge_while_failure_exists(
    badge_command: str, tmp_path: Path,
) -> None:
    marker = tmp_path / "org-sync" / "failure"
    marker.parent.mkdir()
    marker.write_text("conflict\n")

    assert "org sync failed" in run_badge(badge_command, tmp_path)
