"""Test harness: a local machine and a remote host joined by a real SSH connection.

Two remote hosts are available:

- loopback: a private sshd of the current user on 127.0.0.1.
- docker: a Linux container, which has its own network and file system.
"""

import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


TESTS_ROOT = Path(__file__).resolve().parent
SCRIPT = TESTS_ROOT.parent / "dot_local/libexec/ssh-browser/executable_ssh_browser.py"
IMAGE = "ssh-browser-remote"
POLL_INTERVAL_SECONDS = 0.5


def wait_until(condition: Callable[[], bool], what: str, timeout_seconds: float = 10) -> None:
    deadline = time.monotonic() + timeout_seconds
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError(f"timed out waiting until {what}")
        time.sleep(0.05)


@dataclass(frozen=True)
class RemoteHost:
    """How to reach a running remote host, and where its files live."""

    port: int
    user: str
    home: str
    shim: str
    real_command_log: str


def write_executable(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


def prepare_remote_files(root: Path, seen_root: str, shim_name: str) -> None:
    """Fill ROOT, which the remote host sees as SEEN_ROOT."""
    for name in ("shims", "bin", "log"):
        (root / name).mkdir()
    (root / "log").chmod(0o777)
    shutil.copy(SCRIPT, root / "ssh_browser.py")
    (root / "shims" / shim_name).symlink_to("../ssh_browser.py")
    write_executable(
        root / "bin" / shim_name, f'printf "%s\\n" "$1" >> {seen_root}/log/real'
    )


def write_sshd_config(root: Path, seen_root: str, lines: list[str], environment: str) -> None:
    common = [
        f"AuthorizedKeysFile {seen_root}/authorized_keys",
        "StrictModes no",
        "PasswordAuthentication no",
        "PidFile none",
        f"SetEnv {environment}",
    ]
    (root / "sshd_config").write_text("\n".join([*lines, *common]) + "\n")


def find_free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextmanager
def run_loopback_remote(root: Path) -> Iterator[RemoteHost]:
    shim_name = "open" if sys.platform == "darwin" else "xdg-open"
    prepare_remote_files(root, str(root), shim_name)
    home = root / "home"
    (home / ".ssh").mkdir(parents=True, mode=0o700)
    port = find_free_port()
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", root / "host"], check=True)
    # HOME keeps the remote host away from the real ~/.ssh of the developer.
    path = f"{root}/shims:{root}/bin:{os.environ['PATH']}"
    write_sshd_config(
        root,
        str(root),
        [f"Port {port}", "ListenAddress 127.0.0.1", f"HostKey {root}/host", "UsePAM no"],
        f'HOME={home} "PATH={path}"',
    )
    server = subprocess.Popen(
        ["/usr/sbin/sshd", "-D", "-f", root / "sshd_config", "-E", root / "sshd.log"]
    )
    try:
        yield RemoteHost(
            port=port,
            user=os.environ.get("USER") or subprocess.check_output(["id", "-un"], text=True).strip(),
            home=str(home),
            shim=str(root / "shims" / shim_name),
            real_command_log=str(root / "log/real"),
        )
    finally:
        server.terminate()
        server.wait()


def build_docker_image() -> None:
    subprocess.run(
        ["docker", "build", "-q", "-t", IMAGE, TESTS_ROOT / "ssh_browser_remote"],
        check=True,
        stdout=subprocess.DEVNULL,
    )


@contextmanager
def run_docker_remote(root: Path) -> Iterator[RemoteHost]:
    seen_root = "/remote"
    prepare_remote_files(root, seen_root, "xdg-open")
    path = f"{seen_root}/shims:{seen_root}/bin:/usr/local/bin:/usr/bin:/bin"
    write_sshd_config(root, seen_root, [], f"PATH={path}")
    root.chmod(0o755)
    container = subprocess.check_output(
        ["docker", "run", "-d", "--rm", "-p", "127.0.0.1::22", "-v", f"{root}:{seen_root}", IMAGE],
        text=True,
    ).strip()
    try:
        published = subprocess.check_output(["docker", "port", container, "22"], text=True)
        yield RemoteHost(
            port=int(published.splitlines()[0].rsplit(":", 1)[1]),
            user="dev",
            home="/home/dev",
            shim=f"{seen_root}/shims/xdg-open",
            real_command_log=f"{seen_root}/log/real",
        )
    finally:
        subprocess.run(["docker", "rm", "-f", container], stdout=subprocess.DEVNULL, check=False)


class LocalMachine:
    """The machine with the browser. A fake browser records every URL."""

    def __init__(self, root: Path, remote: RemoteHost) -> None:
        self.remote = remote
        self.control_path = root / "cm"
        self.state = root / "state"
        self.browser_log = root / "browser.log"
        self._config = root / "ssh_config"
        self._processes: list[subprocess.Popen[bytes]] = []
        browser = root / "browser"
        write_executable(browser, f'printf "%s\\n" "$1" >> {self.browser_log}')
        local_command = (
            f"{sys.executable} {SCRIPT} start --control-path {self.control_path} --host remote"
            f" --opener {browser} --poll-interval {POLL_INTERVAL_SECONDS}"
        )
        options = [
            "Host remote",
            "HostName 127.0.0.1",
            f"Port {remote.port}",
            f"User {remote.user}",
            f"IdentityFile {root}/key",
            "IdentitiesOnly yes",
            "IdentityAgent none",
            "UserKnownHostsFile /dev/null",
            "StrictHostKeyChecking no",
            "LogLevel ERROR",
            "ControlMaster auto",
            f"ControlPath {self.control_path}",
            "PermitLocalCommand yes",
            f"LocalCommand {local_command}",
        ]
        self._config.write_text("\n".join(options) + "\n")

    def _build_ssh_command(self, *arguments: str) -> list[str]:
        return ["ssh", "-F", str(self._config), *arguments]

    def _start(self, *arguments: str) -> subprocess.Popen[bytes]:
        process = subprocess.Popen(
            self._build_ssh_command(*arguments),
            env={**os.environ, "XDG_STATE_HOME": str(self.state), "TERM": "xterm"},
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._processes.append(process)
        return process

    def read_serve_log(self) -> str:
        return "".join(path.read_text() for path in self.state.glob("ssh-browser/*.log"))

    def connect(self) -> subprocess.Popen[bytes]:
        """Open the shared connection and wait until serve accepts URLs."""
        # sshd of a fresh container needs a moment, so probe without LocalCommand.
        probe = self._build_ssh_command("-S", "none", "-o", "PermitLocalCommand=no", "remote", "true")
        wait_until(
            lambda: subprocess.run(probe, capture_output=True, check=False).returncode == 0,
            "sshd accepts connections",
        )
        for old_log in self.state.glob("ssh-browser/*.log"):
            old_log.unlink()
        master = self._start("-N", "remote")
        try:
            wait_until(lambda: "ready" in self.read_serve_log(), "serve is ready")
        except TimeoutError as error:
            raise TimeoutError(f"{error}; serve log: {self.read_serve_log()!r}") from error
        return master

    def disconnect(self) -> None:
        subprocess.run(self._build_ssh_command("-O", "exit", "remote"), capture_output=True, check=True)

    def crash(self, master: subprocess.Popen[bytes]) -> None:
        master.send_signal(signal.SIGKILL)
        master.wait()

    def run_on_remote(self, command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            self._build_ssh_command("remote", command),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def start_terminal(self, command: str) -> subprocess.Popen[bytes]:
        """Run COMMAND on the remote host with a terminal, and leave it running."""
        return self._start("-tt", "remote", command)

    def start_forward(self, port: int) -> subprocess.Popen[bytes]:
        """Occupy PORT with a second, independent SSH connection."""
        return self._start(
            "-S", "none", "-o", "PermitLocalCommand=no", "-N", "-L", f"127.0.0.1:{port}:localhost:9", "remote"
        )

    def start_on_remote(self, command: str) -> int:
        """Run COMMAND in the background of the remote host. Return its process ID."""
        completed = self.run_on_remote(f"{command} >/dev/null 2>&1 </dev/null & echo $!")
        return int(completed.stdout)

    def read_opened_urls(self) -> list[str]:
        return self.browser_log.read_text().splitlines() if self.browser_log.exists() else []

    def list_serve_processes(self) -> list[str]:
        listing = subprocess.check_output(["ps", "-axww", "-o", "command="], text=True)
        return [
            line for line in listing.splitlines()
            if " serve " in line and f"{self.control_path} " in line
        ]

    def close(self) -> None:
        subprocess.run(self._build_ssh_command("-O", "exit", "remote"), capture_output=True, check=False)
        for process in self._processes:
            process.kill()
            process.wait()
        wait_until(lambda: not self.list_serve_processes(), "serve exits")


@contextmanager
def create_local_machine(remote_kind: str) -> Iterator[LocalMachine]:
    # pytest's tmp_path exceeds the 104-byte limit of a macOS socket path.
    root = Path(tempfile.mkdtemp(prefix="sb", dir="/tmp")).resolve()
    remote_root = root / "remote"
    remote_root.mkdir()
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", root / "key"], check=True)
    shutil.copy(root / "key.pub", remote_root / "authorized_keys")
    run_remote = run_docker_remote if remote_kind == "docker" else run_loopback_remote
    try:
        with run_remote(remote_root) as remote:
            machine = LocalMachine(root, remote)
            try:
                yield machine
            finally:
                machine.close()
    finally:
        shutil.rmtree(root, ignore_errors=True)
