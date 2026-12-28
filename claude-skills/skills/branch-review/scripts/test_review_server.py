"""Tests for the review server, where the user discusses findings next to the diff.

Run with: uv run --project <skill_dir> -m unittest discover -s scripts -t scripts
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field

from post_review import DraftReview, PendingReview
from review_server import (
    DRAFT_NAME,
    DRAFT_REQUEST_KIND,
    LESSONS_REQUEST_KIND,
    PAGE_TEMPLATE_PATH,
    PUBLISHED_KIND,
    PUBLISHED_NAME,
    PullRequestTarget,
    DraftLoadError,
    DraftView,
    Publisher,
    ReviewLoadError,
    ReviewView,
    SessionState,
    SessionInfo,
    DraftEdit,
    build_state,
    create_review_server,
    main,
    publish_draft,
    read_diff_files,
    save_draft_edit,
)
from json_value import JsonObject, JsonValue
from serve_walkthrough import COMMENT_KIND, ListenerState, append_message, select_deliverable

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


# Languages the stub highlight.js claims to know: "el" stands for the alias
# the page registers for the lisp grammar.
KNOWN_HIGHLIGHT_LANGUAGES = ["py", "el", "makefile"]


def extract_page_function(name: str) -> str:
    """Return the source of one top-level function of the page's script."""
    template_text = PAGE_TEMPLATE_PATH.read_text(encoding="utf-8")
    function_match = re.search(rf"\n  function {re.escape(name)}\(.*?\n  \}}\n", template_text, re.DOTALL)
    if function_match is None:
        raise AssertionError(f"{name} is missing from the page template")
    return function_match.group(0)


def run_select_highlight_language(paths: list[str]) -> list[str]:
    """Returns what the page's selectHighlightLanguage gives for each path.

    The function is cut out of the served template and run in node against a
    stub highlight.js, so the test exercises the code the browser runs.
    """
    function_source = extract_page_function("selectHighlightLanguage")
    script = (
        f"const known = {json.dumps(KNOWN_HIGHLIGHT_LANGUAGES)};\n"
        "const window = { hljs: { getLanguage: (name) => known.includes(name) } };\n"
        f"{function_source}\n"
        f"console.log(JSON.stringify({json.dumps(paths)}.map(selectHighlightLanguage)));\n"
    )
    completed = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(completed.stdout)


@unittest.skipUnless(shutil.which("node"), "node runs the page's JavaScript")
class SelectHighlightLanguageTest(unittest.TestCase):
    def test_should_pick_the_language_named_by_the_extension(self) -> None:
        self.assertEqual(run_select_highlight_language(["scripts/review_server.py"]), ["py"])

    def test_should_pick_the_lisp_alias_for_emacs_lisp_files(self) -> None:
        self.assertEqual(run_select_highlight_language(["emacs.d/init.el"]), ["el"])

    def test_should_try_an_extensionless_name_in_lower_case(self) -> None:
        self.assertEqual(run_select_highlight_language(["Makefile"]), ["makefile"])

    def test_should_leave_an_unknown_extension_plain(self) -> None:
        self.assertEqual(run_select_highlight_language(["notes.unknown"]), [""])


def run_build_draft_payload(comment_index: int | None, text: str) -> JsonObject:
    """Return what the page posts when the user saves text over one part of a two-comment draft."""
    draft = {"version": "7", "body": "Summary.", "comments": [{"body": "First."}, {"body": "Second."}]}
    edit = {"draft": draft, "commentIndex": comment_index, "text": text}
    script = (
        f"{extract_page_function('buildDraftPayload')}\n"
        f"console.log(JSON.stringify(buildDraftPayload({json.dumps(edit)})));\n"
    )
    completed = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(completed.stdout)


@unittest.skipUnless(shutil.which("node"), "node runs the page's JavaScript")
class BuildDraftPayloadTest(unittest.TestCase):
    def test_should_replace_only_the_edited_comment(self) -> None:
        self.assertEqual(
            run_build_draft_payload(1, "Edited."),
            {"draft_version": "7", "body": "Summary.", "comments": ["First.", "Edited."]},
        )

    def test_should_replace_the_first_comment(self) -> None:
        self.assertEqual(run_build_draft_payload(0, "Edited.")["comments"], ["Edited.", "Second."])

    def test_should_replace_only_the_summary(self) -> None:
        self.assertEqual(
            run_build_draft_payload(None, "Edited."),
            {"draft_version": "7", "body": "Edited.", "comments": ["First.", "Second."]},
        )


def extract_page_theme_constants() -> str:
    """Return the page's theme constants, so the test runs the map the page uses."""
    template_text = PAGE_TEMPLATE_PATH.read_text(encoding="utf-8")
    names = ("THEME_COOKIE_NAME", "HIGHLIGHT_STYLES_BASE", "THEME_HIGHLIGHT_STYLES")
    constants = []
    for name in names:
        match = re.search(rf"  const {name} = .*?;\n", template_text, re.DOTALL)
        if match is None:
            raise AssertionError(f"{name} is missing from the page template")
        constants.append(match.group(0))
    return "".join(constants)


@dataclass(frozen=True)
class ThemeResult:
    theme: str
    attributes: dict[str, str]
    href: str
    cookie: str


def run_theme_functions(cookie: str, dark: bool) -> ThemeResult:
    """Return what the page's theme functions do with a cookie and color scheme."""
    script = (
        f"const cookie = {json.dumps(cookie)};\n"
        "const attributes = {};\n"
        "const link = { href: '' };\n"
        "const document = {\n"
        "  cookie: cookie,\n"
        "  documentElement: {\n"
        "    setAttribute: (name, value) => { attributes[name] = value; },\n"
        "    removeAttribute: (name) => { delete attributes[name]; },\n"
        "  },\n"
        "};\n"
        "const findById = (id) => (id === 'highlight-theme' ? link : null);\n"
        f"const window = {{ matchMedia: () => ({{ matches: {json.dumps(dark)} }}) }};\n"
        f"{extract_page_theme_constants()}\n"
        f"{extract_page_function('readTheme')}\n"
        f"{extract_page_function('saveTheme')}\n"
        f"{extract_page_function('applyTheme')}\n"
        "const theme = readTheme();\n"
        "applyTheme(theme);\n"
        "saveTheme(theme);\n"
        "console.log(JSON.stringify({ theme: theme, attributes: attributes, href: link.href, cookie: document.cookie }));\n"
    )
    completed = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    output = json.loads(completed.stdout)
    return ThemeResult(
        theme=output["theme"], attributes=output["attributes"],
        href=output["href"], cookie=output["cookie"],
    )


@unittest.skipUnless(shutil.which("node"), "node runs the page's JavaScript")
class ThemeTest(unittest.TestCase):
    def test_should_default_to_the_default_theme_without_a_cookie(self) -> None:
        result = run_theme_functions("", dark=False)

        self.assertEqual(result.theme, "default")
        self.assertNotIn("data-theme", result.attributes)

    def test_should_apply_the_theme_named_by_the_cookie(self) -> None:
        result = run_theme_functions("review-session-theme=github", dark=False)

        self.assertEqual(result.theme, "github")
        self.assertEqual(result.attributes["data-theme"], "github")

    def test_should_ignore_an_unknown_theme_in_the_cookie(self) -> None:
        result = run_theme_functions("review-session-theme=unknown", dark=False)

        self.assertEqual(result.theme, "default")

    def test_should_switch_the_highlight_style_with_the_theme_and_mode(self) -> None:
        light = run_theme_functions("review-session-theme=solarized", dark=False)
        dark = run_theme_functions("review-session-theme=solarized", dark=True)

        self.assertTrue(light.href.endswith("base16/solarized-light.min.css"))
        self.assertTrue(dark.href.endswith("base16/solarized-dark.min.css"))

    def test_should_save_the_theme_in_a_cookie_shared_across_ports(self) -> None:
        result = run_theme_functions("review-session-theme=high-contrast", dark=False)

        self.assertIn("review-session-theme=high-contrast", result.cookie)
        self.assertIn("path=/", result.cookie)

    def test_should_define_light_and_dark_colors_for_each_theme(self) -> None:
        page = PAGE_TEMPLATE_PATH.read_text(encoding="utf-8")

        for theme in ("github", "solarized", "high-contrast"):
            self.assertIn(f':root[data-theme="{theme}"] {{', page)
            self.assertIn(f'@media (prefers-color-scheme: dark) {{\n  :root[data-theme="{theme}"] {{', page)

    def test_should_use_primer_colors_for_the_github_theme(self) -> None:
        page = PAGE_TEMPLATE_PATH.read_text(encoding="utf-8")

        for color in ("#ffffff", "#dafbe1", "#ffebe9", "#0969da", "#0d1117", "#2ea04326", "#f851491a", "#4493f8"):
            self.assertIn(color, page)

    def test_should_use_a_variable_for_the_finding_border(self) -> None:
        page = PAGE_TEMPLATE_PATH.read_text(encoding="utf-8")

        self.assertNotIn("border-left: 4px solid #d29922", page)
        self.assertIn("border-left: 4px solid var(--finding-border)", page)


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

    def test_should_report_that_claude_is_away_before_any_wait(self) -> None:
        self.assertEqual(build_state(self.directory, self.session).listener, ListenerState.AWAY)

    def test_should_send_the_listener_state_as_a_plain_string(self) -> None:
        state_json = json.loads(json.dumps(asdict(build_state(self.directory, self.session))))

        self.assertEqual(state_json["listener"], "away")

    def test_should_offer_a_prompt_that_runs_wait_on_the_session(self) -> None:
        prompt = build_state(self.directory, self.session).resume_prompt

        self.assertIn(f"review_server.py wait {self.directory.resolve()}", prompt)

    def test_should_name_the_pull_request(self) -> None:
        pull_request = build_state(self.directory, self.session).pull_request

        self.assertEqual(pull_request, PullRequestTarget(repository="octo/repo", number=12))


class WaitCommandTest(SessionTestCase):
    def test_should_print_closed_when_no_server_runs(self) -> None:
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            main(["wait", str(self.directory)])

        self.assertEqual(json.loads(output.getvalue())["status"], "closed")


    def test_should_name_the_next_wait_command_with_the_messages(self) -> None:
        append_message(self.directory, kind=DRAFT_REQUEST_KIND, text="")
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            main(["wait", str(self.directory)])

        self.assertTrue(json.loads(output.getvalue())["next_command"].endswith(f"review_server.py wait {self.directory.resolve()}"))


class DetachCommandTest(SessionTestCase):
    def test_should_reuse_a_session_server_that_is_already_running(self) -> None:
        (self.directory / "server.json").write_text(
            json.dumps({"url": "http://127.0.0.1:1234/", "pid": os.getpid()}), encoding="utf-8"
        )
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            main([
                "serve", str(self.directory), "--review", str(self.review_path),
                "--base", "base", "--head", "head", "--detach",
            ])

        self.assertIn("serving http://127.0.0.1:1234/", output.getvalue())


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


class SaveDraftEditTest(SessionTestCase):
    def test_should_replace_the_summary(self) -> None:
        version = self.write_draft()

        save_draft_edit(self.directory, version, DraftEdit(body="Edited summary.", comment_bodies=("Edited.",)))

        self.assertEqual(require_draft_view(build_state(self.directory, self.session)).body, "Edited summary.")

    def test_should_replace_a_comment_body(self) -> None:
        version = self.write_draft()

        save_draft_edit(self.directory, version, DraftEdit(body="", comment_bodies=("Use `<=` here.",)))

        comment = require_draft_view(build_state(self.directory, self.session)).comments[0]
        self.assertEqual(comment.body, "Use `<=` here.")

    def test_should_keep_the_anchor_of_a_comment(self) -> None:
        version = self.write_draft()

        save_draft_edit(self.directory, version, DraftEdit(body="", comment_bodies=("Edited.",)))

        comment = require_draft_view(build_state(self.directory, self.session)).comments[0]
        self.assertEqual((comment.path, comment.line), ("app.py", 2))

    def test_should_answer_the_new_version(self) -> None:
        version = self.write_draft()

        saved = save_draft_edit(self.directory, version, DraftEdit(body="", comment_bodies=("Edited.",)))

        self.assertEqual(saved.version, require_draft_view(build_state(self.directory, self.session)).version)

    def test_should_refuse_a_draft_that_changed_since_the_user_read_it(self) -> None:
        self.write_draft()

        with self.assertRaisesRegex(ValueError, "changed"):
            save_draft_edit(self.directory, "stale", DraftEdit(body="", comment_bodies=("Edited.",)))

    def test_should_refuse_when_there_is_no_draft(self) -> None:
        with self.assertRaisesRegex(ValueError, "no draft"):
            save_draft_edit(self.directory, "1", DraftEdit(body="", comment_bodies=()))

    def test_should_refuse_a_different_number_of_comments(self) -> None:
        version = self.write_draft()

        with self.assertRaisesRegex(ValueError, "1 comment"):
            save_draft_edit(self.directory, version, DraftEdit(body="", comment_bodies=("a", "b")))

    def test_should_refuse_an_empty_comment(self) -> None:
        version = self.write_draft()

        with self.assertRaisesRegex(ValueError, "non-empty"):
            save_draft_edit(self.directory, version, DraftEdit(body="", comment_bodies=("  ",)))

    def test_should_refuse_after_the_pending_review_exists(self) -> None:
        version = self.write_draft()
        publish_draft(self.directory, version, FakePublisher())

        with self.assertRaisesRegex(ValueError, "already"):
            save_draft_edit(self.directory, version, DraftEdit(body="", comment_bodies=("Edited.",)))


class DraftRequestTest(SessionTestCase):
    def test_should_deliver_a_draft_request_at_once(self) -> None:
        append_message(self.directory, kind=DRAFT_REQUEST_KIND, text="Write the draft.")

        self.assertEqual(len(select_deliverable(self.directory).messages), 1)

    def test_should_still_hold_comments_until_the_round_ends(self) -> None:
        append_message(self.directory, kind=COMMENT_KIND, text="Why?", finding="5-1")

        self.assertEqual(select_deliverable(self.directory).messages, ())


class LessonsRequestTest(SessionTestCase):
    def test_should_deliver_a_lessons_request_at_once(self) -> None:
        append_message(self.directory, kind=LESSONS_REQUEST_KIND, text="Propose lessons.")

        delivered_kinds = [message.kind for message in select_deliverable(self.directory).messages]
        self.assertEqual(delivered_kinds, [LESSONS_REQUEST_KIND])


@dataclass(frozen=True)
class Response:
    status: int
    body: str


class HttpTest(SessionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.publisher = FakePublisher()
        self.start_server(self.publisher)

    def start_server(self, publisher: Publisher | None) -> None:
        self.server = create_review_server(self.directory, self.session, (), 0, publisher)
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

    def test_should_offer_english_and_japanese_for_the_draft(self) -> None:
        page = self.request("/").body

        self.assertTrue('<option value="English">' in page and '<option value="Japanese">' in page)

    def test_should_offer_split_and_unified_layouts(self) -> None:
        page = self.request("/").body

        self.assertTrue('id="view-split"' in page and 'id="view-unified"' in page)

    def test_should_offer_the_color_themes(self) -> None:
        page = self.request("/").body

        self.assertIn('id="theme"', page)
        for theme in ("default", "github", "solarized", "high-contrast"):
            self.assertIn(f'<option value="{theme}">', page)

    def test_should_serve_the_diff_as_json(self) -> None:
        self.assertEqual(json.loads(self.request("/diff").body), {"files": []})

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

    def test_should_offer_a_button_that_asks_for_lessons(self) -> None:
        self.assertIn('id="request-lessons"', self.request("/").body)

    def test_should_accept_a_lessons_request(self) -> None:
        response = self.request("/messages", {"kind": LESSONS_REQUEST_KIND, "text": "Propose lessons."})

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

    def test_should_save_an_edited_draft(self) -> None:
        version = self.write_draft()

        self.request("/draft", {"draft_version": version, "body": "Edited.", "comments": ["Edited comment."]})

        self.assertEqual(json.loads(self.request("/state").body)["draft"]["body"], "Edited.")

    def test_should_refuse_an_edit_of_a_stale_draft_with_409(self) -> None:
        self.write_draft()

        response = self.request("/draft", {"draft_version": "stale", "body": "", "comments": ["Edited."]})

        self.assertEqual(response.status, 409)

    def test_should_refuse_an_edit_whose_comments_are_not_text(self) -> None:
        version = self.write_draft()

        response = self.request("/draft", {"draft_version": version, "body": "", "comments": [3]})

        self.assertEqual(response.status, 400)

    def test_should_answer_502_when_github_fails(self) -> None:
        self.publisher.error = RuntimeError("gh: HTTP 422")
        version = self.write_draft()

        response = self.request("/publish", {"draft_version": version})

        self.assertEqual((response.status, json.loads(response.body)["error"]), (502, "gh: HTTP 422"))


if __name__ == "__main__":
    unittest.main()
