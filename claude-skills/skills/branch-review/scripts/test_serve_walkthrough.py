"""Tests for the local server behind the walkthrough page.

Run with: uv run --project <skill_dir> -m unittest discover -s scripts -t scripts
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from dataclasses import dataclass

import serve_walkthrough
from serve_walkthrough import (
    COMMENT_KIND,
    FINISH_KIND,
    MAX_REQUEST_BYTES,
    MESSAGE_LOG_NAME,
    QUESTION_KIND,
    SERVER_GONE_EXIT_STATUS,
    SERVER_INFO_NAME,
    ListenerState,
    MessagesArrived,
    WAITER_INFO_NAME,
    append_message,
    build_wait_command,
    build_thread,
    create_server,
    mark_delivered,
    read_listener_state,
    read_messages,
    retract_comment,
    select_deliverable,
    wait_for_messages,
    write_reply,
)
from json_value import JsonObject, JsonValue
from render_walkthrough import HTML_REPORT_NAME


@dataclass(frozen=True)
class Response:
    status: int
    body: str


@dataclass(frozen=True)
class CommandResult:
    exit_status: int
    output: str


class DirectoryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.directory = pathlib.Path(temporary_directory.name)

    def add(self, kind: str, text: str = "text") -> str:
        return append_message(
            self.directory, kind=kind, text=text, path="app.py", line=2, step=1
        ).id

    def list_deliverable_ids(self) -> list[str]:
        deliverable = select_deliverable(self.directory)
        return [message.id for message in deliverable.messages]


class MessageLogTest(DirectoryTestCase):
    def test_should_number_messages_in_order(self) -> None:
        self.add(QUESTION_KIND)

        second_id = self.add(QUESTION_KIND)

        self.assertEqual(second_id, "m2")

    def test_should_read_back_what_was_appended(self) -> None:
        self.add(QUESTION_KIND, "Why 3?")

        self.assertEqual(read_messages(self.directory)[0].text, "Why 3?")

    def test_should_read_no_messages_before_the_first_one(self) -> None:
        self.assertEqual(read_messages(self.directory), [])

    def test_should_skip_last_row_still_being_written(self) -> None:
        self.add(QUESTION_KIND, "Why 3?")
        with (self.directory / MESSAGE_LOG_NAME).open("a", encoding="utf-8") as log_file:
            log_file.write('{"id": "m2", "kind": "quest')

        self.assertEqual([message.id for message in read_messages(self.directory)], ["m1"])

    def test_should_refuse_malformed_complete_row(self) -> None:
        (self.directory / MESSAGE_LOG_NAME).write_text('{"id": "m1", "kind"\n', encoding="utf-8")

        with self.assertRaises(ValueError):
            read_messages(self.directory)


class SelectDeliverableTest(DirectoryTestCase):
    def test_should_deliver_question_at_once(self) -> None:
        question_id = self.add(QUESTION_KIND)

        self.assertEqual(self.list_deliverable_ids(), [question_id])

    def test_should_hold_comment_until_review_is_finished(self) -> None:
        self.add(COMMENT_KIND)

        self.assertEqual(self.list_deliverable_ids(), [])

    def test_should_deliver_comment_once_review_is_finished(self) -> None:
        comment_id = self.add(COMMENT_KIND)
        self.add(FINISH_KIND)

        self.assertEqual(self.list_deliverable_ids(), [comment_id])

    def test_should_hold_comment_written_after_the_finish(self) -> None:
        self.add(FINISH_KIND)
        self.add(COMMENT_KIND)

        self.assertEqual(self.list_deliverable_ids(), [])

    def test_should_report_finished_review_without_comments(self) -> None:
        self.add(FINISH_KIND)

        self.assertTrue(select_deliverable(self.directory).is_review_finished)

    def test_should_not_deliver_an_answered_question_again(self) -> None:
        question_id = self.add(QUESTION_KIND)
        mark_delivered(self.directory, select_deliverable(self.directory))
        write_reply(self.directory, question_id, "Because.")

        self.assertEqual(self.list_deliverable_ids(), [])

    def test_should_deliver_an_unanswered_question_again(self) -> None:
        question_id = self.add(QUESTION_KIND)
        mark_delivered(self.directory, select_deliverable(self.directory))

        self.assertEqual(self.list_deliverable_ids(), [question_id])

    def test_should_deliver_an_unanswered_comment_again(self) -> None:
        comment_id = self.add(COMMENT_KIND)
        self.add(FINISH_KIND)
        mark_delivered(self.directory, select_deliverable(self.directory))

        self.assertEqual(self.list_deliverable_ids(), [comment_id])

    def test_should_not_redeliver_a_finished_review(self) -> None:
        self.add(COMMENT_KIND)
        self.add(FINISH_KIND)
        mark_delivered(self.directory, select_deliverable(self.directory))

        self.assertFalse(select_deliverable(self.directory).is_review_finished)

    def test_should_skip_messages_already_handed_over(self) -> None:
        question_id = self.add(QUESTION_KIND)

        deliverable = select_deliverable(self.directory, frozenset({question_id}))

        self.assertEqual(deliverable.messages, ())

    def test_should_not_report_a_finish_twice(self) -> None:
        self.add(FINISH_KIND)
        mark_delivered(self.directory, select_deliverable(self.directory))

        self.assertFalse(select_deliverable(self.directory).is_review_finished)


class RetractTest(DirectoryTestCase):
    def test_should_drop_retracted_comment_from_thread(self) -> None:
        comment_id = self.add(COMMENT_KIND)

        retract_comment(self.directory, comment_id)

        self.assertEqual(build_thread(self.directory).messages, ())

    def test_should_not_deliver_retracted_comment(self) -> None:
        comment_id = self.add(COMMENT_KIND)
        retract_comment(self.directory, comment_id)
        self.add(FINISH_KIND)

        self.assertEqual(self.list_deliverable_ids(), [])

    def test_should_refuse_to_retract_comment_already_sent(self) -> None:
        comment_id = self.add(COMMENT_KIND)
        self.add(FINISH_KIND)

        with self.assertRaisesRegex(ValueError, "already"):
            retract_comment(self.directory, comment_id)

    def test_should_refuse_to_retract_question(self) -> None:
        question_id = self.add(QUESTION_KIND)

        with self.assertRaisesRegex(ValueError, "comment"):
            retract_comment(self.directory, question_id)


class ReplyTest(DirectoryTestCase):
    def test_should_render_reply_as_escaped_html(self) -> None:
        question_id = self.add(QUESTION_KIND)
        write_reply(self.directory, question_id, "Use `<b>` here.")

        thread = build_thread(self.directory)

        self.assertEqual(thread.messages[0].reply_html, "<p>Use <code>&lt;b&gt;</code> here.</p>")

    def test_should_leave_unanswered_message_without_reply(self) -> None:
        self.add(QUESTION_KIND)

        thread = build_thread(self.directory)

        self.assertIsNone(thread.messages[0].reply_html)

    def test_should_reject_reply_to_unknown_message(self) -> None:
        with self.assertRaisesRegex(ValueError, "m9"):
            write_reply(self.directory, "m9", "text")

    def test_should_leave_finish_marker_out_of_thread(self) -> None:
        self.add(FINISH_KIND)

        self.assertEqual(build_thread(self.directory).messages, ())

    def test_should_mark_comment_pending_until_finish(self) -> None:
        self.add(COMMENT_KIND)

        self.assertTrue(build_thread(self.directory).messages[0].pending)


def start_and_reap() -> int:
    """Return the id of a process that has already exited."""
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


class WaitForMessagesTest(DirectoryTestCase):
    def write_server_info(self, process_id: int) -> None:
        (self.directory / SERVER_INFO_NAME).write_text(json.dumps({"pid": process_id}), encoding="utf-8")

    def test_should_report_closed_when_no_server_runs(self) -> None:
        result = wait_for_messages(self.directory, sleep=lambda seconds: None)

        self.assertEqual(result.status, "closed")

    def test_should_return_question_while_server_runs(self) -> None:
        self.write_server_info(os.getpid())
        self.add(QUESTION_KIND, "Why 3?")

        result = wait_for_messages(self.directory, sleep=lambda seconds: None)

        self.assertEqual(result.messages[0].text if isinstance(result, MessagesArrived) else None, "Why 3?")

    def test_should_not_return_an_answered_question_again(self) -> None:
        question_id = self.add(QUESTION_KIND)
        self.write_server_info(os.getpid())
        wait_for_messages(self.directory, sleep=lambda seconds: None)
        write_reply(self.directory, question_id, "Because.")
        (self.directory / SERVER_INFO_NAME).unlink()

        result = wait_for_messages(self.directory, sleep=lambda seconds: None)

        self.assertEqual(result.status, "closed")

    def test_should_report_gone_when_server_process_died(self) -> None:
        self.write_server_info(start_and_reap())

        result = wait_for_messages(self.directory, sleep=lambda seconds: None)

        self.assertEqual(result.status, "gone")

    def test_should_report_gone_when_server_info_names_no_process(self) -> None:
        (self.directory / SERVER_INFO_NAME).write_text("{}", encoding="utf-8")

        result = wait_for_messages(self.directory, sleep=lambda seconds: None)

        self.assertEqual(result.status, "gone")


class ListenerStateTest(DirectoryTestCase):
    def write_waiter_info(self, process_id: int) -> None:
        (self.directory / WAITER_INFO_NAME).write_text(json.dumps({"pid": process_id}), encoding="utf-8")

    def test_should_be_listening_while_a_wait_runs(self) -> None:
        self.write_waiter_info(os.getpid())

        self.assertEqual(read_listener_state(self.directory), ListenerState.LISTENING)

    def test_should_be_away_when_no_wait_ever_ran(self) -> None:
        self.assertEqual(read_listener_state(self.directory), ListenerState.AWAY)

    def test_should_be_away_when_the_wait_process_died(self) -> None:
        self.write_waiter_info(start_and_reap())

        self.assertEqual(read_listener_state(self.directory), ListenerState.AWAY)

    def test_should_be_busy_while_a_delivered_question_has_no_reply(self) -> None:
        self.add(QUESTION_KIND)
        mark_delivered(self.directory, select_deliverable(self.directory))

        self.assertEqual(read_listener_state(self.directory), ListenerState.BUSY)

    def test_should_be_away_once_every_delivered_question_has_a_reply(self) -> None:
        question_id = self.add(QUESTION_KIND)
        mark_delivered(self.directory, select_deliverable(self.directory))
        write_reply(self.directory, question_id, "Because.")

        self.assertEqual(read_listener_state(self.directory), ListenerState.AWAY)

    def test_should_be_listening_inside_wait_for_messages(self) -> None:
        (self.directory / SERVER_INFO_NAME).write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
        observed: list[ListenerState] = []

        def record_then_stop(seconds: float) -> None:
            observed.append(read_listener_state(self.directory))
            (self.directory / SERVER_INFO_NAME).unlink()

        wait_for_messages(self.directory, sleep=record_then_stop)

        self.assertEqual(observed, [ListenerState.LISTENING])

    def test_should_stop_listening_once_wait_for_messages_returns(self) -> None:
        wait_for_messages(self.directory, sleep=lambda seconds: None)

        self.assertEqual(read_listener_state(self.directory), ListenerState.AWAY)


class BuildWaitCommandTest(unittest.TestCase):
    def test_should_run_the_script_in_the_project_of_its_skill(self) -> None:
        command = build_wait_command(pathlib.Path("/skills/review/scripts/serve.py"), pathlib.Path("/tmp/session"))

        self.assertEqual(command, "uv run --project /skills/review /skills/review/scripts/serve.py wait /tmp/session")


class HttpTest(DirectoryTestCase):
    def setUp(self) -> None:
        super().setUp()
        (self.directory / HTML_REPORT_NAME).write_text("<p>page</p>", encoding="utf-8")
        self.server = create_server(self.directory, port=0)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(
        self, path: str, payload: JsonValue = None, headers: dict[str, str] | None = None
    ) -> Response:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request_headers = {"Content-Type": "application/json"} if data is not None else {}
        request_headers.update(headers or {})
        request = urllib.request.Request(self.base_url + path, data=data, headers=request_headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return Response(status=response.status, body=response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return Response(status=error.code, body=error.read().decode("utf-8"))

    def post_question(self, **overrides: JsonValue) -> int:
        payload: JsonObject = {"kind": QUESTION_KIND, "text": "Why 3?", "path": "app.py", "line": 2, "step": 1}
        payload.update(overrides)
        return self.request("/messages", payload).status

    def test_should_serve_the_page(self) -> None:
        response = self.request("/")

        self.assertEqual(response.body, "<p>page</p>")

    def test_should_serve_the_page_despite_a_query_string(self) -> None:
        response = self.request("/?utm_source=bookmark")

        self.assertEqual(response.body, "<p>page</p>")

    def test_should_store_posted_question(self) -> None:
        self.post_question()

        self.assertEqual(read_messages(self.directory)[0].text, "Why 3?")

    def test_should_list_posted_question_in_thread(self) -> None:
        self.post_question()

        response = self.request("/thread")

        self.assertEqual(json.loads(response.body)["messages"][0]["id"], "m1")

    def test_should_change_page_version_when_page_is_rendered_again(self) -> None:
        first_version = json.loads(self.request("/thread").body)["page_version"]
        page_path = self.directory / HTML_REPORT_NAME
        os.utime(page_path, ns=(1, 1))

        second_version = json.loads(self.request("/thread").body)["page_version"]

        self.assertNotEqual(first_version, second_version)

    def test_should_record_finished_review(self) -> None:
        self.request("/finish", {})

        self.assertEqual(read_messages(self.directory)[0].kind, FINISH_KIND)

    def test_should_refuse_post_from_another_origin(self) -> None:
        response = self.request(
            "/messages", {"kind": QUESTION_KIND, "text": "x"}, {"Origin": "https://example.com"}
        )

        self.assertEqual(response.status, 403)

    def test_should_refuse_post_that_is_not_json(self) -> None:
        response = self.request(
            "/messages", {"kind": QUESTION_KIND, "text": "x"}, {"Content-Type": "text/plain"}
        )

        self.assertEqual(response.status, 415)

    def test_should_refuse_blank_text(self) -> None:
        self.assertEqual(self.post_question(text="  "), 400)

    def test_should_refuse_unknown_kind(self) -> None:
        self.assertEqual(self.post_question(kind=FINISH_KIND), 400)

    def test_should_refuse_non_integer_line(self) -> None:
        self.assertEqual(self.post_question(line="2"), 400)

    def test_should_store_posted_point(self) -> None:
        self.post_question(point="raise")

        self.assertEqual(read_messages(self.directory)[0].point, "raise")

    def test_should_store_no_point_when_none_is_posted(self) -> None:
        self.post_question()

        self.assertIsNone(read_messages(self.directory)[0].point)

    def test_should_refuse_non_string_point(self) -> None:
        self.assertEqual(self.post_question(point=1), 400)

    def test_should_store_posted_finding(self) -> None:
        self.post_question(kind=COMMENT_KIND, finding="2-1")

        self.assertEqual(read_messages(self.directory)[0].finding, "2-1")

    def test_should_refuse_non_string_finding(self) -> None:
        self.assertEqual(self.post_question(finding=21), 400)

    def test_should_store_posted_old_line_of_deleted_line(self) -> None:
        self.post_question(line=None, old_line=7)

        self.assertEqual(read_messages(self.directory)[0].old_line, 7)

    def test_should_refuse_non_integer_old_line(self) -> None:
        self.assertEqual(self.post_question(old_line="7"), 400)

    def test_should_retract_pending_comment_over_http(self) -> None:
        self.request("/messages", {"kind": COMMENT_KIND, "text": "Typo", "path": "app.py", "line": 2})

        response = self.request("/retract", {"id": "m1"})

        self.assertEqual(response.status, 200)

    def test_should_answer_favicon_with_no_content(self) -> None:
        self.assertEqual(self.request("/favicon.ico").status, 204)

    def test_should_answer_unknown_path_with_404(self) -> None:
        self.assertEqual(self.request("/etc/passwd").status, 404)

    def read_error(self, response: Response) -> str:
        return json.loads(response.body)["error"]

    def test_should_explain_refused_oversized_body(self) -> None:
        response = self.request("/messages", {"kind": QUESTION_KIND, "text": "x" * (MAX_REQUEST_BYTES + 1)})

        self.assertIn("too large", self.read_error(response))

    def test_should_answer_oversized_body_with_400(self) -> None:
        response = self.request("/messages", {"kind": QUESTION_KIND, "text": "x" * (MAX_REQUEST_BYTES + 1)})

        self.assertEqual(response.status, 400)

    def test_should_explain_refused_content_type(self) -> None:
        response = self.request(
            "/messages", {"kind": QUESTION_KIND, "text": "x"}, {"Content-Type": "text/plain"}
        )

        self.assertIn("application/json", self.read_error(response))

    def test_should_explain_refused_retract_after_finish(self) -> None:
        self.request("/messages", {"kind": COMMENT_KIND, "text": "Typo", "path": "app.py", "line": 2})
        self.request("/finish", {})

        response = self.request("/retract", {"id": "m1"})

        self.assertIn("already sent", self.read_error(response))

    def test_should_explain_refused_foreign_host(self) -> None:
        response = self.request("/thread", headers={"Host": "attacker.example"})

        self.assertIn("Host", self.read_error(response))

    def test_should_explain_unknown_route(self) -> None:
        response = self.request("/nowhere", {"kind": QUESTION_KIND, "text": "x"})

        self.assertIn("not found", self.read_error(response))

    def break_message_log(self) -> None:
        (self.directory / MESSAGE_LOG_NAME).write_text('{"id": "m1", "kind"\n', encoding="utf-8")

    def request_quietly(self, path: str, payload: JsonValue = None) -> Response:
        with contextlib.redirect_stderr(io.StringIO()):
            return self.request(path, payload)

    def test_should_answer_500_when_message_log_is_malformed(self) -> None:
        self.break_message_log()

        response = self.request_quietly("/thread")

        self.assertEqual(response.status, 500)

    def test_should_explain_server_error_in_json(self) -> None:
        self.break_message_log()

        response = self.request_quietly("/thread")

        self.assertIn("server error", self.read_error(response))

    def test_should_answer_500_when_message_log_cannot_be_written(self) -> None:
        (self.directory / MESSAGE_LOG_NAME).mkdir()

        response = self.request_quietly("/messages", {"kind": QUESTION_KIND, "text": "x"})

        self.assertEqual(response.status, 500)

    def test_should_refuse_get_with_foreign_host_header(self) -> None:
        response = self.request("/thread", headers={"Host": "attacker.example"})

        self.assertEqual(response.status, 403)

    def test_should_refuse_post_with_foreign_host_header(self) -> None:
        response = self.request(
            "/messages", {"kind": QUESTION_KIND, "text": "x"}, {"Host": "attacker.example"}
        )

        self.assertEqual(response.status, 403)

    def test_should_accept_get_with_localhost_host_header(self) -> None:
        port = self.server.server_address[1]

        response = self.request("/thread", headers={"Host": f"localhost:{port}"})

        self.assertEqual(response.status, 200)

    def test_should_accept_post_from_own_origin(self) -> None:
        origin = f"http://127.0.0.1:{self.server.server_address[1]}"

        response = self.request("/messages", {"kind": QUESTION_KIND, "text": "x"}, {"Origin": origin})

        self.assertEqual(response.status, 200)

    def test_should_answer_while_another_connection_sends_nothing(self) -> None:
        silent = socket.create_connection(("127.0.0.1", self.server.server_address[1]))
        self.addCleanup(silent.close)
        time.sleep(0.2)

        with urllib.request.urlopen(self.base_url + "/thread", timeout=2) as response:
            status = response.status

        self.assertEqual(status, 200)


class MainTest(DirectoryTestCase):
    def run_main(self, *arguments: str) -> CommandResult:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            exit_status = serve_walkthrough.main(list(arguments))
        return CommandResult(exit_status=exit_status, output=output.getvalue())

    def test_should_store_reply_from_file(self) -> None:
        question_id = self.add(QUESTION_KIND)
        reply_path = self.directory / "reply.md"
        reply_path.write_text("Because.", encoding="utf-8")

        self.run_main("reply", str(self.directory), "--id", question_id, "--file", str(reply_path))

        self.assertEqual(build_thread(self.directory).messages[0].reply_html, "<p>Because.</p>")

    def test_should_fail_reply_to_unknown_message(self) -> None:
        reply_path = self.directory / "reply.md"
        reply_path.write_text("Because.", encoding="utf-8")

        result = self.run_main(
            "reply", str(self.directory), "--id", "m9", "--file", str(reply_path)
        )

        self.assertEqual(result.exit_status, 1)

    def test_should_print_closed_when_waiting_without_server(self) -> None:
        result = self.run_main("wait", str(self.directory))

        self.assertEqual(json.loads(result.output)["status"], "closed")

    def test_should_name_the_next_wait_command_with_the_messages(self) -> None:
        self.add(QUESTION_KIND)

        result = self.run_main("wait", str(self.directory))

        self.assertTrue(json.loads(result.output)["next_command"].endswith(f"serve_walkthrough.py wait {self.directory.resolve()}"))

    def test_should_exit_with_gone_status_when_server_died(self) -> None:
        (self.directory / SERVER_INFO_NAME).write_text(json.dumps({"pid": start_and_reap()}), encoding="utf-8")

        result = self.run_main("wait", str(self.directory))

        self.assertEqual(result.exit_status, SERVER_GONE_EXIT_STATUS)


class ServeProcessTest(DirectoryTestCase):
    def start_serving(self) -> subprocess.Popen[bytes]:
        (self.directory / HTML_REPORT_NAME).write_text("<p>page</p>", encoding="utf-8")
        script = pathlib.Path(serve_walkthrough.__file__)
        process = subprocess.Popen(
            [sys.executable, str(script), "serve", str(self.directory)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 10
        while not (self.directory / SERVER_INFO_NAME).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not (self.directory / SERVER_INFO_NAME).exists():
            self.fail("serve did not write server.json within 10 seconds")
        return process

    def test_should_remove_server_info_when_terminated(self) -> None:
        process = self.start_serving()

        process.send_signal(signal.SIGTERM)
        process.wait(timeout=10)

        self.assertFalse((self.directory / SERVER_INFO_NAME).exists())



class DetachTest(DirectoryTestCase):
    def run_detached(self) -> subprocess.CompletedProcess[str]:
        script = pathlib.Path(serve_walkthrough.__file__)
        return subprocess.run(
            [sys.executable, str(script), "serve", str(self.directory), "--detach"],
            capture_output=True, text=True, timeout=30,
        )

    def stop_detached_server(self) -> None:
        info_path = self.directory / SERVER_INFO_NAME
        if info_path.exists():
            with contextlib.suppress(OSError):
                os.kill(json.loads(info_path.read_text(encoding="utf-8"))["pid"], signal.SIGTERM)

    def test_should_return_while_the_server_keeps_serving(self) -> None:
        (self.directory / HTML_REPORT_NAME).write_text("<p>page</p>", encoding="utf-8")
        self.addCleanup(self.stop_detached_server)

        self.run_detached()

        self.assertTrue(serve_walkthrough.is_server_running(self.directory))

    def test_should_print_the_url_of_the_detached_server(self) -> None:
        (self.directory / HTML_REPORT_NAME).write_text("<p>page</p>", encoding="utf-8")
        self.addCleanup(self.stop_detached_server)

        result = self.run_detached()

        self.assertRegex(result.stdout, r"serving http://127\.0\.0\.1:\d+/")

    def test_should_reuse_a_server_that_is_already_running(self) -> None:
        (self.directory / SERVER_INFO_NAME).write_text(
            json.dumps({"url": "http://127.0.0.1:1234/", "pid": os.getpid()}), encoding="utf-8"
        )

        result = self.run_detached()

        self.assertIn("serving http://127.0.0.1:1234/", result.stdout)

    def test_should_fail_when_the_server_cannot_start(self) -> None:
        result = self.run_detached()

        self.assertEqual(result.returncode, 1)


if __name__ == "__main__":
    unittest.main()
