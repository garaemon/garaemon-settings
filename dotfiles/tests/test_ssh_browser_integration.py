"""Integration tests for ssh_browser.py over a real SSH connection.

Test names carry the requirement they verify. SSH_BROWSER_REQUIRED_REMOTES
names the remote hosts that must run, such as "loopback docker", so that CI
fails instead of skipping them.
"""

import os
import shlex
import shutil
import socket
import subprocess
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from ssh_browser_harness import (
    POLL_INTERVAL_SECONDS,
    LocalMachine,
    build_docker_image,
    create_local_machine,
    find_free_port,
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


ANSWER = "answer from the remote host"
# Three missed checks close a port, so this is long enough to expose a wrong close.
SEVERAL_CHECKS_SECONDS = POLL_INTERVAL_SECONDS * 6


@pytest.fixture
def separate_network(remote_kind: str) -> None:
    if remote_kind != "docker":
        pytest.skip("a port of the loopback remote host is a port of the local machine")


def build_server_command(port: int, method: str) -> str:
    """Return a command that answers one request or all requests on PORT."""
    program = (
        "import http.server as h\n"
        "class A(h.BaseHTTPRequestHandler):\n"
        " def do_GET(self):\n"
        f"  self.send_response(200);self.end_headers();self.wfile.write(b'{ANSWER} '+self.path.encode())\n"
        f"h.HTTPServer(('127.0.0.1',{port}),A).{method}()"
    )
    return f"python3 -c {shlex.quote(program)}"


def start_server(machine: LocalMachine, port: int, method: str = "serve_forever") -> int:
    process_id = machine.start_on_remote(build_server_command(port, method))
    entry = f":{port:04X} 00000000:0000 0A"
    wait_until(lambda: entry in machine.run_on_remote("cat /proc/net/tcp").stdout, "the server listens")
    return process_id


def open_url(machine: LocalMachine, url: str) -> subprocess.CompletedProcess[str]:
    return machine.run_on_remote(f"{machine.remote.shim} {shlex.quote(url)}")


def fetch(port: int, path: str) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as response:
        return response.read().decode()


def is_port_open(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


@pytest.mark.usefixtures("separate_network")
def test_r3_should_reach_remote_server_on_same_port(machine: LocalMachine) -> None:
    machine.connect()
    port = find_free_port()
    start_server(machine, port)
    completed = open_url(machine, f"http://localhost:{port}/app")
    assert completed.returncode == 0, completed.stderr
    assert machine.read_opened_urls() == [f"http://localhost:{port}/app"]
    assert fetch(port, "/app") == f"{ANSWER} /app"


@pytest.mark.usefixtures("separate_network")
def test_r4_should_deliver_oauth_callback_to_one_shot_server(machine: LocalMachine) -> None:
    machine.connect()
    port = find_free_port()
    start_server(machine, port, "handle_request")
    url = f"https://accounts.example.com/auth?redirect_uri=http%3A%2F%2Flocalhost%3A{port}%2Fcallback"
    completed = open_url(machine, url)
    assert completed.returncode == 0, completed.stderr
    time.sleep(SEVERAL_CHECKS_SECONDS)
    assert fetch(port, "/callback?code=1") == f"{ANSWER} /callback?code=1"


@contextmanager
def occupy_port(machine: LocalMachine, owner: str, port: int) -> Iterator[None]:
    if owner == "another SSH connection":
        machine.start_forward(port)
        wait_until(lambda: is_port_open(port), "the other forward listens")
        yield
        return
    with socket.socket(socket.AF_INET6 if owner == "::1" else socket.AF_INET) as application:
        application.bind((owner, port))
        application.listen()
        yield


@pytest.mark.parametrize("owner", ["127.0.0.1", "::1", "another SSH connection"])
def test_r5_should_fail_without_browser_when_port_is_busy(machine: LocalMachine, owner: str) -> None:
    machine.connect()
    port = find_free_port()
    with occupy_port(machine, owner, port):
        completed = open_url(machine, f"http://localhost:{port}")
    assert completed.returncode != 0
    assert completed.stderr == (
        f"ssh-browser: cannot forward port {port}: already in use on the local machine\n"
        f"  URL: http://localhost:{port}\n"
    )
    assert machine.read_opened_urls() == []
    assert machine.run_on_remote(f"cat {machine.remote.real_command_log}").stdout == ""


@pytest.mark.usefixtures("separate_network")
def test_r6_should_open_same_port_twice(machine: LocalMachine) -> None:
    machine.connect()
    port = find_free_port()
    start_server(machine, port)
    exit_codes = [open_url(machine, f"http://localhost:{port}").returncode for _ in range(2)]
    assert exit_codes == [0, 0]
    assert len(machine.read_opened_urls()) == 2


@pytest.mark.usefixtures("separate_network")
def test_r7_should_close_port_only_after_server_stops(machine: LocalMachine) -> None:
    machine.connect()
    port = find_free_port()
    server = start_server(machine, port)
    open_url(machine, f"http://localhost:{port}")
    time.sleep(SEVERAL_CHECKS_SECONDS)
    assert is_port_open(port)
    machine.run_on_remote(f"kill {server}")
    wait_until(lambda: not is_port_open(port), "the local port closes", timeout_seconds=5)
    # The SSH connection and serve must survive the close.
    assert open_url(machine, URL).returncode == 0


@pytest.mark.usefixtures("separate_network")
def test_r7_should_forward_again_after_close(machine: LocalMachine) -> None:
    machine.connect()
    port = find_free_port()
    server = start_server(machine, port)
    open_url(machine, f"http://localhost:{port}")
    time.sleep(SEVERAL_CHECKS_SECONDS)
    machine.run_on_remote(f"kill {server}")
    wait_until(lambda: not is_port_open(port), "the local port closes", timeout_seconds=5)
    start_server(machine, port)
    open_url(machine, f"http://localhost:{port}")
    assert fetch(port, "/") == f"{ANSWER} /"
