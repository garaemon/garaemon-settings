"""Tests for scripts/install-org-sync.sh.

Stubs of uname, launchctl, and systemctl on PATH select the platform and
record the calls, so no test registers a real job.
"""

import os
import plistlib
import subprocess
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install-org-sync.sh"
SYNC_SCRIPT = REPO_ROOT / "scripts" / "sync-org.sh"
PLIST_NAME = "com.github.garaemon.org-sync.plist"


class Platform(Enum):
    MACOS = "Darwin"
    LINUX = "Linux"


@dataclass(frozen=True)
class InstallEnvironment:
    home: Path
    org_dir: Path
    call_log: Path
    env: dict[str, str]


def write_stub(stub_dir: Path, name: str, body: str) -> None:
    stub = stub_dir / name
    stub.write_text(f"#!/bin/bash\n{body}\n")
    stub.chmod(0o755)


def prepare_environment(tmp_path: Path, platform: Platform) -> InstallEnvironment:
    home = tmp_path / "home"
    home.mkdir()
    org_dir = tmp_path / "org"
    org_dir.mkdir()
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    call_log = tmp_path / "calls"
    call_log.touch()
    write_stub(stub_dir, "uname", f"echo {platform.value}")
    for command in ("launchctl", "systemctl"):
        write_stub(stub_dir, command, f'echo "{command} $*" >> "{call_log}"')
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PATH"] = f"{stub_dir}{os.pathsep}{env['PATH']}"
    return InstallEnvironment(home, org_dir, call_log, env)


def run_install(environment: InstallEnvironment) -> None:
    subprocess.run(
        ["bash", str(INSTALL_SCRIPT), "--org-dir", str(environment.org_dir)],
        env=environment.env,
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.fixture
def macos(tmp_path: Path) -> InstallEnvironment:
    return prepare_environment(tmp_path, Platform.MACOS)


@pytest.fixture
def linux(tmp_path: Path) -> InstallEnvironment:
    return prepare_environment(tmp_path, Platform.LINUX)


def read_plist(environment: InstallEnvironment) -> dict[str, object]:
    plist_path = environment.home / "Library" / "LaunchAgents" / PLIST_NAME
    with plist_path.open("rb") as plist_file:
        return plistlib.load(plist_file)


def test_should_run_sync_script_from_launch_agent(
    macos: InstallEnvironment,
) -> None:
    run_install(macos)

    assert read_plist(macos)["ProgramArguments"] == [
        "/bin/bash", str(SYNC_SCRIPT), "--org-dir", str(macos.org_dir)]


def test_should_run_launch_agent_every_five_minutes(
    macos: InstallEnvironment,
) -> None:
    run_install(macos)

    assert read_plist(macos)["StartInterval"] == 300


def test_should_bootstrap_launch_agent(macos: InstallEnvironment) -> None:
    run_install(macos)

    plist_path = macos.home / "Library" / "LaunchAgents" / PLIST_NAME
    assert f"launchctl bootstrap gui/{os.getuid()} {plist_path}" in (
        macos.call_log.read_text().splitlines())


def test_should_run_sync_script_from_systemd_service(
    linux: InstallEnvironment,
) -> None:
    run_install(linux)

    service = linux.home / ".config" / "systemd" / "user" / "org-sync.service"
    assert (f"ExecStart=/bin/bash {SYNC_SCRIPT} --org-dir {linux.org_dir}"
            in service.read_text().splitlines())


def test_should_run_systemd_timer_every_five_minutes(
    linux: InstallEnvironment,
) -> None:
    run_install(linux)

    timer = linux.home / ".config" / "systemd" / "user" / "org-sync.timer"
    assert "OnUnitActiveSec=5min" in timer.read_text().splitlines()


def test_should_enable_systemd_timer(linux: InstallEnvironment) -> None:
    run_install(linux)

    assert "systemctl --user enable --now org-sync.timer" in (
        linux.call_log.read_text().splitlines())
