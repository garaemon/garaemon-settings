"""Tests for reading and printing the pull request description.

Run with: python3 -m unittest discover -s scripts
"""

from __future__ import annotations

import contextlib
import io
import unittest
from typing import Any
from unittest import mock

import gather_review_context
from gather_review_context import read_pull_request, report_pull_request_description


def build_rest_pull_request(body: str | None) -> dict[str, Any]:
    """Return a REST pull request object with the given description body."""
    return {
        "number": 12,
        "html_url": "https://example/12",
        "title": "Add color picker",
        "body": body,
        "base": {"ref": "main", "repo": {"full_name": "owner/repo"}},
    }


def read_with_rest_response(response: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return read_pull_request's result when the REST lookup yields response."""
    with mock.patch.object(
        gather_review_context, "read_open_pull_request", lambda: response
    ):
        return read_pull_request()


def capture_report(pull_request: dict[str, Any] | None) -> str:
    """Return what report_pull_request_description prints."""
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        report_pull_request_description(pull_request)
    return output.getvalue()


class ReadPullRequestDescriptionTest(unittest.TestCase):
    """read_pull_request carries the title and body of the pull request."""

    def test_should_keep_the_title(self) -> None:
        pull_request = read_with_rest_response(build_rest_pull_request("Body"))
        self.assertEqual(pull_request and pull_request["title"], "Add color picker")

    def test_should_keep_the_body(self) -> None:
        pull_request = read_with_rest_response(build_rest_pull_request("Body"))
        self.assertEqual(pull_request and pull_request["body"], "Body")

    def test_should_turn_a_null_body_into_an_empty_string(self) -> None:
        # GitHub returns null, not "", for a pull request opened with no body.
        pull_request = read_with_rest_response(build_rest_pull_request(None))
        self.assertEqual(pull_request and pull_request["body"], "")


class ReportPullRequestDescriptionTest(unittest.TestCase):
    """report_pull_request_description prints the description to review."""

    def build_pull_request(self, body: str) -> dict[str, Any]:
        """Return a pull request as read_pull_request shapes it."""
        return {"number": 12, "title": "Add color picker", "body": body}

    def test_should_print_the_title(self) -> None:
        output = capture_report(self.build_pull_request("Body"))
        self.assertIn("title:         Add color picker", output)

    def test_should_print_the_body_verbatim(self) -> None:
        output = capture_report(self.build_pull_request("## Summary\n- item"))
        self.assertIn("## Summary\n- item", output)

    def test_should_flag_an_empty_body(self) -> None:
        output = capture_report(self.build_pull_request("  \n"))
        self.assertIn("(empty)", output)

    def test_should_print_nothing_without_a_pull_request(self) -> None:
        self.assertEqual(capture_report(None), "")


if __name__ == "__main__":
    unittest.main()
