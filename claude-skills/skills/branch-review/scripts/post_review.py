#!/usr/bin/env python3
"""Validate a draft review and create it on GitHub as a pending review.

A pending review is visible only to its author. It reaches nobody else until
the author opens the pull request on GitHub and clicks "Submit review", so a
person always reads every comment before it is published. This script has no
way to submit: it never sends an "event", and it refuses a draft that names
one.

GitHub rejects an entire review when any one comment anchors to a line outside
the diff, so this script checks every anchor first and refuses to post if any is
bad -- naming the offending line and the nearest usable one. That turns a
lost review into a fixable error message.

The draft file is the GitHub review payload with the boilerplate left out:

    {
      "body": "Overall comments, PR size notes, cross-cutting concerns.",
      "comments": [
        {"path": "cmd/up.go", "line": 36, "body": "### Validate input ..."}
      ]
    }

"side": "RIGHT" is filled in for every comment. Findings that cannot be
anchored to a diff line belong in "body".

Usage:
    post_review.py draft.json --dry-run   # validate and show what would post
    post_review.py draft.json             # validate and create the pending review

Run from anywhere inside the repository checkout. The branch-review skill
runs the same steps from the "Create pending review" button of its review
server, never from this command line.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Literal

from commands import run_gh_command
from json_value import JsonValue, read_optional_text, require_object
from list_commentable_lines import (
    build_commentable_index,
    fetch_pull_request_files,
    find_nearest_line,
    resolve_pull_request_target,
)

PENDING_STATE = "PENDING"

GhRunner = Callable[..., str]


@dataclass(frozen=True)
class DraftComment:
    """One inline comment; line is a line number on the head side of the diff."""

    path: str
    line: int
    body: str


@dataclass(frozen=True)
class DraftReview:
    """The review as the author approved it, before it goes to GitHub."""

    body: str
    comments: tuple[DraftComment, ...]


@dataclass(frozen=True)
class PendingReview:
    """A review GitHub holds as pending, waiting for its author to submit it."""

    url: str
    comment_count: int


@dataclass(frozen=True)
class ReviewCommentRequest:
    """One inline comment of the request; side RIGHT anchors it on the head."""

    path: str
    line: int
    body: str
    side: Literal["RIGHT"] = "RIGHT"


@dataclass(frozen=True)
class PendingReviewRequest:
    """The request body that creates a review.

    The record has no "event" field: GitHub keeps a review pending exactly
    when the request carries none.
    """

    body: str
    comments: tuple[ReviewCommentRequest, ...]


def parse_draft_comment(payload: JsonValue) -> DraftComment:
    """Return one draft comment; raise ValueError when a field is missing or ill-typed."""
    if not isinstance(payload, dict):
        raise ValueError(f"a comment must be an object, got {payload!r}")
    path, line, body = payload.get("path"), payload.get("line"), payload.get("body")
    if not isinstance(path, str) or not path:
        raise ValueError(f'comment needs a "path" string: {payload}')
    if isinstance(line, bool) or not isinstance(line, int):
        raise ValueError(f'comment needs an integer "line": {payload}')
    if not isinstance(body, str) or not body.strip():
        raise ValueError(f'comment needs a non-empty "body": {payload}')
    return DraftComment(path=path, line=line, body=body)


def parse_draft_review(payload: JsonValue) -> DraftReview:
    """Return the draft review; raise ValueError when it is malformed or names an event."""
    if not isinstance(payload, dict):
        raise ValueError("the draft must be a JSON object")
    if "event" in payload:
        raise ValueError(
            "the draft names an event; this script only creates a pending review, "
            "which its author submits on GitHub"
        )
    body = payload.get("body", "")
    if not isinstance(body, str):
        raise ValueError('"body" must be a string')
    comments = payload.get("comments", [])
    if not isinstance(comments, list):
        raise ValueError('"comments" must be a list')
    return DraftReview(body=body, comments=tuple(parse_draft_comment(comment) for comment in comments))


def load_draft_review(draft_path: str) -> DraftReview:
    """Read and parse a draft file; raise ValueError or OSError when it cannot be used."""
    with open(draft_path, encoding="utf-8") as handle:
        try:
            return parse_draft_review(json.load(handle))
        except json.JSONDecodeError as error:
            raise ValueError(f"{draft_path} is not JSON: {error}") from error


def build_pending_review_payload(draft: DraftReview) -> PendingReviewRequest:
    """Return the request body that creates the draft as a pending review."""
    return PendingReviewRequest(
        body=draft.body,
        comments=tuple(
            ReviewCommentRequest(path=comment.path, line=comment.line, body=comment.body)
            for comment in draft.comments
        ),
    )


def validate_anchors(draft: DraftReview, index: Mapping[str, set[int]]) -> list[str]:
    """Return a list of human-readable problems with the comment anchors."""
    problems: list[str] = []
    for comment in draft.comments:
        lines = index.get(comment.path)
        if lines is None:
            problems.append(f"{comment.path}:{comment.line} - file is not in the pull request diff")
            continue
        if comment.line not in lines:
            nearest = find_nearest_line(lines, comment.line)
            hint = (
                f"nearest anchorable line is {nearest}"
                if nearest
                else "this file has no anchorable lines"
            )
            problems.append(f"{comment.path}:{comment.line} - not in the diff; {hint}")
    return problems


def check_draft_against_pull_request(
    draft: DraftReview, repository: str, pr_number: int
) -> list[str]:
    """Return the anchor problems of the draft against the pull request's diff."""
    return validate_anchors(draft, build_commentable_index(fetch_pull_request_files(repository, pr_number)))


def create_pending_review(
    repository: str, pr_number: int, draft: DraftReview, run_gh: GhRunner = run_gh_command
) -> PendingReview:
    """Create the draft on GitHub as a pending review and return it.

    Raises RuntimeError when gh fails, or when GitHub reports any state other
    than pending, which would mean the review is already public.
    """
    payload = build_pending_review_payload(draft)
    output = run_gh(
        ["gh", "api", "-X", "POST", f"repos/{repository}/pulls/{pr_number}/reviews", "--input", "-"],
        input_text=json.dumps(asdict(payload)),
    )
    try:
        review = require_object(json.loads(output), "GitHub's answer")
        state, url = read_optional_text(review, "state"), read_optional_text(review, "html_url")
    except (json.JSONDecodeError, ValueError) as error:
        raise RuntimeError(f"GitHub answered with something other than a review: {error}") from error
    if state != PENDING_STATE or url is None:
        raise RuntimeError(f"GitHub reports the review as {state!r}, not {PENDING_STATE}: {url}")
    return PendingReview(url=url, comment_count=len(draft.comments))


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("draft", help="path to the draft review JSON file")
    parser.add_argument("--pr", type=int, help="pull request number (default: current branch)")
    parser.add_argument("--repo", help='repository as "owner/name" (default: current)')
    parser.add_argument(
        "--dry-run", action="store_true",
        help="validate and print the anchors without creating anything",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        draft = load_draft_review(args.draft)
        repository, pr_number = resolve_pull_request_target(args.repo, args.pr)
        problems = check_draft_against_pull_request(draft, repository, pr_number)
    except (RuntimeError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    if problems:
        print("error: refusing to post; GitHub rejects the whole review on a bad anchor",
              file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1

    print(f"{len(draft.comments)} inline comments, all anchored to lines in the diff:")
    for comment in draft.comments:
        heading = comment.body.splitlines()[0] if comment.body else ""
        print(f"  {comment.path}:{comment.line}  {heading}")

    if args.dry_run:
        print(f"\ndry run: nothing created on #{pr_number}")
        return 0

    try:
        review = create_pending_review(repository, pr_number, draft)
    except RuntimeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"\ncreated a pending review: {review.url}")
    print("Nobody else sees it until you open it on GitHub and click \"Submit review\".")
    return 0


if __name__ == "__main__":
    sys.exit(main())
