#!/usr/bin/env python3
"""Open URLs from an SSH session in the browser of the local machine.

The same script runs on both machines:

- On the local machine, LocalCommand of ssh runs `start`, which leaves `serve`
  in the background. `serve` connects a Unix socket on the remote host to itself
  through the shared SSH connection, and opens every URL that arrives. It also
  forwards the port of a localhost URL while a remote server listens on it.
- On the remote host, the `open` and `xdg-open` symlinks to this script send the
  URL to that socket. They run the real command whenever the URL cannot be sent.

Supports Python 3.10 or later, because the remote host may run an old
distribution.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import SplitResult, parse_qs, urlsplit


REMOTE_SOCKET = ".ssh/ssh-browser.sock"
MAX_MESSAGE_BYTES = 64 * 1024
# `serve` serves one client at a time, so a silent client must not block it.
CLIENT_TIMEOUT_SECONDS = 2.0
RESPONSE_TIMEOUT_SECONDS = 10.0
SSH_TIMEOUT_SECONDS = 15.0
MASTER_READY_TIMEOUT_SECONDS = 10.0
# xdg-open can stay in the foreground until the browser exits.
OPENER_GRACE_SECONDS = 1.0
HOME_MARKER = "SSH_BROWSER_HOME="
PORT_MARKER = "SSH_BROWSER_PORT="
PORT_PROBE_TIMEOUT_SECONDS = 0.5
# A dev server is briefly away while it restarts.
MISSED_CHECKS_BEFORE_CLOSE = 3
SERVER_START_TIMEOUT_SECONDS = 60.0

# Prints PORT_MARKER and a decimal or 0x-prefixed port for each TCP listener.
# Connecting to the port instead would use up a server that answers only one
# request, such as the callback server of an OAuth login.
LIST_PORTS_COMMAND = f"""
if [ -r /proc/net/tcp ]; then
  cat /proc/net/tcp /proc/net/tcp6 2>/dev/null |
    awk '$4 == "0A" {{ split($2, address, ":"); print "{PORT_MARKER}0x" address[2] }}'
else
  listing=$(/usr/sbin/lsof -nP -iTCP -sTCP:LISTEN -Fn)
  # lsof exits with 1 when nothing listens.
  [ $? -le 1 ] || exit 1
  printf "%s\\n" "$listing" | sed -n "s/^n.*:/{PORT_MARKER}/p"
fi
"""


class InvalidUrlError(ValueError):
    """The text is not an http or https URL."""


class InvalidRequestError(ValueError):
    """The message on the socket is not a request to open a web URL."""


class PortBusyError(RuntimeError):
    """Something on the local machine already listens on the port."""


class SshError(RuntimeError):
    """An ssh command on the shared connection failed."""


@dataclass(frozen=True)
class WebUrl:
    """An http or https URL without whitespace. Create it with parse_web_url."""

    text: str


@dataclass(frozen=True)
class Opened:
    """The local machine passed the URL to its browser."""


@dataclass(frozen=True)
class Rejected:
    """The local machine refused or failed to open the URL."""

    reason: str


Response = Opened | Rejected


@dataclass(frozen=True)
class Unreachable:
    """No `serve` process answers on the socket."""


@dataclass(frozen=True)
class WaitingForServer:
    """No check has seen a remote server on the forwarded port yet."""

    # A time.monotonic() value.
    since: float


@dataclass(frozen=True)
class ServerSeen:
    """A remote server listened on the forwarded port."""

    # Consecutive checks without a server. A successful check resets the count.
    missed_checks: int


@dataclass(frozen=True)
class Finished:
    """The forwarded port is no longer needed."""


ForwardState = WaitingForServer | ServerSeen


@dataclass(frozen=True)
class ServeOptions:
    """Options that `start` hands over to `serve`."""

    control_path: str
    host: str
    # Empty selects the default command of the platform.
    opener: str
    poll_interval_seconds: float


def parse_web_url(text: str) -> WebUrl:
    """Return TEXT as a WebUrl, or raise InvalidUrlError."""
    if re.search(r"[\s\x00-\x1f\x7f]", text):
        raise InvalidUrlError("the URL contains whitespace or control characters")
    try:
        parts = urlsplit(text)
        host = parts.hostname
        # Reading the port raises ValueError when it is out of range.
        _ = parts.port
    except ValueError as error:
        raise InvalidUrlError(str(error)) from error
    if parts.scheme not in ("http", "https") or not host:
        raise InvalidUrlError("only http and https URLs are supported")
    return WebUrl(text=text)


def is_localhost(parts: SplitResult) -> bool:
    return parts.scheme in ("http", "https") and parts.hostname in ("localhost", "127.0.0.1")


def find_redirect_port(parts: SplitResult) -> int | None:
    """Return the localhost port that an OAuth login redirects to, if any."""
    for redirect_uri in parse_qs(parts.query).get("redirect_uri", []):
        try:
            redirect = urlsplit(redirect_uri)
            # Some tools redirect to a bare http://localhost that no server
            # answers, and ask the user to copy the code from the address bar.
            if is_localhost(redirect) and redirect.port:
                return redirect.port
        except ValueError:
            continue
    return None


def find_remote_ports(url: WebUrl) -> tuple[int, ...]:
    """Return the ports of the remote host that the browser needs for URL."""
    parts = urlsplit(url.text)
    default_port = 443 if parts.scheme == "https" else 80
    own_port = (parts.port or default_port) if is_localhost(parts) else None
    candidates = [own_port, find_redirect_port(parts)]
    return tuple(dict.fromkeys(port for port in candidates if port is not None))


def parse_listening_ports(output: str) -> frozenset[int]:
    """Return the ports in the output of LIST_PORTS_COMMAND."""
    # The shell of the remote host can print its own text around the list.
    return frozenset(
        int(value, 0) for value in re.findall(rf"^{PORT_MARKER}(0x[0-9A-F]+|\d+)\s*$", output, re.M)
    )


def advance_forward(
    state: ForwardState, is_listening: bool, now: float
) -> ForwardState | Finished:
    """Return the state of a forwarded port after one check."""
    if is_listening:
        return ServerSeen(missed_checks=0)
    match state:
        case WaitingForServer(since=since):
            return Finished() if now - since >= SERVER_START_TIMEOUT_SECONDS else state
        case ServerSeen(missed_checks=missed_checks):
            if missed_checks + 1 >= MISSED_CHECKS_BEFORE_CLOSE:
                return Finished()
            return ServerSeen(missed_checks=missed_checks + 1)


def encode_open_request(url: WebUrl) -> bytes:
    """Return the line that asks `serve` to open URL."""
    return json.dumps({"url": url.text}).encode() + b"\n"


def parse_open_request(line: bytes) -> WebUrl:
    """Return the URL in LINE, or raise InvalidRequestError."""
    try:
        message = json.loads(line)
    except ValueError as error:
        raise InvalidRequestError("the request is not valid JSON") from error
    if not isinstance(message, dict) or not isinstance(message.get("url"), str):
        raise InvalidRequestError("the request has no url string")
    try:
        return parse_web_url(message["url"])
    except InvalidUrlError as error:
        raise InvalidRequestError(str(error)) from error


def encode_response(response: Response) -> bytes:
    """Return the line that tells the remote host what happened to its URL."""
    match response:
        case Opened():
            message = {"status": "opened"}
        case Rejected(reason=reason):
            message = {"status": "rejected", "reason": reason}
    return json.dumps(message).encode() + b"\n"


def parse_response(line: bytes) -> Response:
    """Return the response in LINE. An unknown answer counts as a rejection."""
    try:
        message = json.loads(line)
    except ValueError:
        return Rejected(reason="the local machine sent an invalid response")
    if isinstance(message, dict) and message.get("status") == "opened":
        return Opened()
    reason = message.get("reason") if isinstance(message, dict) else None
    return Rejected(reason=str(reason or "unknown reason"))


def parse_master_pid(check_output: str) -> int:
    """Return the process ID in the output of `ssh -O check`."""
    found = re.search(r"pid=(\d+)", check_output)
    if found is None:
        raise SshError(f"unexpected output of ssh -O check: {check_output!r}")
    return int(found.group(1))


def read_line(connection: socket.socket, timeout_seconds: float) -> bytes:
    """Read up to a newline or the end of the stream.

    Raises TimeoutError when the whole line takes longer than TIMEOUT_SECONDS,
    and InvalidRequestError when it exceeds MAX_MESSAGE_BYTES.
    """
    deadline = time.monotonic() + timeout_seconds
    received = b""
    while b"\n" not in received:
        connection.settimeout(max(deadline - time.monotonic(), 0.001))
        chunk = connection.recv(4096)
        if not chunk:
            break
        received += chunk
        if len(received) > MAX_MESSAGE_BYTES:
            raise InvalidRequestError("the request is too long")
    return received.partition(b"\n")[0]


# The remote side.


def is_ssh_session(env: Mapping[str, str]) -> bool:
    """Tell whether the user reaches this shell over SSH.

    A tmux pane keeps the environment of the moment it opened. tmux refreshes
    the session environment on every attach, so ask tmux first.
    """
    if env.get("TMUX"):
        try:
            answer = subprocess.run(
                ["tmux", "show-environment", "SSH_CONNECTION"],
                env=dict(env),
                capture_output=True,
                text=True,
                timeout=2,
            )
        except (OSError, subprocess.TimeoutExpired):
            return bool(env.get("SSH_CONNECTION"))
        if answer.returncode == 0:
            return answer.stdout.startswith("SSH_CONNECTION=")
    return bool(env.get("SSH_CONNECTION"))


def send_url(url: WebUrl, socket_path: Path) -> Response | Unreachable:
    """Ask the local machine to open URL, and wait for the answer."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(CLIENT_TIMEOUT_SECONDS)
        try:
            connection.connect(str(socket_path))
            connection.sendall(encode_open_request(url))
            line = read_line(connection, RESPONSE_TIMEOUT_SECONDS)
        except TimeoutError:
            return Rejected(reason="the local machine did not answer in time")
        except OSError:
            return Unreachable()
    # sshd accepts the connection even when `serve` is gone, then closes it.
    return parse_response(line) if line else Unreachable()


def is_this_script(path: str) -> bool:
    return os.path.realpath(path) == os.path.realpath(__file__)


def find_real_command(env: Mapping[str, str]) -> str | None:
    """Return the platform's own open command, skipping the shims."""
    name = "open" if sys.platform == "darwin" else "xdg-open"
    fallback_directories = ["/usr/bin"]
    for directory in [*env.get("PATH", "").split(os.pathsep), *fallback_directories]:
        candidate = shutil.which(name, path=directory) if directory else None
        if candidate is not None and not is_this_script(candidate):
            return candidate
    return None


def build_real_command_env(env: Mapping[str, str]) -> dict[str, str]:
    """Drop a BROWSER that names this script.

    xdg-open runs $BROWSER, so the two would call each other forever.
    """
    browser = env.get("BROWSER", "")
    if browser and is_this_script(shutil.which(browser, path=env.get("PATH")) or browser):
        return {name: value for name, value in env.items() if name != "BROWSER"}
    return dict(env)


def run_real_command(arguments: Sequence[str], env: Mapping[str, str]) -> int:
    """Replace this process with the real command. Return only on failure."""
    command = find_real_command(env)
    if command is None:
        print(f"ssh-browser: no browser command found for: {' '.join(arguments)}", file=sys.stderr)
        return 127
    os.execve(command, [command, *arguments], build_real_command_env(env))


def open_from_remote(arguments: Sequence[str], env: Mapping[str, str]) -> int:
    """Send a single web URL to the local machine. Return the exit code."""
    if len(arguments) != 1 or not is_ssh_session(env):
        return run_real_command(arguments, env)
    try:
        url = parse_web_url(arguments[0])
    except InvalidUrlError:
        return run_real_command(arguments, env)
    match send_url(url, Path.home() / REMOTE_SOCKET):
        case Opened():
            return 0
        case Unreachable():
            return run_real_command(arguments, env)
        case Rejected(reason=reason):
            print(f"ssh-browser: {reason}\n  URL: {url.text}", file=sys.stderr)
            return 1


# The local side.


class SharedConnection:
    """Runs commands over the SSH connection that owns a ControlPath."""

    def __init__(self, control_path: str, host: str) -> None:
        self._control_path = control_path
        self._host = host

    def _run_ssh(self, options: Sequence[str], command: Sequence[str] = ()) -> str:
        # ssh opens a new connection when the shared one is gone. The failing
        # ProxyCommand prevents that, and has no effect on the shared one.
        guards = ["BatchMode=yes", "ControlMaster=no", "PermitLocalCommand=no", "ProxyCommand=false"]
        arguments = ["ssh", "-S", self._control_path]
        for guard in guards:
            arguments += ["-o", guard]
        try:
            completed = subprocess.run(
                [*arguments, *options, "--", self._host, *command],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=SSH_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as error:
            raise SshError("ssh timed out") from error
        if completed.returncode != 0:
            raise SshError(completed.stderr.strip() or f"ssh exited with {completed.returncode}")
        return completed.stdout + completed.stderr

    def get_master_pid(self) -> int:
        """Return the process ID of the connection, or raise SshError."""
        return parse_master_pid(self._run_ssh(["-O", "check"]))

    def wait_for_master_pid(self) -> int:
        deadline = time.monotonic() + MASTER_READY_TIMEOUT_SECONDS
        while True:
            try:
                return self.get_master_pid()
            except SshError:
                if time.monotonic() > deadline:
                    raise
            time.sleep(0.1)

    def forward_socket(self, local_socket: Path) -> None:
        """Connect the socket on the remote host to LOCAL_SOCKET."""
        # sshd refuses to listen on a path that exists, and it leaves the
        # socket behind when a connection ends.
        prepare = (
            f'umask 077; mkdir -p "$HOME/.ssh"; rm -f "$HOME/{REMOTE_SOCKET}"; '
            f'echo "{HOME_MARKER}$HOME"'
        )
        output = self._run_ssh(["-T"], [prepare])
        homes = [
            line.removeprefix(HOME_MARKER)
            for line in output.splitlines()
            if line.startswith(HOME_MARKER)
        ]
        if not homes:
            raise SshError(f"cannot find the home directory of the remote host: {output!r}")
        self._run_ssh(["-O", "forward", "-R", f"{homes[-1]}/{REMOTE_SOCKET}:{local_socket}"])

    def forward_port(self, port: int) -> None:
        """Connect PORT on the local machine to the same port on the remote host."""
        self._run_ssh(["-O", "forward", "-L", f"127.0.0.1:{port}:localhost:{port}"])

    def cancel_port(self, port: int) -> None:
        self._run_ssh(["-O", "cancel", "-L", f"127.0.0.1:{port}:localhost:{port}"])

    def list_listening_ports(self) -> frozenset[int]:
        """Return the TCP ports that servers on the remote host listen on."""
        return parse_listening_ports(
            self._run_ssh(["-T"], [f"sh -c {shlex.quote(LIST_PORTS_COMMAND)}"])
        )


def is_local_port_busy(port: int) -> bool:
    # ssh binds only 127.0.0.1, so it does not notice a server on ::1. The
    # browser would then reach that server instead of the remote host.
    for address in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((address, port), PORT_PROBE_TIMEOUT_SECONDS):
                return True
        except OSError:
            continue
    return False


class PortForwarder:
    """Forwards ports to the remote host, and closes them after use."""

    def __init__(self, connection: SharedConnection) -> None:
        self._connection = connection
        self._states: dict[int, ForwardState] = {}

    def ensure_forwarded(self, port: int) -> None:
        """Forward PORT unless this object already does.

        Raises PortBusyError or SshError.
        """
        if port not in self._states:
            if is_local_port_busy(port):
                raise PortBusyError("already in use on the local machine")
            self._connection.forward_port(port)
        self._states[port] = WaitingForServer(since=time.monotonic())

    def close_unused_ports(self) -> None:
        """Check every forwarded port once. Call this at a regular interval."""
        if not self._states:
            return
        try:
            listening_ports = self._connection.list_listening_ports()
        except SshError as error:
            # An unknown result must not count as a missing server.
            print(f"cannot check the forwarded ports: {error}", flush=True)
            return
        for port, state in list(self._states.items()):
            next_state = advance_forward(state, port in listening_ports, time.monotonic())
            if isinstance(next_state, Finished):
                self._close(port)
            else:
                self._states[port] = next_state

    def _close(self, port: int) -> None:
        del self._states[port]
        try:
            self._connection.cancel_port(port)
        except SshError as error:
            print(f"cannot close port {port}: {error}", flush=True)


def open_in_browser(url: WebUrl, opener: str) -> Response:
    """Start the browser, and report a failure within OPENER_GRACE_SECONDS."""
    command = opener or find_real_command(os.environ)
    if command is None:
        return Rejected(reason="the local machine has no command to open a browser")
    try:
        process = subprocess.Popen(
            [command, url.text],
            env=build_real_command_env(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            # The browser must outlive `serve`.
            start_new_session=True,
        )
    except OSError as error:
        return Rejected(reason=f"cannot run {command}: {error.strerror}")
    try:
        exit_code = process.wait(timeout=OPENER_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        threading.Thread(target=process.wait, daemon=True).start()
        return Opened()
    return Opened() if exit_code == 0 else Rejected(reason=f"{command} exited with {exit_code}")


def open_on_local(url: WebUrl, forwarder: PortForwarder, opener: str) -> Response:
    """Forward the ports that URL needs, then start the browser."""
    for port in find_remote_ports(url):
        try:
            forwarder.ensure_forwarded(port)
        except (PortBusyError, SshError) as error:
            return Rejected(reason=f"cannot forward port {port}: {error}")
    return open_in_browser(url, opener)


def handle_client(connection: socket.socket, forwarder: PortForwarder, opener: str) -> None:
    """Answer one request. A broken client never raises."""
    try:
        try:
            url = parse_open_request(read_line(connection, CLIENT_TIMEOUT_SECONDS))
            response = open_on_local(url, forwarder, opener)
        except InvalidRequestError as error:
            response = Rejected(reason=str(error))
        connection.settimeout(CLIENT_TIMEOUT_SECONDS)
        connection.sendall(encode_response(response))
    except OSError as error:
        print(f"client failed: {error}", flush=True)


def is_same_master(connection: SharedConnection, master_pid: int) -> bool:
    # After a reconnect the same ControlPath belongs to a new master, which
    # has its own `serve`.
    try:
        return connection.get_master_pid() == master_pid
    except SshError:
        return False


def serve(options: ServeOptions) -> int:
    """Open URLs from the remote host until the SSH connection ends."""
    connection = SharedConnection(options.control_path, options.host)
    master_pid = connection.wait_for_master_pid()
    forwarder = PortForwarder(connection)
    socket_path = get_state_prefix(options.control_path).with_suffix(f".{os.getpid()}.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        try:
            listener.bind(str(socket_path))
            listener.listen()
            connection.forward_socket(socket_path)
            print(f"ready: {options.host}", flush=True)
            next_check_at = time.monotonic() + options.poll_interval_seconds
            while True:
                listener.settimeout(max(next_check_at - time.monotonic(), 0.001))
                try:
                    client, _ = listener.accept()
                except TimeoutError:
                    if not is_same_master(connection, master_pid):
                        return 0
                    forwarder.close_unused_ports()
                    next_check_at = time.monotonic() + options.poll_interval_seconds
                    continue
                with client:
                    handle_client(client, forwarder, options.opener)
        finally:
            socket_path.unlink(missing_ok=True)


def get_state_prefix(control_path: str) -> Path:
    """Return the path, without a suffix, of the files for one connection."""
    state_home = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    # A socket path is limited to 104 bytes on macOS, so shorten the name.
    name = hashlib.sha256(control_path.encode()).hexdigest()[:12]
    return Path(state_home) / "ssh-browser" / name


def start(options: ServeOptions) -> int:
    """Run `serve` in the background, because ssh waits for LocalCommand."""
    log_path = get_state_prefix(options.control_path).with_suffix(".log")
    log_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with log_path.open("w") as log:
        subprocess.Popen(
            [
                sys.executable,
                os.path.realpath(__file__),
                "serve",
                f"--control-path={options.control_path}",
                f"--host={options.host}",
                f"--opener={options.opener}",
                f"--poll-interval={options.poll_interval_seconds}",
            ],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    return 0


def exit_on_signal(signal_number: int, _frame: object) -> None:
    sys.exit(128 + signal_number)


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ssh-browser",
        description="Open URLs from an SSH session in the browser of the local machine.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, summary in (
        ("start", "run serve in the background (for LocalCommand of ssh)"),
        ("serve", "open URLs from the remote host until the SSH connection ends"),
    ):
        local_parser = subparsers.add_parser(name, help=summary)
        local_parser.add_argument("--control-path", required=True, help="ControlPath of the connection")
        local_parser.add_argument("--host", required=True, help="host name given to ssh")
        local_parser.add_argument("--opener", default="", help="command that opens a URL")
        local_parser.add_argument(
            "--poll-interval",
            type=float,
            default=5.0,
            help="seconds between checks of the connection and the ports (default: %(default)s)",
        )
    open_parser = subparsers.add_parser("open", help="open a URL on the local machine")
    open_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    return parser


def main() -> int:
    if Path(sys.argv[0]).name in ("open", "xdg-open"):
        return open_from_remote(sys.argv[1:], os.environ)
    parsed = build_argument_parser().parse_args()
    if parsed.command == "open":
        return open_from_remote(parsed.arguments, os.environ)
    options = ServeOptions(
        control_path=parsed.control_path,
        host=parsed.host,
        opener=parsed.opener,
        poll_interval_seconds=parsed.poll_interval,
    )
    if parsed.command == "start":
        return start(options)
    signal.signal(signal.SIGTERM, exit_on_signal)
    try:
        return serve(options)
    except (SshError, OSError) as error:
        print(f"ssh-browser: {error}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
