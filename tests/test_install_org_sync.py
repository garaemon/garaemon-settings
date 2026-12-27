"""Tests for scripts/install_org_sync.py.

The tests import the script and hand each installer a recorder in place of
launchctl and systemctl, so no test registers a real job.
"""

import importlib.util
import plistlib
import sys
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install_org_sync.py"
SYNC_COMMAND = ["/opt/uv", "run", "--script", "/repo/scripts/sync_org.py",
                "--org-dir", "/home/user/org"]
PLIST_NAME = "com.github.garaemon.org-sync.plist"


class CommandRecorder:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def run(self, command: Sequence[str]) -> None:
        self.commands.append(list(command))


def load_install_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("install_org_sync", INSTALL_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["install_org_sync"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def install_module() -> ModuleType:
    return load_install_module()


def read_plist(home: Path) -> dict[str, object]:
    with (home / "Library" / "LaunchAgents" / PLIST_NAME).open("rb") as plist_file:
        return plistlib.load(plist_file)


def test_should_build_sync_command_with_uv(install_module: ModuleType) -> None:
    command = install_module.build_sync_command(
        Path("/opt/uv"), Path("/repo/scripts/sync_org.py"), Path("/home/user/org"))

    assert command == SYNC_COMMAND


def test_should_run_sync_command_from_launch_agent(
    install_module: ModuleType, tmp_path: Path,
) -> None:
    install_module.install_launch_agent(tmp_path, SYNC_COMMAND, CommandRecorder().run)

    assert read_plist(tmp_path)["ProgramArguments"] == SYNC_COMMAND


def test_should_run_launch_agent_every_five_minutes(
    install_module: ModuleType, tmp_path: Path,
) -> None:
    install_module.install_launch_agent(tmp_path, SYNC_COMMAND, CommandRecorder().run)

    assert read_plist(tmp_path)["StartInterval"] == 300


def test_should_bootstrap_launch_agent(
    install_module: ModuleType, tmp_path: Path,
) -> None:
    recorder = CommandRecorder()

    install_module.install_launch_agent(tmp_path, SYNC_COMMAND, recorder.run)

    plist_path = tmp_path / "Library" / "LaunchAgents" / PLIST_NAME
    assert recorder.commands[-1][:2] == ["launchctl", "bootstrap"]
    assert recorder.commands[-1][-1] == str(plist_path)


def test_should_run_sync_command_from_systemd_service(
    install_module: ModuleType, tmp_path: Path,
) -> None:
    install_module.install_systemd_timer(tmp_path, SYNC_COMMAND, CommandRecorder().run)

    service = tmp_path / ".config" / "systemd" / "user" / "org-sync.service"
    assert f"ExecStart={' '.join(SYNC_COMMAND)}" in service.read_text().splitlines()


def test_should_run_systemd_timer_every_five_minutes(
    install_module: ModuleType, tmp_path: Path,
) -> None:
    install_module.install_systemd_timer(tmp_path, SYNC_COMMAND, CommandRecorder().run)

    timer = tmp_path / ".config" / "systemd" / "user" / "org-sync.timer"
    assert "OnUnitActiveSec=5min" in timer.read_text().splitlines()


def test_should_enable_systemd_timer(
    install_module: ModuleType, tmp_path: Path,
) -> None:
    recorder = CommandRecorder()

    install_module.install_systemd_timer(tmp_path, SYNC_COMMAND, recorder.run)

    assert recorder.commands[-1] == [
        "systemctl", "--user", "enable", "--now", "org-sync.timer"]


def test_should_reject_unsupported_platform(install_module: ModuleType) -> None:
    with pytest.raises(ValueError):
        install_module.parse_platform("win32")


def make_executable(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    executable = directory / name
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    return executable


def test_should_skip_mise_shim_when_finding_uv(
    install_module: ModuleType, tmp_path: Path,
) -> None:
    shim_dir = tmp_path / "mise" / "shims"
    make_executable(shim_dir, "uv")
    real_uv = make_executable(tmp_path / "bin", "uv")

    found = install_module.find_uv(f"{shim_dir}:{real_uv.parent}")

    assert found == real_uv


def test_should_reject_path_with_only_mise_shim(
    install_module: ModuleType, tmp_path: Path,
) -> None:
    shim_dir = tmp_path / "mise" / "shims"
    make_executable(shim_dir, "uv")

    with pytest.raises(FileNotFoundError):
        install_module.find_uv(str(shim_dir))
