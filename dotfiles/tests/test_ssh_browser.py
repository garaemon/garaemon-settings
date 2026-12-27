"""Unit tests for ssh_browser.py: everything that needs no SSH connection.

Test names carry the requirement they verify, such as r9 or r10.
"""

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest


DOTFILES_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = DOTFILES_ROOT / "dot_local/libexec/ssh-browser/executable_ssh_browser.py"
ZSH_SETUP = DOTFILES_ROOT / "dot_zsh/ssh-browser.zsh"
REAL_COMMAND_NAME = "open" if sys.platform == "darwin" else "xdg-open"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ssh_browser", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses looks the defining module up in sys.modules.
    sys.modules["ssh_browser"] = module
    spec.loader.exec_module(module)
    return module


ssh_browser = load_script()


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/login/device",
        "http://localhost:3000",
        "HTTPS://example.com/?q=a%20b&x=1#top",
    ],
)
def test_r1_should_accept_web_url(url: str) -> None:
    assert ssh_browser.parse_web_url(url).text == url


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ssh://example.com",
        "https://",
        "http://[broken",
        "http://localhost:99999",
        "https://example.com/a b",
        "https://example.com/\n-a",
        "/tmp/report.pdf",
        "-a",
        "",
    ],
)
def test_r9_should_reject_anything_but_web_url(url: str) -> None:
    with pytest.raises(ssh_browser.InvalidUrlError):
        ssh_browser.parse_web_url(url)


@pytest.mark.parametrize(
    "line",
    [b"not json", b"[]", b"{}", b'{"url": 1}', b"\xff\xfe", b'{"url": "file:///etc/passwd"}'],
)
def test_r9_should_reject_malformed_request(line: bytes) -> None:
    with pytest.raises(ssh_browser.InvalidRequestError):
        ssh_browser.parse_open_request(line)


def test_r1_should_round_trip_request() -> None:
    url = ssh_browser.parse_web_url("https://example.com")
    assert ssh_browser.parse_open_request(ssh_browser.encode_open_request(url)) == url


def test_r1_should_round_trip_opened_response() -> None:
    response = ssh_browser.Opened()
    assert ssh_browser.parse_response(ssh_browser.encode_response(response)) == response


def test_r1_should_round_trip_rejected_response() -> None:
    response = ssh_browser.Rejected(reason="no browser")
    assert ssh_browser.parse_response(ssh_browser.encode_response(response)) == response


def test_r8_should_read_master_pid_from_check_output() -> None:
    assert ssh_browser.parse_master_pid("Master running (pid=6056)\r\n") == 6056


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://localhost:3000/app", (3000,)),
        ("http://127.0.0.1:8080", (8080,)),
        ("http://LOCALHOST", (80,)),
        ("https://localhost", (443,)),
        ("https://example.com:3000", ()),
        ("https://localhost.example.com:3000", ()),
    ],
)
def test_r3_should_find_port_of_localhost_url(url: str, expected: tuple[int, ...]) -> None:
    assert ssh_browser.find_remote_ports(ssh_browser.parse_web_url(url)) == expected


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("redirect_uri=http%3A%2F%2Flocalhost%3A8085%2Fcallback", (8085,)),
        ("a=1&redirect_uri=http://127.0.0.1:8085", (8085,)),
        ("redirect_uri=https%3A%2F%2Fexample.com%3A8085", ()),
        # Without a port, the user usually copies the code by hand.
        ("redirect_uri=http%3A%2F%2Flocalhost", ()),
        ("redirect_uri=http%3A%2F%2Flocalhost%3A99999", ()),
        ("redirect_uri=urn%3Aietf%3Awg%3Aoauth%3A2.0%3Aoob", ()),
        ("next=http%3A%2F%2Flocalhost%3A8085", ()),
    ],
)
def test_r4_should_find_port_of_oauth_redirect(query: str, expected: tuple[int, ...]) -> None:
    url = ssh_browser.parse_web_url(f"https://accounts.example.com/auth?{query}")
    assert ssh_browser.find_remote_ports(url) == expected


def test_r4_should_list_each_port_once() -> None:
    url = ssh_browser.parse_web_url("http://localhost:3000/?redirect_uri=http://localhost:3000/cb")
    assert ssh_browser.find_remote_ports(url) == (3000,)


def observe(state: object, *listening: bool) -> object:
    """Feed one check result per five seconds, starting at second 5."""
    for index, is_listening in enumerate(listening, start=1):
        state = ssh_browser.advance_forward(state, is_listening, now=index * 5.0)
    return state


def test_r7_should_finish_after_three_misses() -> None:
    state = ssh_browser.WaitingForServer(since=0.0)
    assert observe(state, True, False, False, False) == ssh_browser.Finished()


def test_r7_should_survive_restart_between_checks() -> None:
    state = ssh_browser.WaitingForServer(since=0.0)
    assert observe(state, True, False, False, True) == ssh_browser.ServerSeen(missed_checks=0)


def test_r7_should_wait_for_server_that_has_not_started() -> None:
    state = ssh_browser.WaitingForServer(since=0.0)
    assert observe(state, *[False] * 11) == state


def test_r7_should_give_up_when_server_never_starts() -> None:
    state = ssh_browser.WaitingForServer(since=0.0)
    assert observe(state, *[False] * 12) == ssh_browser.Finished()


@pytest.mark.parametrize("family", [socket.AF_INET, socket.AF_INET6])
def test_r7_should_list_listening_port_without_connecting(family: socket.AddressFamily) -> None:
    with socket.socket(family) as server:
        server.bind(("127.0.0.1" if family == socket.AF_INET else "::1", 0))
        server.listen()
        server.setblocking(False)
        completed = subprocess.run(
            ["sh", "-c", ssh_browser.LIST_PORTS_COMMAND], capture_output=True, text=True, check=True
        )
        assert server.getsockname()[1] in ssh_browser.parse_listening_ports(completed.stdout)
        with pytest.raises(BlockingIOError):
            server.accept()


def test_r7_should_ignore_unrelated_output_of_remote_shell() -> None:
    output = "Welcome! 3000\nSSH_BROWSER_PORT=0x0BB9\nSSH_BROWSER_PORT=8080\n"
    assert ssh_browser.parse_listening_ports(output) == {3001, 8080}


def write_executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


class ShimSandbox:
    """A home directory with the shim first on PATH and a fake real command."""

    def __init__(self, root: Path) -> None:
        self.home = root / "home"
        (self.home / ".ssh").mkdir(parents=True)
        self.shim = root / "shims" / REAL_COMMAND_NAME
        self.shim.parent.mkdir()
        self.shim.symlink_to(SCRIPT)
        self.log = root / "real.log"
        self.bin = root / "bin"
        write_executable(
            self.bin / REAL_COMMAND_NAME,
            f'printf "%s|" "$@" "BROWSER=$BROWSER" >> "{self.log}"\nexit 7',
        )

    def run_shim(
        self, *arguments: str, ssh_connection: str = "", tmux: str = "", browser: str = ""
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "HOME": str(self.home),
            "PATH": f"{self.shim.parent}:{self.bin}:{Path(sys.executable).parent}:/usr/bin:/bin",
            "BROWSER": browser or str(self.shim),
        }
        if ssh_connection:
            env["SSH_CONNECTION"] = ssh_connection
        if tmux:
            env["TMUX"] = tmux
        return subprocess.run(
            [str(self.shim), *arguments], env=env, capture_output=True, text=True, timeout=20
        )


@pytest.fixture
def sandbox(tmp_path: Path) -> ShimSandbox:
    return ShimSandbox(tmp_path)


def test_r10_should_run_real_command_when_not_over_ssh(sandbox: ShimSandbox) -> None:
    sandbox.run_shim("https://example.com")
    assert sandbox.log.read_text() == "https://example.com|BROWSER=|"


def test_r10_should_pass_file_arguments_unchanged(sandbox: ShimSandbox) -> None:
    sandbox.run_shim("-a", "Some App", "report.pdf", ssh_connection="1.1.1.1 1 2.2.2.2 22")
    assert sandbox.log.read_text() == "-a|Some App|report.pdf|BROWSER=|"


def test_r10_should_run_real_command_when_socket_is_missing(sandbox: ShimSandbox) -> None:
    sandbox.run_shim("https://example.com", ssh_connection="1.1.1.1 1 2.2.2.2 22")
    assert sandbox.log.read_text() == "https://example.com|BROWSER=|"


def test_r10_should_return_exit_code_of_real_command(sandbox: ShimSandbox) -> None:
    assert sandbox.run_shim("https://example.com").returncode == 7


def test_r10_should_keep_browser_that_user_chose(sandbox: ShimSandbox) -> None:
    sandbox.run_shim("https://example.com", browser="firefox")
    assert sandbox.log.read_text() == "https://example.com|BROWSER=firefox|"


def test_r10_should_print_url_when_no_real_command_exists(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ssh_browser, "find_real_command", lambda env: None)
    exit_code = ssh_browser.open_from_remote(["https://example.com"], {})
    assert exit_code == 127 and "https://example.com" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("tmux_script", "own_value", "expected"),
    [
        ('echo "SSH_CONNECTION=1.1.1.1 1 2.2.2.2 22"', "", True),
        ('echo "-SSH_CONNECTION"', "1.1.1.1 1 2.2.2.2 22", False),
        ('echo "unknown variable: SSH_CONNECTION" >&2; exit 1', "1.1.1.1 1 2.2.2.2 22", True),
        ('echo "unknown variable: SSH_CONNECTION" >&2; exit 1', "", False),
    ],
)
def test_r12_should_prefer_session_state_of_tmux(
    tmp_path: Path, tmux_script: str, own_value: str, expected: bool
) -> None:
    write_executable(tmp_path / "tmux", tmux_script)
    env = {"TMUX": "/tmp/t,1,0", "PATH": f"{tmp_path}:/usr/bin:/bin", "SSH_CONNECTION": own_value}
    assert ssh_browser.is_ssh_session(env) is expected


@pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh is not installed")
@pytest.mark.parametrize(
    ("initial_browser", "expected_browser"),
    [("", f"shims/{REAL_COMMAND_NAME}"), ("vscode-helper", "vscode-helper")],
)
def test_should_configure_zsh(tmp_path: Path, initial_browser: str, expected_browser: str) -> None:
    shim_dir = tmp_path / ".local/libexec/ssh-browser/shims"
    write_executable(shim_dir / REAL_COMMAND_NAME, "true")
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    if initial_browser:
        env["BROWSER"] = initial_browser
    completed = subprocess.run(
        # Source the file twice, because a nested shell inherits PATH.
        ["zsh", "-f", "-c", f'source "{ZSH_SETUP}"; source "{ZSH_SETUP}"; print -r -- "$PATH $BROWSER"'],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    path, browser = completed.stdout.strip().split(" ")
    assert path == f"{shim_dir}:/usr/bin:/bin"
    assert browser.endswith(expected_browser)


@pytest.mark.skipif(shutil.which("chezmoi") is None, reason="chezmoi is not installed")
def test_should_install_only_the_shim_of_this_platform(tmp_path: Path) -> None:
    listing = subprocess.run(
        ["chezmoi", "managed", "--source", str(DOTFILES_ROOT), "--destination", str(tmp_path)],
        env={**os.environ, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    shims = [line for line in listing if line.startswith(".local/libexec/ssh-browser/shims/")]
    assert shims == [f".local/libexec/ssh-browser/shims/{REAL_COMMAND_NAME}"]


def test_response_should_be_one_json_line() -> None:
    encoded = ssh_browser.encode_response(ssh_browser.Rejected(reason="a\nb"))
    assert encoded.count(b"\n") == 1 and json.loads(encoded)["status"] == "rejected"
