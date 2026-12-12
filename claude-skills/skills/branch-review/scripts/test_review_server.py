"""Tests for the review server, where the user discusses findings next to the diff.

Run with: uv run --project <skill_dir> -m unittest discover -s scripts -t scripts
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from post_review import DraftReview, PendingReview
from review_server import (
    DRAFT_NAME,
    DRAFT_REQUEST_KIND,
    PUBLISHED_KIND,
    PUBLISHED_NAME,
    PullRequestTarget,
    DiffFile,
    DraftLoadError,
    DraftView,
    Publisher,
    ReviewLoadError,
    ReviewView,
    SessionState,
    SessionInfo,
    build_state,
    create_review_server,
    group_diff_hunks,
    main,
    publish_draft,
    read_diff_files,
    render_session_page,
)
from diff_table import DiffLine
from json_value import JsonObject, JsonValue
from serve_walkthrough import COMMENT_KIND, append_message, select_deliverable

REVIEW: JsonObject = {
    "title": "Code Review: retry uploads",
    "branch": "feature",
    "range": "whole branch against main",
    "categories": [
        {
            "number": 5,
            "name": "Logic / Correctness",
            "findings": [
                {"id": "5-1", "title": "Off by one", "path": "app.py", "line": 2, "body": "Use `<=`."}
            ],
        }
    ],
}
DRAFT: JsonObject = {
    "body": "Thanks for the change.",
    "comments": [{"path": "app.py", "line": 2, "body": "**Off by one**: use `<=`."}],
}
PENDING = PendingReview(url="https://example/pull/12#pullrequestreview-1", comment_count=1)


def require_review_view(state: SessionState) -> ReviewView:
    if not isinstance(state.review, ReviewView):
        raise AssertionError(f"the review did not load: {state.review}")
    return state.review


def require_draft_view(state: SessionState) -> DraftView:
    if not isinstance(state.draft, DraftView):
        raise AssertionError(f"there is no usable draft: {state.draft}")
    return state.draft


def build_diff_file(path: str, is_binary: bool = False) -> DiffFile:
    lines = () if is_binary else (
        DiffLine(kind="context", old_line=1, new_line=1, text="a"),
        DiffLine(kind="delete", old_line=2, new_line=None, text="b"),
        DiffLine(kind="add", old_line=None, new_line=2, text="c"),
    )
    return DiffFile(path=path, status="M", additions=1, deletions=1, is_binary=is_binary, lines=lines)


def build_numbered_line(old_line: int, new_line: int) -> DiffLine:
    return DiffLine(kind="context", old_line=old_line, new_line=new_line, text="x")


class GroupDiffHunksTest(unittest.TestCase):
    def test_should_keep_consecutive_lines_in_one_hunk(self) -> None:
        hunks = group_diff_hunks(build_diff_file("app.py").lines)

        self.assertEqual([hunk.indexes for hunk in hunks], [(0, 1, 2)])

    def test_should_start_a_hunk_where_the_numbers_jump(self) -> None:
        lines = (build_numbered_line(1, 1), build_numbered_line(2, 2), build_numbered_line(9, 10))

        hunks = group_diff_hunks(lines)

        self.assertEqual([hunk.indexes for hunk in hunks], [(0, 1), (2,)])


class RenderSessionPageTest(unittest.TestCase):
    def test_should_number_head_lines_for_the_page_script(self) -> None:
        page = render_session_page((build_diff_file("app.py"),))

        self.assertIn('<tr class="line add" data-new="2">', page)

    def test_should_render_the_side_by_side_table(self) -> None:
        page = render_session_page((build_diff_file("app.py"),))

        self.assertIn('<table class="diff split">', page)

    def test_should_escape_the_path(self) -> None:
        page = render_session_page((build_diff_file("<b>.py"),))

        self.assertIn('data-path="&lt;b&gt;.py"', page)

    def test_should_say_a_binary_file_has_no_lines(self) -> None:
        page = render_session_page((build_diff_file("logo.png", is_binary=True),))

        self.assertIn("Binary file.", page)

    def test_should_inline_the_shared_diff_styles(self) -> None:
        self.assertIn("table.diff.split col { width: 50%; }", render_session_page(()))

    def test_should_inline_the_shared_server_requests(self) -> None:
        self.assertIn("function postJson(path, payload) {", render_session_page(()))

    def test_should_fill_every_placeholder(self) -> None:
        self.assertNotIn("${", render_session_page(()))


@dataclass
class FakePublisher:
    """Stands in for GitHub: records each draft and answers with a pending review."""

    error: Exception | None = None
    drafts: list[DraftReview] = field(default_factory=list)

    def __call__(self, draft: DraftReview) -> PendingReview:
        self.drafts.append(draft)
        if self.error is not None:
            raise self.error
        return PENDING


class SessionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.directory = pathlib.Path(temporary_directory.name)
        self.review_path = self.directory / "review.json"
        self.review_path.write_text(json.dumps(REVIEW), encoding="utf-8")
        self.session = SessionInfo(
            review_path=self.review_path,
            base="base",
            head="head",
            pull_request=PullRequestTarget(repository="octo/repo", number=12),
        )

    def write_draft(self, draft: JsonObject = DRAFT) -> str:
        (self.directory / DRAFT_NAME).write_text(json.dumps(draft), encoding="utf-8")
        state_draft = build_state(self.directory, self.session).draft
        if state_draft is None:
            raise AssertionError("the draft was not read")
        return state_draft.version


class ReadDiffFilesTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.repository = pathlib.Path(temporary_directory.name)
        self.git("init", "-q")
        (self.repository / "app.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
        self.git("add", "app.py")
        self.git("commit", "-qm", "base")
        (self.repository / "app.py").write_text("a = 1\nb = 3\n", encoding="utf-8")
        self.git("commit", "-qam", "head")

    def git(self, *args: str) -> None:
        environment = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        subprocess.run(["git", "-C", str(self.repository), *args], check=True, env=environment)

    def test_should_list_each_changed_file(self) -> None:
        files = read_diff_files(self.repository, "HEAD~1", "HEAD")

        self.assertEqual([diff_file.path for diff_file in files], ["app.py"])

    def test_should_number_added_lines_at_the_head(self) -> None:
        files = read_diff_files(self.repository, "HEAD~1", "HEAD")

        added = [line for line in files[0].lines if line.kind == "add"]
        self.assertEqual((added[0].new_line, added[0].text), (2, "b = 3"))

    def test_should_read_the_lines_when_started_in_a_subdirectory(self) -> None:
        (self.repository / "docs").mkdir()

        files = read_diff_files(self.repository / "docs", "HEAD~1", "HEAD")

        self.assertNotEqual(files[0].lines, ())


class BuildStateTest(SessionTestCase):
    def test_should_list_findings_with_their_category(self) -> None:
        finding = require_review_view(build_state(self.directory, self.session)).findings[0]

        self.assertEqual((finding.id, finding.category), ("5-1", "Logic / Correctness"))

    def test_should_render_finding_bodies_as_html(self) -> None:
        finding = require_review_view(build_state(self.directory, self.session)).findings[0]

        self.assertEqual(finding.body_html, "<p>Use <code>&lt;=</code>.</p>")

    def test_should_report_a_review_file_that_does_not_parse(self) -> None:
        self.review_path.write_text("{", encoding="utf-8")

        self.assertIsInstance(build_state(self.directory, self.session).review, ReviewLoadError)

    def test_should_offer_no_draft_before_claude_writes_one(self) -> None:
        self.assertIsNone(build_state(self.directory, self.session).draft)

    def test_should_render_the_draft_comments(self) -> None:
        self.write_draft()

        comment = require_draft_view(build_state(self.directory, self.session)).comments[0]

        self.assertEqual(comment.body_html, "<p><strong>Off by one</strong>: use <code>&lt;=</code>.</p>")

    def test_should_report_a_draft_that_names_an_event(self) -> None:
        self.write_draft({**DRAFT, "event": "APPROVE"})

        draft = build_state(self.directory, self.session).draft

        self.assertIn("pending", draft.error if isinstance(draft, DraftLoadError) else "")

    def test_should_name_the_pull_request(self) -> None:
        pull_request = build_state(self.directory, self.session).pull_request

        self.assertEqual(pull_request, PullRequestTarget(repository="octo/repo", number=12))


class WaitCommandTest(SessionTestCase):
    def test_should_print_closed_when_no_server_runs(self) -> None:
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            main(["wait", str(self.directory)])

        self.assertEqual(json.loads(output.getvalue())["status"], "closed")


class PublishDraftTest(SessionTestCase):
    def test_should_refuse_when_there_is_no_draft(self) -> None:
        with self.assertRaisesRegex(ValueError, "no draft"):
            publish_draft(self.directory, "1", FakePublisher())

    def test_should_refuse_a_draft_that_changed_since_the_user_read_it(self) -> None:
        self.write_draft()

        with self.assertRaisesRegex(ValueError, "changed"):
            publish_draft(self.directory, "stale", FakePublisher())

    def test_should_hand_the_draft_to_the_publisher(self) -> None:
        publisher = FakePublisher()

        publish_draft(self.directory, self.write_draft(), publisher)

        self.assertEqual(publisher.drafts[0].body, "Thanks for the change.")

    def test_should_record_the_pending_review(self) -> None:
        publish_draft(self.directory, self.write_draft(), FakePublisher())

        published = build_state(self.directory, self.session).published

        self.assertEqual(published.url if published else None, PENDING.url)

    def test_should_refuse_to_publish_twice(self) -> None:
        version = self.write_draft()
        publish_draft(self.directory, version, FakePublisher())

        with self.assertRaisesRegex(ValueError, "already"):
            publish_draft(self.directory, version, FakePublisher())

    def test_should_record_nothing_when_the_publisher_fails(self) -> None:
        with self.assertRaises(RuntimeError):
            publish_draft(self.directory, self.write_draft(), FakePublisher(error=RuntimeError("gh failed")))

        self.assertFalse((self.directory / PUBLISHED_NAME).exists())

    def test_should_tell_claude_at_once_that_the_review_is_on_github(self) -> None:
        publish_draft(self.directory, self.write_draft(), FakePublisher())

        delivered = select_deliverable(self.directory).messages

        self.assertEqual([message.kind for message in delivered], [PUBLISHED_KIND])

    def test_should_refuse_without_a_pull_request(self) -> None:
        version = self.write_draft()

        with self.assertRaisesRegex(ValueError, "pull request"):
            publish_draft(self.directory, version, None)


class DraftRequestTest(SessionTestCase):
    def test_should_deliver_a_draft_request_at_once(self) -> None:
        append_message(self.directory, kind=DRAFT_REQUEST_KIND, text="Write the draft.")

        self.assertEqual(len(select_deliverable(self.directory).messages), 1)

    def test_should_still_hold_comments_until_the_round_ends(self) -> None:
        append_message(self.directory, kind=COMMENT_KIND, text="Why?", finding="5-1")

        self.assertEqual(select_deliverable(self.directory).messages, ())


@dataclass(frozen=True)
class Response:
    status: int
    body: str


class HttpTest(SessionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.publisher = FakePublisher()
        self.start_server(self.publisher)

    def start_server(self, publisher: Publisher | None, diff_files: tuple[DiffFile, ...] = ()) -> None:
        self.server = create_review_server(self.directory, self.session, diff_files, 0, publisher)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path: str, payload: JsonValue = None, headers: dict[str, str] | None = None) -> Response:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request_headers = {"Content-Type": "application/json"} if data is not None else {}
        request_headers.update(headers or {})
        request = urllib.request.Request(self.base_url + path, data=data, headers=request_headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return Response(status=response.status, body=response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return Response(status=error.code, body=error.read().decode("utf-8"))

    def test_should_serve_the_page(self) -> None:
        self.assertIn("<title>", self.request("/").body)

    def test_should_offer_split_and_unified_layouts(self) -> None:
        page = self.request("/").body

        self.assertTrue('id="view-split"' in page and 'id="view-unified"' in page)

    def test_should_serve_the_diff_inside_the_page(self) -> None:
        self.start_server(self.publisher, (build_diff_file("app.py"),))

        self.assertIn('<section class="file" data-path="app.py">', self.request("/").body)

    def test_should_serve_the_state(self) -> None:
        state = json.loads(self.request("/state").body)

        self.assertEqual(state["review"]["findings"][0]["id"], "5-1")

    def test_should_store_a_comment_on_a_finding(self) -> None:
        self.request("/messages", {"kind": COMMENT_KIND, "text": "Why?", "finding": "5-1"})

        messages = json.loads(self.request("/state").body)["messages"]
        self.assertEqual(messages[0]["finding"], "5-1")

    def test_should_accept_a_draft_request(self) -> None:
        response = self.request("/messages", {"kind": DRAFT_REQUEST_KIND, "text": "Write the draft."})

        self.assertEqual(response.status, 200)

    def test_should_refuse_a_kind_the_page_never_sends(self) -> None:
        response = self.request("/messages", {"kind": PUBLISHED_KIND, "text": "https://example"})

        self.assertEqual(response.status, 400)

    def test_should_create_the_pending_review_on_request(self) -> None:
        version = self.write_draft()

        response = self.request("/publish", {"draft_version": version})

        self.assertEqual(json.loads(response.body)["url"], PENDING.url)

    def test_should_call_a_plain_function_publisher(self) -> None:
        # build_github_publisher returns a plain function, which a class
        # attribute would turn into a method that also receives the handler.
        def publish(draft: DraftReview) -> PendingReview:
            return PENDING

        self.start_server(publish)
        version = self.write_draft()

        self.assertEqual(self.request("/publish", {"draft_version": version}).status, 200)

    def test_should_refuse_publish_from_another_origin(self) -> None:
        version = self.write_draft()

        response = self.request("/publish", {"draft_version": version}, {"Origin": "http://evil.example"})

        self.assertEqual((response.status, self.publisher.drafts), (403, []))

    def test_should_refuse_publish_of_a_stale_draft_with_409(self) -> None:
        self.write_draft()

        self.assertEqual(self.request("/publish", {"draft_version": "stale"}).status, 409)

    def test_should_answer_502_when_github_fails(self) -> None:
        self.publisher.error = RuntimeError("gh: HTTP 422")
        version = self.write_draft()

        response = self.request("/publish", {"draft_version": version})

        self.assertEqual((response.status, json.loads(response.body)["error"]), (502, "gh: HTTP 422"))


if __name__ == "__main__":
    unittest.main()
