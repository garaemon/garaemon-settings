"""Record what the user decided about the findings during a review session.

The review server copies review.json into the session when it starts. When
the session ends, the copy, the final review.json and the conversation
together show which findings the user dropped, disputed, or asked for. A
later step turns those decisions into rules for CLAUDE.md, tests, or the
review skill itself.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal, Union

from json_value import (
    JsonValue,
    read_object_list,
    read_optional_integer,
    read_optional_text,
    read_required_text,
    require_object,
)
from render_review import load_review
from serve_walkthrough import (
    COMMENT_KIND,
    Message,
    build_reply_path,
    list_finished_ids,
    list_retracted_ids,
    read_messages,
)

INITIAL_REVIEW_NAME = "review-initial.json"
# The exact text the page's "Drop" button sends; templates/review_session.html
# defines the same string as DROP_FINDING_TEXT.
DROP_FINDING_TEXT = "Drop this finding."


@dataclass(frozen=True)
class FindingSnapshot:
    """One finding as review.json held it at some point; body is markdown.

    path is relative to the repository root, as GitHub names it.
    """

    id: str
    category: str
    title: str
    path: PurePosixPath | None
    line: int | None
    body: str


@dataclass(frozen=True)
class Exchange:
    """One comment the user sent, and Claude's markdown reply; reply is None before Claude answers."""

    comment_id: str
    text: str
    reply: str | None


@dataclass(frozen=True)
class SentComment:
    """A comment the user sent, with what it was about and its exchange."""

    message: Message
    exchange: Exchange


@dataclass(frozen=True)
class DroppedFinding:
    """The user clicked "Drop", and the finding left review.json."""

    finding: FindingSnapshot
    exchanges: tuple[Exchange, ...]
    kind: Literal["dropped"] = "dropped"


@dataclass(frozen=True)
class WithdrawnFinding:
    """The finding left review.json without a "Drop", usually after the user disputed it."""

    finding: FindingSnapshot
    exchanges: tuple[Exchange, ...]
    kind: Literal["withdrawn"] = "withdrawn"


@dataclass(frozen=True)
class RevisedFinding:
    """Claude rewrote the finding during the session."""

    before: FindingSnapshot
    after: FindingSnapshot
    exchanges: tuple[Exchange, ...]
    kind: Literal["revised"] = "revised"


@dataclass(frozen=True)
class KeptFinding:
    """The user commented on the finding, and Claude left it as it was."""

    finding: FindingSnapshot
    exchanges: tuple[Exchange, ...]
    kind: Literal["kept"] = "kept"


@dataclass(frozen=True)
class AddedFinding:
    """A finding the first review missed; the remarks that led to it are UserRemark decisions."""

    finding: FindingSnapshot
    kind: Literal["added"] = "added"


@dataclass(frozen=True)
class UserRemark:
    """A comment on a diff line (path and line set) or on the whole review (both None).

    path is relative to the repository root, as GitHub names it.
    """

    path: PurePosixPath | None
    line: int | None
    exchange: Exchange
    kind: Literal["remark"] = "remark"


Decision = Union[DroppedFinding, WithdrawnFinding, RevisedFinding, KeptFinding, AddedFinding, UserRemark]


def snapshot_initial_review(directory: Path, review_path: Path) -> None:
    """Copy review.json into the session, unless an earlier serve already did.

    Serving the session again keeps the first copy, so the decisions span
    the whole session rather than the time since the last restart.
    """
    snapshot_path = directory / INITIAL_REVIEW_NAME
    if not snapshot_path.exists():
        shutil.copyfile(review_path, snapshot_path)


def collect_decisions(directory: Path, review_path: Path) -> tuple[Decision, ...]:
    """Return every decision of the session, in the order of the first review's findings.

    Findings come first, then findings added during the session, then remarks
    on diff lines or the whole review in the order the user sent them.
    Raises ValueError when the session has no initial snapshot or a review
    file does not parse.
    """
    snapshot_path = directory / INITIAL_REVIEW_NAME
    if not snapshot_path.exists():
        raise ValueError(f"{snapshot_path} does not exist; the session predates decision recording")
    initial = read_findings(snapshot_path)
    final = {finding.id: finding for finding in read_findings(review_path)}
    comments = list_sent_comments(directory)
    initial_ids = {finding.id for finding in initial}
    finding_decisions = [
        decision for finding in initial
        for decision in classify_finding(finding, final.get(finding.id), comments)
    ]
    added = [AddedFinding(finding=finding) for finding_id, finding in final.items() if finding_id not in initial_ids]
    remarks = [
        UserRemark(
            path=parse_repository_path(comment.message.path), line=comment.message.line, exchange=comment.exchange,
        )
        for comment in comments if comment.message.finding is None
    ]
    return (*finding_decisions, *added, *remarks)


def classify_finding(
    before: FindingSnapshot,
    after: FindingSnapshot | None,
    comments: list[SentComment],
) -> list[Decision]:
    """Return what happened to one finding of the first review; empty when nothing did."""
    own_exchanges = tuple(
        comment.exchange for comment in comments if comment.message.finding == before.id
    )
    if after is None:
        if any(exchange.text == DROP_FINDING_TEXT for exchange in own_exchanges):
            return [DroppedFinding(finding=before, exchanges=own_exchanges)]
        return [WithdrawnFinding(finding=before, exchanges=own_exchanges)]
    if after != before:
        return [RevisedFinding(before=before, after=after, exchanges=own_exchanges)]
    if own_exchanges:
        return [KeptFinding(finding=before, exchanges=own_exchanges)]
    return []


def list_sent_comments(directory: Path) -> list[SentComment]:
    """Return each comment the user sent to Claude, with its reply, oldest first.

    A comment the user retracted, or wrote but never sent, decided nothing.
    """
    messages = read_messages(directory)
    finished_ids = list_finished_ids(messages)
    retracted_ids = list_retracted_ids(messages)
    return [
        SentComment(
            message=message,
            exchange=Exchange(comment_id=message.id, text=message.text, reply=read_reply(directory, message.id)),
        )
        for message in messages
        if message.kind == COMMENT_KIND and message.id in finished_ids and message.id not in retracted_ids
    ]


def read_reply(directory: Path, message_id: str) -> str | None:
    """Return Claude's markdown reply to a comment, or None before Claude answers."""
    reply_path = build_reply_path(directory, message_id)
    return reply_path.read_text(encoding="utf-8") if reply_path.exists() else None


def read_findings(review_path: Path) -> list[FindingSnapshot]:
    """Return every finding of a review file, in the order the file lists them."""
    review = require_object(load_review(review_path), "the review")
    return [
        parse_finding_snapshot(finding, read_required_text(category, "name"))
        for category in read_object_list(review, "categories")
        for finding in read_object_list(category, "findings")
    ]


def parse_finding_snapshot(finding: JsonValue, category: str) -> FindingSnapshot:
    """Return one finding of review.json as a snapshot."""
    fields = require_object(finding, "a finding")
    return FindingSnapshot(
        id=read_required_text(fields, "id"),
        category=category,
        title=read_required_text(fields, "title"),
        path=parse_repository_path(read_optional_text(fields, "path")),
        line=read_optional_integer(fields, "line"),
        body=read_required_text(fields, "body"),
    )


def parse_repository_path(path: str | None) -> PurePosixPath | None:
    """Return a repository-relative path as a POSIX path, or None when there is none."""
    return None if path is None else PurePosixPath(path)
