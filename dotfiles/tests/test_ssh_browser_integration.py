"""Integration tests for ssh_browser.py over a real SSH connection.

Test names carry the requirement they verify. SSH_BROWSER_REQUIRED_REMOTES
names the remote hosts that must run, such as "loopback docker", so that CI
fails instead of skipping them.
"""

import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from ssh_browser_harness import (
    LocalMachine,
    build_docker_image,
    create_local_machine,
    wait_until,
)


URL = "https://github.com/login/device?a=1&b=2"
SOCKET = "$HOME/.ssh/ssh-browser.sock"
TMUX = "tmux -L ssh-browser-test -f /dev/null"
WITHOUT_SSH = "env -u SSH_CONNECTION -u SSH_CLIENT -u SSH_TTY"


def is_remote_available(kind: str) -> bool:
    if kind == "loopback":
        return Path("/usr/sbin/sshd").exists() and shutil.which("tmux") is not None
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True, check=False).returncode == 0


@pytest.fixture(scope="module", params=["loopback", "docker"])
def remote_kind(request: pytest.FixtureRequest) -> str:
    kind = str(request.param)
    required = os.environ.get("SSH_BROWSER_REQUIRED_REMOTES", "").split()
    if kind not in required and not is_remote_available(kind):
        pytest.skip(f"the {kind} remote host is not available")
    if kind == "docker":
        build_docker_image()
    return kind


@pytest.fixture
def machine(remote_kind: str) -> Iterator[LocalMachine]:
    with create_local_machine(remote_kind) as local_machine:
        yield local_machine


def test_r1_should_open_url_within_two_seconds(machine: LocalMachine) -> None:
    machine.connect()
    started_at = time.monotonic()
    completed = machine.run_on_remote(f"{machine.remote.shim} {shlex.quote(URL)}")
    elapsed_seconds = time.monotonic() - started_at
    assert completed.returncode == 0, completed.stderr
    assert machine.read_opened_urls() == [URL]
    assert elapsed_seconds < 2


def test_r1_should_find_shim_before_real_command_on_path(machine: LocalMachine) -> None:
    machine.connect()
    machine.run_on_remote(f"{Path(machine.remote.shim).name} {shlex.quote(URL)}")
    assert machine.read_opened_urls() == [URL]


def test_r8_should_stop_serving_after_disconnect(machine: LocalMachine) -> None:
    machine.connect()
    assert len(machine.list_serve_processes()) == 1
    machine.disconnect()
    wait_until(lambda: not machine.list_serve_processes(), "serve exits", timeout_seconds=5)
    assert list(machine.state.glob("ssh-browser/*.sock")) == []


def test_r9_should_reject_file_url_sent_to_the_socket(machine: LocalMachine) -> None:
    machine.connect()
    client = (
        "import os,socket;s=socket.socket(socket.AF_UNIX);"
        "s.connect(os.path.expanduser('~/.ssh/ssh-browser.sock'));"
        "s.sendall(b'{\"url\": \"file:///etc/passwd\"}\\n');print(s.recv(999).decode())"
    )
    completed = machine.run_on_remote(f"python3 -c {shlex.quote(client)}")
    assert '"rejected"' in completed.stdout
    assert machine.read_opened_urls() == []


def test_r9_should_keep_socket_private_to_owner(machine: LocalMachine) -> None:
    machine.connect()
    assert machine.run_on_remote(f'ls -l "{SOCKET}"').stdout.startswith("srw-------")


def test_r11_should_work_after_crash_and_immediate_reconnect(machine: LocalMachine) -> None:
    master = machine.connect()
    machine.crash(master)
    machine.connect()
    completed = machine.run_on_remote(f"{machine.remote.shim} {shlex.quote(URL)}")
    assert completed.returncode == 0, completed.stderr
    assert machine.read_opened_urls() == [URL]
    wait_until(lambda: len(machine.list_serve_processes()) == 1, "the old serve exits")


class TmuxSession:
    """A tmux session on the remote host whose only pane stays open."""

    def __init__(self, machine: LocalMachine) -> None:
        self._machine = machine

    def create(self, prefix: str = "") -> None:
        self._machine.run_on_remote(f"{prefix} {TMUX} new-session -d -s work /bin/sh")

    def attach(self, prefix: str = "") -> None:
        # A tmux client of a dead connection can outlive it for a moment.
        self._machine.run_on_remote(f"{TMUX} detach-client -s work")
        wait_until(lambda: not self._list_clients(), "old clients detach")
        self._machine.start_terminal(f"{prefix} {TMUX} attach-session -t work")
        wait_until(lambda: bool(self._list_clients()), "the client attaches")

    def _list_clients(self) -> str:
        return self._machine.run_on_remote(f"{TMUX} list-clients -t work").stdout

    def open_url_in_pane(self) -> None:
        command = f"{self._machine.remote.shim} '{URL}'"
        self._machine.run_on_remote(f"{TMUX} send-keys -t work {shlex.quote(command)} Enter")

    def kill(self) -> None:
        self._machine.run_on_remote(f"{TMUX} kill-server")


@pytest.fixture
def tmux(machine: LocalMachine) -> Iterator[TmuxSession]:
    session = TmuxSession(machine)
    yield session
    session.kill()


def test_r12_should_open_url_from_old_pane_after_reconnect(
    machine: LocalMachine, tmux: TmuxSession
) -> None:
    master = machine.connect()
    tmux.create()
    tmux.attach()
    machine.crash(master)
    machine.connect()
    tmux.attach()
    tmux.open_url_in_pane()
    wait_until(lambda: machine.read_opened_urls() == [URL], "the browser opens")


def test_r12_should_open_url_from_pane_that_started_without_ssh(
    machine: LocalMachine, tmux: TmuxSession
) -> None:
    machine.connect()
    tmux.create(prefix=WITHOUT_SSH)
    tmux.attach()
    tmux.open_url_in_pane()
    wait_until(lambda: machine.read_opened_urls() == [URL], "the browser opens")


def test_r12_should_run_real_command_after_direct_attach(
    machine: LocalMachine, tmux: TmuxSession
) -> None:
    machine.connect()
    tmux.create()
    tmux.attach()
    tmux.attach(prefix=WITHOUT_SSH)
    tmux.open_url_in_pane()
    log = machine.remote.real_command_log
    wait_until(
        lambda: machine.run_on_remote(f"cat {log}").stdout == f"{URL}\n", "the real command runs"
    )
    assert machine.read_opened_urls() == []


def test_r9_should_deny_other_users_of_the_remote_host(machine: LocalMachine, remote_kind: str) -> None:
    if remote_kind != "docker":
        pytest.skip("only the container has a second user")
    machine.connect()
    container = subprocess.check_output(
        ["docker", "ps", "-q", "--filter", f"publish={machine.remote.port}"], text=True
    ).strip()
    client = (
        "import socket;"
        f"socket.socket(socket.AF_UNIX).connect('{machine.remote.home}/.ssh/ssh-browser.sock')"
    )
    completed = subprocess.run(
        ["docker", "exec", "-u", "stranger", container, "python3", "-c", client],
        capture_output=True,
        text=True,
        check=False,
    )
    assert "PermissionError" in completed.stderr
