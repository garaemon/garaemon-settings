#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Run sync_org.py every five minutes on this machine.

The script registers a launchd agent on macOS and a systemd user timer on
Linux. Only machines that hold the Org repository need the job, so this
script runs once per machine instead of shipping with the dotfiles. Running
it again rewrites the job and reloads it.

Usage: scripts/install_org_sync.py [--org-dir DIR]
"""

import argparse
import os
import plistlib
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from pathlib import Path
from typing import assert_never

SYNC_INTERVAL_SECONDS = 300
LAUNCHD_LABEL = "com.github.garaemon.org-sync"
SYSTEMD_UNIT = "org-sync"
SYNC_SCRIPT = Path(__file__).resolve().parent / "sync_org.py"

CommandRunner = Callable[[Sequence[str]], None]


class Platform(Enum):
    MACOS = "darwin"
    LINUX = "linux"


def parse_platform(platform_name: str) -> Platform:
    """Return the platform that sys.platform names; raise ValueError otherwise."""
    return Platform(platform_name)


def parse_org_dir(argv: Sequence[str], environ: Mapping[str, str]) -> Path:
    """Return the absolute Org repository path from the command line."""
    home = Path(environ.get("HOME") or Path.home())
    default_org_dir = environ.get("ORG_DIR") or str(
        home / "ghq" / "github.com" / "garaemon" / "org")
    parser = argparse.ArgumentParser(
        description="Run sync_org.py every five minutes on this machine.")
    parser.add_argument(
        "--org-dir", type=Path, default=Path(default_org_dir),
        help="Org repository (default: $ORG_DIR or ~/ghq/github.com/garaemon/org)")
    return parser.parse_args(argv).org_dir.resolve()


def find_uv(search_path: str) -> Path:
    """Return the first uv on search_path that is not a mise shim.

    A mise shim picks the uv version from the working directory, and a
    launchd or systemd job starts outside any directory that sets one, so
    the shim fails there. Raises FileNotFoundError when no other uv exists.
    """
    for directory in search_path.split(os.pathsep):
        candidate = Path(directory) / "uv"
        is_mise_shim = Path(directory).parts[-2:] == ("mise", "shims")
        if not is_mise_shim and candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise FileNotFoundError("no uv outside the mise shims on PATH")


def build_sync_command(uv_path: Path, sync_script: Path, org_dir: Path) -> list[str]:
    """Return the command that the job runs.

    The job calls uv by absolute path because launchd and systemd start it
    with a PATH that may not hold uv.
    """
    return [str(uv_path), "run", "--script", str(sync_script),
            "--org-dir", str(org_dir)]


def run_command(command: Sequence[str]) -> None:
    subprocess.run(command, check=True)


def install_launch_agent(
    home: Path, sync_command: Sequence[str], runner: CommandRunner,
) -> None:
    """Write the launchd agent under home and load it into the GUI session."""
    plist_path = home / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
    log_path = home / "Library" / "Logs" / "org-sync.log"
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    agent = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": list(sync_command),
        # git and ssh live in these directories, not in the launchd PATH.
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        "StartInterval": SYNC_INTERVAL_SECONDS,
        "RunAtLoad": True,
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
    }
    with plist_path.open("wb") as plist_file:
        plistlib.dump(agent, plist_file)
    domain = f"gui/{os.getuid()}"
    # bootstrap fails while an older copy of the agent is still loaded.
    try:
        runner(["launchctl", "bootout", domain, str(plist_path)])
    except subprocess.CalledProcessError:
        pass
    runner(["launchctl", "bootstrap", domain, str(plist_path)])
    print(f"Loaded {plist_path}; log: {log_path}")


def install_systemd_timer(
    home: Path, sync_command: Sequence[str], runner: CommandRunner,
) -> None:
    """Write the systemd user units under home and enable the timer."""
    unit_dir = home / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    (unit_dir / f"{SYSTEMD_UNIT}.service").write_text(
        "[Unit]\n"
        "Description=Commit, rebase, and push the Org repository\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart={shlex.join(sync_command)}\n"
    )
    (unit_dir / f"{SYSTEMD_UNIT}.timer").write_text(
        "[Unit]\n"
        "Description=Sync the Org repository every five minutes\n"
        "\n"
        "[Timer]\n"
        "OnBootSec=2min\n"
        f"OnUnitActiveSec={SYNC_INTERVAL_SECONDS // 60}min\n"
        f"Unit={SYSTEMD_UNIT}.service\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    runner(["systemctl", "--user", "daemon-reload"])
    runner(["systemctl", "--user", "enable", "--now", f"{SYSTEMD_UNIT}.timer"])
    print(f"Enabled {SYSTEMD_UNIT}.timer; log: journalctl --user -u {SYSTEMD_UNIT}")


def main() -> int:
    org_dir = parse_org_dir(sys.argv[1:], os.environ)
    try:
        uv_path = find_uv(os.environ.get("PATH", ""))
    except FileNotFoundError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    try:
        platform = parse_platform(sys.platform)
    except ValueError:
        print(f"Error: unsupported platform {sys.platform}", file=sys.stderr)
        return 1
    sync_command = build_sync_command(uv_path, SYNC_SCRIPT, org_dir)
    match platform:
        case Platform.MACOS:
            install_launch_agent(Path.home(), sync_command, run_command)
        case Platform.LINUX:
            install_systemd_timer(Path.home(), sync_command, run_command)
        case _:
            assert_never(platform)
    return 0


if __name__ == "__main__":
    sys.exit(main())
