#!/usr/bin/env python3
"""Serve a rendered page and carry the reader's messages to Claude and back.

The page that render_walkthrough.py writes is static. Served by this script,
it also lets the reader type: a question about an idea or a line, or review
comments on lines. The pr-walkthrough skill runs three subcommands, and
review_server.py reuses the message files and the waiting loop:

    serve_walkthrough.py serve DIR --open
        Serve DIR/WALKTHROUGH.html on 127.0.0.1 and open it in the browser.
        Runs until the page has been closed for a while. --detach serves
        from a process of its own and returns once the page is up.

    serve_walkthrough.py wait DIR
        Block until the reader sends something, then print it as JSON and
        exit. Prints {"status": "closed"} once the server has stopped, or
        {"status": "gone"} and exits with status 2 when the server died
        without cleaning up.

    serve_walkthrough.py reply DIR --id m3 --file reply.md
        Attach a markdown reply to message m3. The page shows it within a few
        seconds.

A question is delivered as soon as it is sent. Review comments are held until
the reader clicks "Finish review", then delivered together. A question or
comment that has no reply yet is delivered again by the next `wait`, so a
batch Claude never handled is not lost.

`wait` prints one of:

    {"status": "messages", "review_finished": false, "messages": [
        {"id": "m3", "kind": "question", "text": "...", "path": "src/a.py",
         "line": 47, "step": 2, "point": "a", "finding": null}],
     "next_command": "uv run ... wait DIR", "next_step": "Reply to every ..."}
    {"status": "closed"}
    {"status": "gone", "message": "..."}

"path", "line", "step", "point" and "finding" say what the reader had
selected, and are null when nothing was; "point" is the id of an approach
point of a walkthrough, and "finding" the id of a review finding. A comment on
a deleted line carries "old_line" (its number at the base) instead of "line".
"next_command" is the command that listens again, and "next_step" says when
to run it. "review_finished" is true when the batch ends a review round; it
can be true with no messages, which means the reader approved the change.

Everything is kept as files in DIR, so the three subcommands share no process:
messages.jsonl (written by serve), replies/ (written by reply), delivered.json
(written by wait), server.json and server.log (present while serve runs), and
waiter.json (present while wait runs).
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, is_dataclass, replace
from enum import Enum
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FrameType
from typing import Literal, Union
from urllib.parse import urlsplit

from json_value import JsonValue, read_optional_integer, read_optional_text, require_object
from render_review import render_markdown_subset
from render_walkthrough import HTML_REPORT_NAME

MESSAGE_LOG_NAME = "messages.jsonl"
REPLY_DIRECTORY_NAME = "replies"
DELIVERED_NAME = "delivered.json"
SERVER_INFO_NAME = "server.json"
SERVER_LOG_NAME = "server.log"
WAITER_INFO_NAME = "waiter.json"

QUESTION_KIND = "question"
COMMENT_KIND = "comment"
FINISH_KIND = "finish"
# A retract record withdraws a comment the reader has not sent yet; its text
# holds the id of that comment.
RETRACT_KIND = "retract"
POSTABLE_KINDS = (QUESTION_KIND, COMMENT_KIND)
# review_server.py adds these. A draft request asks Claude to write the pull
# request review; a lessons request asks for lessons from the user's decisions;
# a published record says the user created the review on GitHub.
DRAFT_REQUEST_KIND = "draft_request"
LESSONS_REQUEST_KIND = "lessons_request"
PUBLISHED_KIND = "published"
# Claude gets these as soon as they arrive; comments wait for "Finish review".
IMMEDIATE_KINDS = (QUESTION_KIND, DRAFT_REQUEST_KIND, LESSONS_REQUEST_KIND, PUBLISHED_KIND)

LOOPBACK_ADDRESS = "127.0.0.1"
MAX_REQUEST_BYTES = 64 * 1024

# The open page polls every few seconds, so silence means the tab is gone.
# Browsers slow the timers of a background tab to about one per minute, hence
# a limit well above that.
DEFAULT_IDLE_TIMEOUT_SECONDS = 30 * 60
SERVE_TICK_SECONDS = 1.0
WAIT_POLL_SECONDS = 0.5
# Chrome opens speculative connections that may never send a request; a read
# timeout ends each of them instead of leaving a thread waiting forever.
REQUEST_READ_TIMEOUT_SECONDS = 5
# review_server.py reads the whole diff before it serves, which takes a while
# on a large range.
DETACH_READY_TIMEOUT_SECONDS = 60
DETACH_POLL_SECONDS = 0.1
DETACH_FLAG = "--detach"
# `wait` exits with this status when server.json names a process that is gone.
SERVER_GONE_EXIT_STATUS = 2


class ListenerState(str, Enum):
    """What the page tells the reader about Claude.

    The str base makes json.dumps write the plain value, which the page
    compares against; enum.StrEnum would need Python 3.11.
    """

    # A `wait` runs, so whatever the reader sends reaches Claude at once.
    LISTENING = "listening"
    # Claude owes a reply to something a `wait` handed it.
    BUSY = "busy"
    # Nothing listens; whatever the reader sends waits for the next `wait`.
    AWAY = "away"


@dataclass(frozen=True)
class Message:
    """One thing the reader sent from the page.

    kind is "question", "comment", "finish" or "retract". A retract record
    withdraws a pending comment, and its text holds that comment's id.
    path, line, step and point describe what the reader had selected; line
    is a line number at the head revision, point is the id of an approach
    point, and finding is the id of a review finding. old_line is set instead
    of line when the reader selected a line the range deleted, and numbers
    that line at the base revision.
    """

    id: str
    kind: str
    text: str
    path: str | None
    line: int | None
    step: int | None
    created_at: str
    point: str | None = None
    old_line: int | None = None
    finding: str | None = None


@dataclass(frozen=True)
class PostedMessage:
    """A question or comment as the page posted it, before it gets an id."""

    kind: str
    text: str
    path: str | None = None
    line: int | None = None
    step: int | None = None
    point: str | None = None
    old_line: int | None = None
    finding: str | None = None


@dataclass(frozen=True)
class ThreadEntry:
    """One message as the page shows it, with Claude's reply rendered to HTML.

    pending marks a comment whose review round the reader has not finished.
    reply_html is None until Claude replies.
    """

    id: str
    kind: str
    text: str
    path: str | None
    line: int | None
    step: int | None
    created_at: str
    point: str | None
    old_line: int | None
    finding: str | None
    reply_html: str | None
    pending: bool


@dataclass(frozen=True)
class Thread:
    """What the page polls: the messages, and a token of the rendered page.

    page_version changes whenever the page is rendered again, so an open page
    can tell that it is stale.
    """

    messages: tuple[ThreadEntry, ...]
    page_version: str


@dataclass(frozen=True)
class MessagesArrived:
    """`wait` hands Claude these messages; review_finished ends a review round."""

    review_finished: bool
    messages: tuple[Message, ...]
    status: Literal["messages"] = "messages"
    # The command line `wait` prints, so the result itself tells Claude to
    # listen again; the page stays silent until it does.
    next_command: str | None = None
    next_step: str | None = None


@dataclass(frozen=True)
class ServerClosed:
    """`wait` found the server stopped cleanly."""

    status: Literal["closed"] = "closed"


@dataclass(frozen=True)
class ServerGone:
    """`wait` found server.json naming a process that is no longer running."""

    message: str
    status: Literal["gone"] = "gone"


WaitResult = Union[MessagesArrived, ServerClosed, ServerGone]


@dataclass(frozen=True)
class Deliverable:
    """What `wait` should hand to Claude now.

    consumed_ids also names the finish markers behind the batch, which are
    delivered through is_review_finished and not as messages.
    """

    messages: tuple[Message, ...]
    is_review_finished: bool
    consumed_ids: tuple[str, ...]


def read_messages(directory: Path) -> list[Message]:
    """Return every message sent so far, oldest first.

    A last row without its newline is still being written by serve, so the
    next read picks it up. Raises ValueError for a malformed complete row.
    """
    log_path = directory / MESSAGE_LOG_NAME
    if not log_path.exists():
        return []
    complete_rows = log_path.read_text(encoding="utf-8").split("\n")[:-1]
    return [Message(**json.loads(row)) for row in complete_rows if row.strip()]


def append_message(
    directory: Path,
    kind: str,
    text: str,
    path: str | None = None,
    line: int | None = None,
    step: int | None = None,
    point: str | None = None,
    old_line: int | None = None,
    finding: str | None = None,
) -> Message:
    """Store a message and return it with the id it was given.

    Only the serving process may call this, and only while it holds the
    server's state_lock: ids come from the message count, which two writers
    would both read as the same number.
    """
    message = Message(
        id=f"m{len(read_messages(directory)) + 1}",
        kind=kind,
        text=text,
        path=path,
        line=line,
        step=step,
        created_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        point=point,
        old_line=old_line,
        finding=finding,
    )
    row = (json.dumps(asdict(message), ensure_ascii=False) + "\n").encode("utf-8")
    with (directory / MESSAGE_LOG_NAME).open("ab") as log_file:
        log_file.write(row)
    return message


def append_posted_message(directory: Path, posted: PostedMessage) -> Message:
    """Store what the page posted; the same lock rule as append_message applies."""
    return append_message(
        directory, kind=posted.kind, text=posted.text, path=posted.path, line=posted.line,
        step=posted.step, point=posted.point, old_line=posted.old_line, finding=posted.finding,
    )


def read_delivered_ids(directory: Path) -> set[str]:
    """Return the ids `wait` has already handed over."""
    delivered_path = directory / DELIVERED_NAME
    if not delivered_path.exists():
        return set()
    return set(json.loads(delivered_path.read_text(encoding="utf-8")))


def list_retracted_ids(messages: Sequence[Message]) -> set[str]:
    """Return the ids of the comments the reader withdrew before sending them."""
    return {message.text for message in messages if message.kind == RETRACT_KIND}


def list_finished_ids(messages: Sequence[Message]) -> set[str]:
    """Return the ids of the comments that a later "Finish review" released."""
    finished: set[str] = set()
    open_comment_ids: list[str] = []
    retracted = list_retracted_ids(messages)
    for message in messages:
        if message.kind == COMMENT_KIND and message.id not in retracted:
            open_comment_ids.append(message.id)
        elif message.kind == FINISH_KIND:
            finished.update(open_comment_ids)
            open_comment_ids.clear()
    return finished


def is_awaiting_claude(message: Message, directory: Path, delivered_ids: set[str]) -> bool:
    """Return whether Claude still owes the message something.

    A question or comment stays owed until it has a reply, so a batch that
    Claude never handled, for example because the turn was interrupted, comes
    again from the next `wait`. Other kinds are owed until delivered once.
    """
    if message.kind in POSTABLE_KINDS:
        return not build_reply_path(directory, message.id).exists()
    return message.id not in delivered_ids


def select_deliverable(directory: Path, handed_ids: frozenset[str] = frozenset()) -> Deliverable:
    """Return the messages that are ready for Claude and still awaiting Claude.

    handed_ids names the messages this `wait` process already printed, so a
    following `wait` does not print an unanswered message twice.
    """
    messages = read_messages(directory)
    delivered_ids = read_delivered_ids(directory)
    finished_ids = list_finished_ids(messages)
    ready = tuple(
        message
        for message in messages
        if message.id not in handed_ids
        and (message.kind in IMMEDIATE_KINDS or message.id in finished_ids)
        and is_awaiting_claude(message, directory, delivered_ids)
    )
    new_finish_ids = tuple(
        message.id
        for message in messages
        if message.kind == FINISH_KIND and message.id not in delivered_ids
    )
    return Deliverable(
        messages=ready,
        is_review_finished=bool(new_finish_ids),
        consumed_ids=(*(message.id for message in ready), *new_finish_ids),
    )


def mark_delivered(directory: Path, deliverable: Deliverable) -> None:
    """Record a batch as handed over, so the next `wait` skips it."""
    delivered_ids = read_delivered_ids(directory) | set(deliverable.consumed_ids)
    (directory / DELIVERED_NAME).write_text(json.dumps(sorted(delivered_ids)), encoding="utf-8")


def build_reply_path(directory: Path, message_id: str) -> Path:
    """Return where the reply to one message is stored."""
    return directory / REPLY_DIRECTORY_NAME / f"{message_id}.md"


def retract_comment(directory: Path, message_id: str) -> Message:
    """Withdraw a comment that no finished review has sent; return the retract record.

    Raises ValueError for an id that names no comment, or a comment already sent.
    """
    messages = read_messages(directory)
    target = next((message for message in messages if message.id == message_id), None)
    if target is None or target.kind != COMMENT_KIND or message_id in list_retracted_ids(messages):
        raise ValueError(f"{message_id!r} names no pending comment")
    if message_id in list_finished_ids(messages):
        raise ValueError(f"comment {message_id!r} was already sent to Claude")
    return append_message(directory, kind=RETRACT_KIND, text=message_id)


def write_reply(directory: Path, message_id: str, text: str) -> None:
    """Store the markdown reply to a message; raise ValueError for an unknown id."""
    known_ids = {message.id for message in read_messages(directory) if message.kind in POSTABLE_KINDS}
    if message_id not in known_ids:
        raise ValueError(f"no question or comment has the id {message_id!r}")
    reply_path = build_reply_path(directory, message_id)
    reply_path.parent.mkdir(exist_ok=True)
    reply_path.write_text(text, encoding="utf-8")


def build_thread_entry(message: Message, reply_html: str | None, is_pending: bool) -> ThreadEntry:
    """Return the message with its reply and state, as the page shows it."""
    return ThreadEntry(
        id=message.id, kind=message.kind, text=message.text, path=message.path, line=message.line,
        step=message.step, created_at=message.created_at, point=message.point,
        old_line=message.old_line, finding=message.finding, reply_html=reply_html, pending=is_pending,
    )


def build_thread(directory: Path) -> Thread:
    """Return what the page shows: each question and comment, its reply, and its state."""
    messages = read_messages(directory)
    finished_ids = list_finished_ids(messages)
    retracted = list_retracted_ids(messages)
    entries: list[ThreadEntry] = []
    for message in messages:
        if message.kind not in POSTABLE_KINDS or message.id in retracted:
            continue
        reply_path = build_reply_path(directory, message.id)
        reply_html = (
            render_markdown_subset(reply_path.read_text(encoding="utf-8"))
            if reply_path.exists()
            else None
        )
        is_pending = message.kind == COMMENT_KIND and message.id not in finished_ids
        entries.append(build_thread_entry(message, reply_html, is_pending))
    page_path = directory / HTML_REPORT_NAME
    page_version = str(page_path.stat().st_mtime_ns) if page_path.exists() else ""
    return Thread(messages=tuple(entries), page_version=page_version)


def parse_posted_message(
    payload: JsonValue, allowed_kinds: Sequence[str] = POSTABLE_KINDS
) -> PostedMessage:
    """Return the posted message; raise ValueError when a field is malformed."""
    fields = require_object(payload, "the body")
    kind, text = fields.get("kind"), fields.get("text")
    if not isinstance(kind, str) or kind not in allowed_kinds:
        raise ValueError(f'"kind" must be one of {", ".join(allowed_kinds)}')
    if not isinstance(text, str) or not text.strip():
        raise ValueError('"text" must be a non-empty string')
    return PostedMessage(
        kind=kind,
        text=text.strip(),
        path=read_optional_text(fields, "path"),
        line=read_optional_integer(fields, "line"),
        step=read_optional_integer(fields, "step"),
        point=read_optional_text(fields, "point"),
        old_line=read_optional_integer(fields, "old_line"),
        finding=read_optional_text(fields, "finding"),
    )


def send_body(handler: BaseHTTPRequestHandler, status: HTTPStatus, body: bytes, content_type: str) -> None:
    """Answer the request with body, which the browser must never cache."""
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def send_json(handler: BaseHTTPRequestHandler, status: HTTPStatus, payload: object) -> None:
    """Answer the request with payload as JSON; a dataclass goes out as its fields."""
    if is_dataclass(payload) and not isinstance(payload, type):
        payload = asdict(payload)
    send_body(handler, status, json.dumps(payload).encode("utf-8"), "application/json")


def list_own_hosts(handler: BaseHTTPRequestHandler) -> tuple[str, ...]:
    """Return the Host values that name the server answering this request."""
    address = handler.server.server_address
    # A loopback TCP server always has a (host, port) address; only a Unix
    # socket server would have a path here.
    if not isinstance(address, tuple):
        raise ValueError(f"the server has no TCP address: {address!r}")
    port = address[1]
    return (f"{LOOPBACK_ADDRESS}:{port}", f"localhost:{port}")


def is_own_host(handler: BaseHTTPRequestHandler) -> bool:
    """Return whether the request names this server, not a rebound DNS name."""
    return handler.headers.get("Host") in list_own_hosts(handler)


def is_own_origin(handler: BaseHTTPRequestHandler) -> bool:
    """Return whether a browser sent the request from this server's own page."""
    origin = handler.headers.get("Origin")
    return origin is None or origin in tuple(f"http://{host}" for host in list_own_hosts(handler))


def describe_post_refusal(handler: BaseHTTPRequestHandler) -> tuple[HTTPStatus, str] | None:
    """Return why a POST must be refused, or None when it may proceed."""
    if not is_own_host(handler) or not is_own_origin(handler):
        return HTTPStatus.FORBIDDEN, "request from another origin"
    # A cross-origin page can post text/plain without a preflight; requiring
    # JSON makes the browser ask first, and this server never says yes.
    if handler.headers.get_content_type() != "application/json":
        return HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "send application/json"
    return None


def read_json_body(handler: BaseHTTPRequestHandler) -> JsonValue:
    """Return the request body as JSON; raise ValueError when it is not."""
    length = int(handler.headers.get("Content-Length") or 0)
    if length > MAX_REQUEST_BYTES:
        raise ValueError("the body is too large")
    try:
        return json.loads(handler.rfile.read(length).decode("utf-8") or "null")
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"the body is not JSON: {error}") from error


def answer_safely(handler: BaseHTTPRequestHandler, answer: Callable[[], None]) -> None:
    """Run one handler; turn a failure of the server's own files into a 500.

    The page reads a dropped connection as a stopped server and turns its
    typing features off; a 500 with an error body keeps them on.
    """
    try:
        answer()
    except (OSError, ValueError) as error:
        traceback.print_exc(file=sys.stderr)
        try:
            send_json(handler, HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"server error: {error}"})
        except OSError:
            # The client is gone, so nobody is left to tell.
            pass


class WalkthroughRequestHandler(BaseHTTPRequestHandler):
    """Serve the page and its message endpoints for one walkthrough directory."""

    directory: Path
    timeout = REQUEST_READ_TIMEOUT_SECONDS

    def log_message(self, format: str, *args: object) -> None:
        """Stay silent: the page polls every few seconds."""

    def send_body(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
        send_body(self, status, body, content_type)

    def send_json(self, status: HTTPStatus, payload: object) -> None:
        send_json(self, status, payload)

    def read_route(self) -> str:
        """Return the request path without its query string."""
        return urlsplit(self.path).path

    def do_GET(self) -> None:
        self.server.note_request()  # type: ignore[attr-defined]
        answer_safely(self, self.answer_get)

    def do_POST(self) -> None:
        self.server.note_request()  # type: ignore[attr-defined]
        answer_safely(self, self.answer_post)

    def answer_get(self) -> None:
        """Answer a GET request."""
        if not is_own_host(self):
            self.send_json(HTTPStatus.FORBIDDEN, {"error": "unexpected Host header"})
        elif self.read_route() in ("/", f"/{HTML_REPORT_NAME}"):
            page = (self.directory / HTML_REPORT_NAME).read_bytes()
            self.send_body(HTTPStatus.OK, page, "text/html; charset=utf-8")
        elif self.read_route() == "/favicon.ico":
            # The page declares an empty inline icon; this answers browsers that
            # ask anyway.
            self.send_body(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
        elif self.read_route() == "/thread":
            with self.server.state_lock:  # type: ignore[attr-defined]
                thread = build_thread(self.directory)
            self.send_json(HTTPStatus.OK, thread)
        else:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def answer_post(self) -> None:
        """Answer a POST request; a malformed request gets a 400."""
        refusal = describe_post_refusal(self)
        if refusal is not None:
            self.send_json(refusal[0], {"error": refusal[1]})
            return
        if self.read_route() not in ("/messages", "/finish", "/retract"):
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        try:
            payload = read_json_body(self)
            # Message ids come from the message count, so one writer at a time.
            with self.server.state_lock:  # type: ignore[attr-defined]
                message = self.store_posted(payload)
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        self.send_json(HTTPStatus.OK, {"id": message.id})

    def store_posted(self, payload: JsonValue) -> Message:
        """Store what a POST to a known route carries; raise ValueError if malformed."""
        if self.read_route() == "/messages":
            return append_posted_message(self.directory, parse_posted_message(payload))
        if self.read_route() == "/finish":
            return append_message(self.directory, kind=FINISH_KIND, text="")
        target = payload.get("id") if isinstance(payload, dict) else None
        if not isinstance(target, str):
            raise ValueError('"id" must name a comment')
        return retract_comment(self.directory, target)


class WalkthroughServer(ThreadingHTTPServer):
    """An HTTP server that remembers when the page last called.

    Each connection gets its own daemon thread; state_lock serializes every
    read and write of the message files.
    """

    daemon_threads = True
    last_request_time: float = 0.0

    def __init__(self, address: tuple[str, int], handler_class: type[BaseHTTPRequestHandler]) -> None:
        super().__init__(address, handler_class)
        self.state_lock = threading.Lock()

    def note_request(self) -> None:
        self.last_request_time = time.monotonic()


def create_server(directory: Path, port: int) -> WalkthroughServer:
    """Return a server for the directory, bound to the loopback address only.

    port 0 lets the operating system pick a free one.
    """
    # The handler class is the only place HTTPServer lets per-server state live.
    handler = type("BoundHandler", (WalkthroughRequestHandler,), {"directory": directory})
    server = WalkthroughServer((LOOPBACK_ADDRESS, port), handler)
    server.note_request()
    return server


def stop_on_signal(signal_number: int, frame: FrameType | None) -> None:
    """Turn a termination signal into KeyboardInterrupt."""
    raise KeyboardInterrupt


def serve(directory: Path, port: int, idle_timeout: float, should_open_browser: bool) -> int:
    """Serve the page until it has been closed for idle_timeout seconds."""
    if not (directory / HTML_REPORT_NAME).is_file():
        raise ValueError(f"{directory / HTML_REPORT_NAME} does not exist; render it first")
    return run_until_idle(create_server(directory, port), directory, idle_timeout, should_open_browser)


def run_until_idle(
    server: WalkthroughServer, directory: Path, idle_timeout: float, should_open_browser: bool
) -> int:
    """Answer requests until none came for idle_timeout seconds; return the exit status.

    server.json in directory names the serving process while the loop runs,
    which is how `wait` tells a live server from a dead one.
    """
    url = f"http://{LOOPBACK_ADDRESS}:{server.server_address[1]}/"
    info_path = directory / SERVER_INFO_NAME
    print(f"serving {url}", flush=True)
    info_path.write_text(json.dumps({"url": url, "pid": os.getpid()}), encoding="utf-8")
    if should_open_browser and not webbrowser.open(url):
        print(f"NOTE: no browser could be started; open {url} by hand", flush=True)
    server.timeout = SERVE_TICK_SECONDS
    # SIGTERM takes the same exit as Ctrl+C, so the finally block below
    # removes server.json and `wait` does not wait for a dead server.
    signal.signal(signal.SIGTERM, stop_on_signal)
    try:
        while time.monotonic() - server.last_request_time < idle_timeout:
            server.handle_request()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        info_path.unlink()
    print("the page has been closed; stopped serving")
    return 0


def is_recorded_process_alive(info_path: Path) -> bool:
    """Return whether the process whose pid info_path records is still alive."""
    try:
        process_id = json.loads(info_path.read_text(encoding="utf-8"))["pid"]
        # Signal 0 delivers nothing; the call only checks that the process exists.
        os.kill(process_id, 0)
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def is_server_running(directory: Path) -> bool:
    """Return whether the serve process that wrote server.json is still alive."""
    return is_recorded_process_alive(directory / SERVER_INFO_NAME)


@contextmanager
def register_waiter(directory: Path) -> Iterator[None]:
    """Record this process as the `wait` that listens for directory while the block runs."""
    info_path = directory / WAITER_INFO_NAME
    info_path.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    try:
        yield
    finally:
        info_path.unlink(missing_ok=True)


def read_listener_state(directory: Path) -> ListenerState:
    """Return whether Claude listens, works on what it was handed, or is away."""
    if is_recorded_process_alive(directory / WAITER_INFO_NAME):
        return ListenerState.LISTENING
    delivered_ids = read_delivered_ids(directory)
    is_reply_owed = any(
        message.kind in POSTABLE_KINDS
        and message.id in delivered_ids
        and not build_reply_path(directory, message.id).exists()
        for message in read_messages(directory)
    )
    return ListenerState.BUSY if is_reply_owed else ListenerState.AWAY


def build_wait_command(script: Path, directory: Path) -> str:
    """Return the shell command that runs `wait` of script on directory.

    script lives in the scripts directory of its skill, whose parent is the
    uv project the command runs in.
    """
    return shlex.join(["uv", "run", "--project", str(script.parent.parent), str(script), "wait", str(directory)])


def read_running_url(directory: Path) -> str | None:
    """Return the URL of the live server of directory, or None when none runs."""
    if not is_server_running(directory):
        return None
    url = json.loads((directory / SERVER_INFO_NAME).read_text(encoding="utf-8")).get("url")
    return url if isinstance(url, str) else None


def start_detached(directory: Path, script: Path, serve_arguments: Sequence[str]) -> int:
    """Start `serve` in a session of its own, report its URL, and return the exit status.

    The server outlives the command, so a shell or agent that kills its
    background tasks after a time limit cannot stop the page. A server that
    already serves directory is reused.
    """
    running_url = read_running_url(directory)
    if running_url is not None:
        print(f"serving {running_url} (already running)")
        return 0
    directory.mkdir(parents=True, exist_ok=True)
    (directory / SERVER_INFO_NAME).unlink(missing_ok=True)
    log_path = directory / SERVER_LOG_NAME
    with log_path.open("wb") as log_file:
        process = subprocess.Popen(
            [sys.executable, str(script), *serve_arguments],
            stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT, start_new_session=True,
        )
    deadline = time.monotonic() + DETACH_READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline and process.poll() is None:
        if read_running_url(directory) is not None:
            # The server prints its URL and any NOTE before it writes server.json.
            print(log_path.read_text(encoding="utf-8").strip())
            return 0
        time.sleep(DETACH_POLL_SECONDS)
    print(log_path.read_text(encoding="utf-8").strip(), file=sys.stderr)
    print(f"error: the server did not start; see {log_path}", file=sys.stderr)
    return 1


def remove_detach_flag(argv: Sequence[str]) -> list[str]:
    """Return the command line the detached server runs: the same, without --detach."""
    return [argument for argument in argv if argument != DETACH_FLAG]


def wait_for_messages(
    directory: Path,
    sleep: Callable[[float], None] = time.sleep,
    handed_ids: frozenset[str] = frozenset(),
) -> WaitResult:
    """Block until the reader sends something or the server stops; return the result.

    A question or comment that has no reply yet is returned again, unless
    handed_ids names it.
    """
    with register_waiter(directory):
        while True:
            deliverable = select_deliverable(directory, handed_ids)
            if deliverable.consumed_ids:
                mark_delivered(directory, deliverable)
                return MessagesArrived(review_finished=deliverable.is_review_finished, messages=deliverable.messages)
            if not (directory / SERVER_INFO_NAME).exists():
                return ServerClosed()
            if not is_server_running(directory):
                return ServerGone(
                    message=f"the server that wrote {SERVER_INFO_NAME} is no longer running; serve the page again",
                )
            sleep(WAIT_POLL_SECONDS)


NEXT_STEP = (
    "Reply to every question and comment, then run next_command again in the background "
    "with timeout 86400000. Until you do, nothing the user sends from the page reaches you."
)


def attach_next_command(result: WaitResult, script: Path, directory: Path) -> WaitResult:
    """Return result with the command that listens again, when messages arrived."""
    if not isinstance(result, MessagesArrived):
        return result
    return replace(result, next_command=build_wait_command(script, directory.resolve()), next_step=NEXT_STEP)


def run_wait(directory: Path, script: Path) -> int:
    """Run `wait` of script on directory, print the result, and return the exit status."""
    return print_wait_result(attach_next_command(wait_for_messages(directory), script, directory))


def print_wait_result(result: WaitResult) -> int:
    """Print what `wait` found as JSON and return the exit status of the command."""
    print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    return SERVER_GONE_EXIT_STATUS if isinstance(result, ServerGone) else 0


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    serve_parser = subparsers.add_parser("serve", help="serve the page")
    serve_parser.add_argument("directory", help=f"directory holding {HTML_REPORT_NAME}")
    serve_parser.add_argument("--port", type=int, default=0, help="port (default: any free one)")
    serve_parser.add_argument(
        "--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT_SECONDS,
        help="seconds without a request before stopping (default: %(default)s)",
    )
    serve_parser.add_argument("--open", action="store_true", help="open the page in the browser")
    serve_parser.add_argument(
        DETACH_FLAG, action="store_true", help="serve from a process of its own and return once it serves",
    )
    wait_parser = subparsers.add_parser("wait", help="block until the reader sends something")
    wait_parser.add_argument("directory", help="directory the page is served from")
    reply_parser = subparsers.add_parser("reply", help="reply to a question or comment")
    reply_parser.add_argument("directory", help="directory the page is served from")
    reply_parser.add_argument("--id", required=True, help="id of the message, as wait printed it")
    reply_parser.add_argument("--file", required=True, help="markdown file holding the reply")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    directory = Path(args.directory)
    try:
        if args.command == "serve" and args.detach:
            command_line = sys.argv[1:] if argv is None else list(argv)
            return start_detached(directory, Path(__file__).resolve(), remove_detach_flag(command_line))
        if args.command == "serve":
            return serve(directory, args.port, args.idle_timeout, args.open)
        if args.command == "wait":
            return run_wait(directory, Path(__file__).resolve())
        write_reply(directory, args.id, Path(args.file).read_text(encoding="utf-8"))
        print(f"replied to {args.id}")
    except (ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
