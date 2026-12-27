"""Tests for turning a draft into a pending pull request review.

Run with: uv run --project <skill_dir> -m unittest discover -s scripts -t scripts
"""

from __future__ import annotations

import json
import unittest
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field

from post_review import (
    DraftComment,
    DraftReview,
    build_pending_review_payload,
    create_pending_review,
    parse_draft_review,
    validate_anchors,
)
from json_value import JsonObject

DRAFT_PAYLOAD: JsonObject = {
    "body": "Overall notes.",
    "comments": [{"path": "app.py", "line": 3, "body": "### 2-1. Validate input"}],
}


@dataclass
class FakeGh:
    """Stands in for run_gh_command and records each call."""

    response: JsonObject
    calls: list[tuple[list[str], str | None]] = field(default_factory=list)

    def __call__(self, args: Sequence[str], input_text: str | None = None) -> str:
        self.calls.append((list(args), input_text))
        return json.dumps(self.response)


PENDING_RESPONSE: JsonObject = {"state": "PENDING", "html_url": "https://example/pull/12#review-1"}


class ParseDraftReviewTest(unittest.TestCase):
    def test_should_read_body_and_comments(self) -> None:
        draft = parse_draft_review(DRAFT_PAYLOAD)

        self.assertEqual(draft.comments[0], DraftComment(path="app.py", line=3, body="### 2-1. Validate input"))

    def test_should_reject_a_draft_that_names_an_event(self) -> None:
        with self.assertRaisesRegex(ValueError, "pending"):
            parse_draft_review({**DRAFT_PAYLOAD, "event": "COMMENT"})

    def test_should_reject_a_comment_without_a_line(self) -> None:
        with self.assertRaises(ValueError):
            parse_draft_review({"body": "", "comments": [{"path": "app.py", "body": "x"}]})

    def test_should_accept_a_draft_without_comments(self) -> None:
        self.assertEqual(parse_draft_review({"body": "Only notes."}).comments, ())


class BuildPayloadTest(unittest.TestCase):
    def test_should_leave_out_the_event_so_github_keeps_the_review_pending(self) -> None:
        payload = build_pending_review_payload(parse_draft_review(DRAFT_PAYLOAD))

        self.assertNotIn("event", asdict(payload))

    def test_should_anchor_every_comment_on_the_head_side(self) -> None:
        payload = build_pending_review_payload(parse_draft_review(DRAFT_PAYLOAD))

        self.assertEqual(payload.comments[0].side, "RIGHT")


class ValidateAnchorsTest(unittest.TestCase):
    def test_should_accept_a_line_in_the_diff(self) -> None:
        self.assertEqual(validate_anchors(parse_draft_review(DRAFT_PAYLOAD), {"app.py": {3}}), [])

    def test_should_name_the_nearest_line_for_a_line_outside_the_diff(self) -> None:
        problems = validate_anchors(parse_draft_review(DRAFT_PAYLOAD), {"app.py": {5}})

        self.assertIn("nearest anchorable line is 5", problems[0])

    def test_should_reject_a_file_outside_the_diff(self) -> None:
        problems = validate_anchors(parse_draft_review(DRAFT_PAYLOAD), {})

        self.assertIn("not in the pull request diff", problems[0])


class CreatePendingReviewTest(unittest.TestCase):
    def setUp(self) -> None:
        self.draft = DraftReview(body="Notes.", comments=(DraftComment(path="app.py", line=3, body="x"),))

    def test_should_post_to_the_reviews_endpoint(self) -> None:
        fake_gh = FakeGh(PENDING_RESPONSE)

        create_pending_review("octo/repo", 12, self.draft, run_gh=fake_gh)

        self.assertIn("repos/octo/repo/pulls/12/reviews", fake_gh.calls[0][0])

    def test_should_send_no_event(self) -> None:
        fake_gh = FakeGh(PENDING_RESPONSE)

        create_pending_review("octo/repo", 12, self.draft, run_gh=fake_gh)

        self.assertNotIn("event", json.loads(fake_gh.calls[0][1] or "{}"))

    def test_should_return_the_url_of_the_pending_review(self) -> None:
        review = create_pending_review("octo/repo", 12, self.draft, run_gh=FakeGh(PENDING_RESPONSE))

        self.assertEqual(review.url, "https://example/pull/12#review-1")

    def test_should_report_a_review_that_github_did_not_keep_pending(self) -> None:
        submitted: JsonObject = {"state": "COMMENTED", "html_url": "https://example/pull/12#review-2"}

        with self.assertRaisesRegex(RuntimeError, "COMMENTED"):
            create_pending_review("octo/repo", 12, self.draft, run_gh=FakeGh(submitted))


if __name__ == "__main__":
    unittest.main()
