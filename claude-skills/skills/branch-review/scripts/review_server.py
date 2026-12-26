#!/usr/bin/env python3
"""Serve a review session: the findings next to the diff, a conversation, and a draft.

The user reads Claude's findings beside the code they are about, comments on
a finding or on any line of the diff, and sends a round of comments to
Claude. Claude answers each comment and edits review.json. When the user is
satisfied, they ask Claude to write the pull request review as a draft, read
it on the page, and click "Create pending review on GitHub". The server, not
Claude, creates the review, and only as a pending review: nobody else sees it
until the user submits it on GitHub.

    review_server.py serve DIR --review review.json --base B --head H --open
        Serve the session on 127.0.0.1 until the page has been closed for a
        while. --detach serves from a process of its own and returns once
        the page is up. --pr names the pull request
        when the current branch does not have one.

    review_server.py wait DIR
        Block until the user sends something; print it as JSON. Comments
        arrive when the user finishes a round. A "draft_request" (write the
        draft now), a "lessons_request" (propose lessons from the user's
        decisions) and a "published" record (the pending review exists; its
        text is the URL) arrive at once.

    review_server.py reply DIR --id m3 --file reply.md
        Attach a markdown reply to comment m3.

    review_server.py check-draft DIR
        Check DIR/draft.json against the pull request diff, as the button
        will, without creating anything.

    review_server.py decisions DIR
        Print, as JSON, what the user decided about the findings: the ones
        they dropped, disputed, or asked for, with the conversation behind
        each. serve copies review.json into DIR when it first starts, so a
        dropped finding keeps its original text.

Claude writes the draft to DIR/draft.json in the shape post_review.py reads.
The page shows a draft that names an "event" as an error and offers no way
to publish it. The user can rewrite the summary and the comment bodies on the
page; the server saves the edit back to DIR/draft.json, keeping every anchor.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Optional, Union

from post_review import (
    DraftComment,
    DraftReview,
    PendingReview,
    check_draft_against_pull_request,
    create_pending_review,
    load_draft_review,
    parse_draft_review,
)
from list_commentable_lines import resolve_pull_request_target
from json_value import (
    JsonValue,
    read_object_list,
    read_optional_integer,
    read_optional_text,
    read_required_text,
    require_object,
)
from render_review import load_review, render_markdown_subset
from review_decisions import collect_decisions, snapshot_initial_review
from render_walkthrough import DiffLine, parse_unified_diff, read_changes, resolve_commit, run_git
from serve_walkthrough import (
    COMMENT_KIND,
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DETACH_FLAG,
    DRAFT_REQUEST_KIND,
    FINISH_KIND,
    LESSONS_REQUEST_KIND,
    ListenerState,
    LOOPBACK_ADDRESS,
    PUBLISHED_KIND,
    REQUEST_READ_TIMEOUT_SECONDS,
    ThreadEntry,
    WalkthroughServer,
    answer_safely,
    append_message,
    append_posted_message,
    build_wait_command,
    build_thread,
    describe_post_refusal,
    is_own_host,
    parse_posted_message,
    read_json_body,
    read_listener_state,
    remove_detach_flag,
    retract_comment,
    run_until_idle,
    run_wait,
    send_body,
    send_json,
    start_detached,
    write_reply,
)

__all__ = ["DRAFT_REQUEST_KIND", "LESSONS_REQUEST_KIND", "PUBLISHED_KIND"]

DRAFT_NAME = "draft.json"
PUBLISHED_NAME = "published.json"
SESSION_NAME = "session.json"
PAGE_TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "templates" / "review_session.html"
PAGE_KINDS = (COMMENT_KIND, DRAFT_REQUEST_KIND, LESSONS_REQUEST_KIND)
# Three lines around each change, as GitHub shows; a finding outside them is
# listed above its file instead.
DIFF_CONTEXT_LINES = 3


@dataclass(frozen=True)
class PullRequestTarget:
    """The pull request a pending review goes to."""

    repository: str
    number: int


@dataclass(frozen=True)
class SessionInfo:
    """What the session reviews; pull_request is None when the branch has none."""

    review_path: Path
    base: str
    head: str
    pull_request: PullRequestTarget | None


@dataclass(frozen=True)
class DiffFile:
    """One changed file and its diff lines; lines is empty for a binary file."""

    path: str
    status: str
    additions: int
    deletions: int
    is_binary: bool
    lines: tuple[DiffLine, ...]


@dataclass(frozen=True)
class PublishedReview:
    """The pending review this session created, and the draft it came from."""

    url: str
    comment_count: int
    draft_version: str


@dataclass(frozen=True)
class FindingView:
    """One finding as the page shows it; line numbers the head side of the diff."""

    id: str
    title: str
    category: str
    path: str | None
    line: int | None
    body_html: str


@dataclass(frozen=True)
class ReviewView:
    """The review as the page shows it."""

    title: str
    branch: str | None
    range: str | None
    overall_html: str
    findings: tuple[FindingView, ...]


@dataclass(frozen=True)
class ReviewLoadError:
    """review.json could not be read; the page shows why."""

    error: str


@dataclass(frozen=True)
class DraftCommentView:
    """One comment of the draft as the page shows it; body is the markdown the user edits."""

    path: str
    line: int
    body: str
    body_html: str


@dataclass(frozen=True)
class DraftView:
    """The draft as the page shows it; version names the file it came from."""

    version: str
    body: str
    body_html: str
    comments: tuple[DraftCommentView, ...]


@dataclass(frozen=True)
class DraftEdit:
    """The user's rewrite of the draft: one body per comment, in the draft's order."""

    body: str
    comment_bodies: tuple[str, ...]


@dataclass(frozen=True)
class SavedDraft:
    """The answer to a saved edit: the version the rewritten draft got."""

    version: str


@dataclass(frozen=True)
class DraftLoadError:
    """draft.json exists but cannot be used; the page shows why."""

    version: str
    error: str


@dataclass(frozen=True)
class SessionState:
    """Everything the page polls for: review, conversation, draft, and its fate."""

    review: Union[ReviewView, ReviewLoadError]
    messages: tuple[ThreadEntry, ...]
    draft: Union[DraftView, DraftLoadError, None]
    published: Optional[PublishedReview]
    pull_request: Optional[PullRequestTarget]
    listener: ListenerState
    resume_prompt: str


@dataclass(frozen=True)
class PostedId:
    """The answer to a POST that stored a record: the id the record got."""

    id: str


class PublishConflict(ValueError):
    """The draft cannot be published as asked: missing, changed, or already sent."""


Publisher = Callable[[DraftReview], PendingReview]


def read_diff_files(working_directory: Path, base: str, head: str) -> tuple[DiffFile, ...]:
    """Return every file base..head changed, with its hunks.

    Paths are relative to the repository root, as GitHub names them, from
    whichever directory of the checkout the server starts in.
    """
    # git prints root-relative paths but reads a pathspec relative to the
    # current directory, so every command runs from the root.
    repository = Path(run_git(working_directory, "rev-parse", "--show-toplevel").strip())
    base_commit, head_commit = resolve_commit(repository, base), resolve_commit(repository, head)
    files: list[DiffFile] = []
    for change in read_changes(repository, base_commit, head_commit):
        diff_text = "" if change.is_binary else run_git(
            repository, "diff", f"-U{DIFF_CONTEXT_LINES}", "--no-color", "--no-renames",
            "--no-ext-diff", base_commit, head_commit, "--", change.path,
        )
        files.append(DiffFile(
            path=change.path, status=change.status, additions=change.additions,
            deletions=change.deletions, is_binary=change.is_binary,
            lines=tuple(parse_unified_diff(diff_text)),
        ))
    return tuple(files)


def parse_finding_view(finding: JsonValue, category: str) -> FindingView:
    """Return one finding of review.json as the page shows it."""
    fields = require_object(finding, "a finding")
    return FindingView(
        id=read_required_text(fields, "id"),
        title=read_required_text(fields, "title"),
        category=category,
        path=read_optional_text(fields, "path"),
        line=read_optional_integer(fields, "line"),
        body_html=render_markdown_subset(read_required_text(fields, "body")),
    )


def build_review_view(review_path: Path) -> Union[ReviewView, ReviewLoadError]:
    """Return the review as the page shows it, or why it does not load."""
    try:
        review = require_object(load_review(review_path), "the review")
        findings = tuple(
            parse_finding_view(finding, read_required_text(category, "name"))
            for category in read_object_list(review, "categories")
            for finding in read_object_list(category, "findings")
        )
        return ReviewView(
            title=read_required_text(review, "title"),
            branch=read_optional_text(review, "branch"),
            range=read_optional_text(review, "range"),
            overall_html=render_markdown_subset(read_optional_text(review, "overall_comments") or ""),
            findings=findings,
        )
    except (OSError, ValueError) as error:
        return ReviewLoadError(error=f"{review_path}: {error}")


def read_draft_version(directory: Path) -> str:
    """Return a token that changes whenever Claude rewrites the draft, or "" without one."""
    draft_path = directory / DRAFT_NAME
    return str(draft_path.stat().st_mtime_ns) if draft_path.exists() else ""


def build_draft_view(directory: Path) -> Union[DraftView, DraftLoadError, None]:
    """Return the draft as the page shows it, or None before Claude writes one."""
    version = read_draft_version(directory)
    if not version:
        return None
    try:
        draft = load_draft_review(str(directory / DRAFT_NAME))
    except (OSError, ValueError) as error:
        return DraftLoadError(version=version, error=str(error))
    return DraftView(
        version=version,
        body=draft.body,
        body_html=render_markdown_subset(draft.body),
        comments=tuple(
            DraftCommentView(
                path=comment.path, line=comment.line, body=comment.body,
                body_html=render_markdown_subset(comment.body),
            )
            for comment in draft.comments
        ),
    )


def read_published(directory: Path) -> PublishedReview | None:
    """Return the pending review this session created, if any."""
    published_path = directory / PUBLISHED_NAME
    if not published_path.exists():
        return None
    fields = require_object(json.loads(published_path.read_text(encoding="utf-8")), PUBLISHED_NAME)
    comment_count = read_optional_integer(fields, "comment_count")
    if comment_count is None:
        raise ValueError(f'{PUBLISHED_NAME}: "comment_count" must be an integer')
    return PublishedReview(
        url=read_required_text(fields, "url"),
        comment_count=comment_count,
        draft_version=read_required_text(fields, "draft_version"),
    )


def build_resume_prompt(directory: Path) -> str:
    """Return what the user pastes into the chat when Claude stopped listening."""
    command = build_wait_command(Path(__file__).resolve(), directory.resolve())
    return (
        "Comments are waiting on the branch-review page. Run this command in the background "
        "with timeout 86400000, then handle what it prints as Step 5 of the branch-review skill says:\n\n"
        + command
    )


def build_state(directory: Path, session: SessionInfo) -> SessionState:
    """Return everything the page polls for: review, conversation, draft and its fate."""
    return SessionState(
        review=build_review_view(session.review_path),
        messages=build_thread(directory).messages,
        draft=build_draft_view(directory),
        published=read_published(directory),
        pull_request=session.pull_request,
        listener=read_listener_state(directory),
        resume_prompt=build_resume_prompt(directory),
    )


def require_current_draft(directory: Path, draft_version: str) -> None:
    """Raise PublishConflict unless the page acts on the draft as it stands, before any review."""
    if read_published(directory) is not None:
        raise PublishConflict("this session already created its pending review")
    current_version = read_draft_version(directory)
    if not current_version:
        raise PublishConflict("there is no draft yet; ask Claude to write one")
    if draft_version != current_version:
        raise PublishConflict("the draft changed since the page showed it; read it again")


def parse_draft_edit(payload: JsonValue) -> tuple[str, DraftEdit]:
    """Return the draft version the edit starts from, and the edit; raise ValueError."""
    fields = require_object(payload, "the body")
    comment_bodies = fields.get("comments")
    if not isinstance(comment_bodies, list) or not all(isinstance(body, str) for body in comment_bodies):
        raise ValueError('"comments" must be a list of strings')
    edit = DraftEdit(
        body=read_required_text(fields, "body"),
        comment_bodies=tuple(body for body in comment_bodies if isinstance(body, str)),
    )
    return read_required_text(fields, "draft_version"), edit


def save_draft_edit(directory: Path, draft_version: str, edit: DraftEdit) -> SavedDraft:
    """Rewrite draft.json with the user's text, keeping every comment's anchor.

    Raises PublishConflict when there is no draft, the draft changed since the
    page showed it, or the pending review already exists; ValueError when the
    edit names a different number of comments or leaves one empty.
    """
    require_current_draft(directory, draft_version)
    draft_path = directory / DRAFT_NAME
    current = load_draft_review(str(draft_path))
    if len(edit.comment_bodies) != len(current.comments):
        raise ValueError(f"the draft has {len(current.comments)} comment(s), the edit {len(edit.comment_bodies)}")
    edited = DraftReview(
        body=edit.body,
        comments=tuple(
            DraftComment(path=comment.path, line=comment.line, body=body)
            for comment, body in zip(current.comments, edit.comment_bodies)
        ),
    )
    # Parsing the payload checks the edit as load_draft_review will read it back.
    payload = json.loads(json.dumps(asdict(edited)))
    parse_draft_review(payload)
    draft_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return SavedDraft(version=read_draft_version(directory))


def publish_draft(directory: Path, draft_version: str, publisher: Publisher | None) -> PublishedReview:
    """Create the draft as a pending review, once, and only the version the user read.

    Raises PublishConflict when there is no draft, the draft changed since the
    page showed it, or the session already published; ValueError when there
    is no pull request or the draft is malformed; whatever the publisher
    raises when GitHub refuses.
    """
    require_current_draft(directory, draft_version)
    if publisher is None:
        raise ValueError("this branch has no pull request to review")
    pending = publisher(load_draft_review(str(directory / DRAFT_NAME)))
    published = PublishedReview(url=pending.url, comment_count=pending.comment_count, draft_version=draft_version)
    (directory / PUBLISHED_NAME).write_text(json.dumps(asdict(published)), encoding="utf-8")
    append_message(directory, kind=PUBLISHED_KIND, text=pending.url)
    return published


def build_github_publisher(target: PullRequestTarget) -> Publisher:
    """Return a publisher that checks every anchor, then creates a pending review."""

    def publish(draft: DraftReview) -> PendingReview:
        problems = check_draft_against_pull_request(draft, target.repository, target.number)
        if problems:
            raise ValueError("GitHub would reject these anchors: " + "; ".join(problems))
        return create_pending_review(target.repository, target.number, draft)

    return publish


class ReviewSessionRequestHandler(BaseHTTPRequestHandler):
    """Serve the review page, its state, and the user's comments and button presses."""

    directory: Path
    session: SessionInfo
    diff_body: bytes
    publisher: Publisher | None
    timeout = REQUEST_READ_TIMEOUT_SECONDS

    def log_message(self, format: str, *args: object) -> None:
        """Stay silent: the page polls every few seconds."""

    def do_GET(self) -> None:
        self.server.note_request()  # type: ignore[attr-defined]
        answer_safely(self, self.answer_get)

    def do_POST(self) -> None:
        self.server.note_request()  # type: ignore[attr-defined]
        answer_safely(self, self.answer_post)

    def answer_get(self) -> None:
        route = self.path.split("?", 1)[0]
        if not is_own_host(self):
            send_json(self, HTTPStatus.FORBIDDEN, {"error": "unexpected Host header"})
        elif route == "/":
            send_body(self, HTTPStatus.OK, PAGE_TEMPLATE_PATH.read_bytes(), "text/html; charset=utf-8")
        elif route == "/diff":
            send_body(self, HTTPStatus.OK, self.diff_body, "application/json")
        elif route == "/state":
            with self.server.state_lock:  # type: ignore[attr-defined]
                state = build_state(self.directory, self.session)
            send_json(self, HTTPStatus.OK, state)
        elif route == "/favicon.ico":
            send_body(self, HTTPStatus.NO_CONTENT, b"", "image/x-icon")
        else:
            send_json(self, HTTPStatus.NOT_FOUND, {"error": "not found"})

    def answer_post(self) -> None:
        refusal = describe_post_refusal(self)
        if refusal is not None:
            send_json(self, refusal[0], {"error": refusal[1]})
            return
        route = self.path.split("?", 1)[0]
        try:
            payload = read_json_body(self)
            # The lock also keeps a double click from creating two reviews.
            with self.server.state_lock:  # type: ignore[attr-defined]
                answer = self.store_posted(route, payload)
        except PublishConflict as error:
            send_json(self, HTTPStatus.CONFLICT, {"error": str(error)})
        except ValueError as error:
            send_json(self, HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except RuntimeError as error:
            send_json(self, HTTPStatus.BAD_GATEWAY, {"error": str(error)})
        else:
            if answer is None:
                send_json(self, HTTPStatus.NOT_FOUND, {"error": "not found"})
            else:
                send_json(self, HTTPStatus.OK, answer)

    def store_posted(self, route: str, payload: JsonValue) -> Union[PostedId, PublishedReview, SavedDraft, None]:
        """Act on a POST; return the answer, or None for an unknown route."""
        if route == "/messages":
            return PostedId(id=append_posted_message(self.directory, parse_posted_message(payload, PAGE_KINDS)).id)
        if route == "/finish":
            return PostedId(id=append_message(self.directory, kind=FINISH_KIND, text="").id)
        if route == "/retract":
            target = read_required_text(require_object(payload, "the body"), "id")
            return PostedId(id=retract_comment(self.directory, target).id)
        if route == "/draft":
            draft_version, edit = parse_draft_edit(payload)
            return save_draft_edit(self.directory, draft_version, edit)
        if route == "/publish":
            version = read_required_text(require_object(payload, "the body"), "draft_version")
            return publish_draft(self.directory, version, self.publisher)
        return None


def create_review_server(
    directory: Path,
    session: SessionInfo,
    diff_files: Sequence[DiffFile],
    port: int,
    publisher: Publisher | None,
) -> WalkthroughServer:
    """Return a review server bound to the loopback address only; port 0 picks a free one."""
    diff_body = json.dumps({"files": [asdict(diff_file) for diff_file in diff_files]}).encode("utf-8")
    # The handler class is the only place HTTPServer lets per-server state live.
    # staticmethod keeps a plain function from becoming a method of the handler.
    handler = type("BoundReviewHandler", (ReviewSessionRequestHandler,), {
        "directory": directory, "session": session, "diff_body": diff_body,
        "publisher": staticmethod(publisher) if publisher else None,
    })
    server = WalkthroughServer((LOOPBACK_ADDRESS, port), handler)
    server.note_request()
    return server


def resolve_target(pr_number: int | None) -> PullRequestTarget | None:
    """Return the pull request to review, or None when the branch has none."""
    try:
        repository, number = resolve_pull_request_target(None, pr_number)
    except RuntimeError:
        return None
    return PullRequestTarget(repository=repository, number=number)


def write_session_file(directory: Path, session: SessionInfo) -> None:
    """Record the pull request and the review, so later commands read the same ones."""
    pull_request = asdict(session.pull_request) if session.pull_request else None
    session_fields = {"pull_request": pull_request, "review": str(session.review_path)}
    (directory / SESSION_NAME).write_text(json.dumps(session_fields), encoding="utf-8")


def serve(args: argparse.Namespace) -> int:
    """Serve the session until the page has been closed for a while."""
    directory = Path(args.directory)
    directory.mkdir(parents=True, exist_ok=True)
    review_path = Path(args.review).resolve()
    if not review_path.is_file():
        raise ValueError(f"{review_path} does not exist")
    target = resolve_target(args.pr)
    if target is None:
        print("NOTE: no pull request found; the page cannot create a pending review", flush=True)
    session = SessionInfo(review_path=review_path, base=args.base, head=args.head, pull_request=target)
    write_session_file(directory, session)
    snapshot_initial_review(directory, review_path)
    diff_files = read_diff_files(Path.cwd(), args.base, args.head)
    publisher = build_github_publisher(target) if target else None
    server = create_review_server(directory, session, diff_files, args.port, publisher)
    return run_until_idle(server, directory, args.idle_timeout, args.open)


def check_draft(directory: Path) -> int:
    """Print the problems GitHub would find in the draft; return the exit status."""
    draft = load_draft_review(str(directory / DRAFT_NAME))
    pull_request = json.loads((directory / SESSION_NAME).read_text(encoding="utf-8"))["pull_request"]
    if pull_request is None:
        raise ValueError("the session found no pull request")
    problems = check_draft_against_pull_request(draft, pull_request["repository"], pull_request["number"])
    for problem in problems:
        print(f"  {problem}")
    if problems:
        return 1
    print(f"OK: {len(draft.comments)} comments, all anchored to lines in the diff")
    return 0


def print_decisions(directory: Path) -> int:
    """Print the session's decisions as JSON; return the exit status."""
    session_fields = require_object(
        json.loads((directory / SESSION_NAME).read_text(encoding="utf-8")), SESSION_NAME,
    )
    review_path = Path(read_required_text(session_fields, "review"))
    decisions = collect_decisions(directory, review_path)
    # default=str writes each PurePosixPath as the text GitHub uses for it.
    decisions_json = {"decisions": [asdict(decision) for decision in decisions]}
    print(json.dumps(decisions_json, ensure_ascii=False, indent=2, default=str))
    return 0


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)
    serve_parser = subparsers.add_parser("serve", help="serve the review session")
    serve_parser.add_argument("directory", help="directory that keeps the conversation and the draft")
    serve_parser.add_argument("--review", required=True, help="review.json to show")
    serve_parser.add_argument("--base", required=True, help="base revision of the reviewed range")
    serve_parser.add_argument("--head", required=True, help="head revision of the reviewed range")
    serve_parser.add_argument("--pr", type=int, help="pull request number (default: the current branch's)")
    serve_parser.add_argument("--port", type=int, default=0, help="port (default: any free one)")
    serve_parser.add_argument(
        "--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT_SECONDS,
        help="seconds without a request before stopping (default: %(default)s)",
    )
    serve_parser.add_argument("--open", action="store_true", help="open the page in the browser")
    serve_parser.add_argument(
        DETACH_FLAG, action="store_true", help="serve from a process of its own and return once it serves",
    )
    for name, help_text in (("wait", "block until the user sends something"),
                            ("check-draft", "check draft.json against the pull request diff"),
                            ("decisions", "print what the user decided about the findings")):
        subparser = subparsers.add_parser(name, help=help_text)
        subparser.add_argument("directory", help="directory the session runs in")
    reply_parser = subparsers.add_parser("reply", help="reply to a comment")
    reply_parser.add_argument("directory", help="directory the session runs in")
    reply_parser.add_argument("--id", required=True, help="id of the comment, as wait printed it")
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
            return serve(args)
        if args.command == "wait":
            return run_wait(directory, Path(__file__).resolve())
        if args.command == "check-draft":
            return check_draft(directory)
        if args.command == "decisions":
            return print_decisions(directory)
        write_reply(directory, args.id, Path(args.file).read_text(encoding="utf-8"))
        print(f"replied to {args.id}")
    except (ValueError, OSError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
