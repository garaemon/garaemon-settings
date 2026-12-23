"""Tests for the record of what the user decided about each finding.

Run with: uv run --project <skill_dir> -m unittest discover -s scripts -t scripts
"""

from __future__ import annotations

import contextlib
import io
import json
import pathlib
import shutil
import tempfile
import unittest
from pathlib import PurePosixPath

from json_value import JsonObject, read_object_list, read_required_text, require_object
from render_review import check_review
from review_decisions import (
    DROP_FINDING_TEXT,
    INITIAL_REVIEW_NAME,
    AddedFinding,
    DroppedFinding,
    KeptFinding,
    RevisedFinding,
    UserRemark,
    WithdrawnFinding,
    collect_decisions,
    snapshot_initial_review,
)
from review_server import SessionInfo, main, write_session_file
from serve_walkthrough import COMMENT_KIND, FINISH_KIND, append_message, retract_comment, write_reply

OFF_BY_ONE: JsonObject = {"id": "5-1", "title": "Off by one", "path": "app.py", "line": 2, "body": "Use `<=`."}
MISSING_TEST: JsonObject = {"id": "6-1", "title": "No test", "path": "app.py", "line": 4, "body": "Add a test."}


def build_review(*findings: JsonObject) -> JsonObject:
    return {
        "title": "Code Review: retry uploads",
        "categories": [{"number": 5, "name": "Logic / Correctness", "findings": list(findings)}],
    }


class DecisionTestCase(unittest.TestCase):
    """A session directory whose review.json starts with two findings."""

    def setUp(self) -> None:
        self.directory = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.directory)
        self.review_path = self.directory / "review.json"
        self.write_review(build_review(OFF_BY_ONE, MISSING_TEST))
        snapshot_initial_review(self.directory, self.review_path)

    def write_review(self, review: JsonObject) -> None:
        self.review_path.write_text(json.dumps(review), encoding="utf-8")

    def send_comment(self, text: str, finding: str | None = None, path: str | None = None,
                     line: int | None = None) -> str:
        comment = append_message(self.directory, kind=COMMENT_KIND, text=text, finding=finding,
                                 path=path, line=line)
        append_message(self.directory, kind=FINISH_KIND, text="")
        return comment.id


class SnapshotInitialReviewTest(DecisionTestCase):
    def test_should_copy_the_review_into_the_session(self) -> None:
        self.assertTrue((self.directory / INITIAL_REVIEW_NAME).is_file())

    def test_should_keep_the_first_snapshot_when_served_again(self) -> None:
        self.write_review(build_review(OFF_BY_ONE))
        snapshot_initial_review(self.directory, self.review_path)
        initial = json.loads((self.directory / INITIAL_REVIEW_NAME).read_text(encoding="utf-8"))
        self.assertEqual(len(initial["categories"][0]["findings"]), 2)


class CollectDecisionsTest(DecisionTestCase):
    def test_should_report_nothing_when_the_user_changed_nothing(self) -> None:
        self.assertEqual(collect_decisions(self.directory, self.review_path), ())

    def test_should_report_a_dropped_finding_with_its_original_body(self) -> None:
        self.send_comment(DROP_FINDING_TEXT, finding="5-1")
        self.write_review(build_review(MISSING_TEST))
        decision = collect_decisions(self.directory, self.review_path)[0]
        assert isinstance(decision, DroppedFinding)
        self.assertEqual(decision.finding.body, "Use `<=`.")

    def test_should_report_only_the_drop_when_the_remaining_review_passes_the_check(self) -> None:
        # The check once demanded ids without gaps, so Claude renumbered 5-2
        # to 5-1 after a drop, and the decisions compared unrelated findings.
        leaked_handle: JsonObject = {**OFF_BY_ONE, "id": "5-2", "title": "Leaked handle"}
        self.write_review(build_review(OFF_BY_ONE, leaked_handle))
        (self.directory / INITIAL_REVIEW_NAME).unlink()
        snapshot_initial_review(self.directory, self.review_path)
        (self.directory / "app.py").write_text("x\n" * 10, encoding="utf-8")
        self.send_comment(DROP_FINDING_TEXT, finding="5-1")
        remaining_review = build_review(leaked_handle)

        self.write_review(remaining_review)

        self.assertEqual(check_review(remaining_review, self.directory), [])
        kinds = [decision.kind for decision in collect_decisions(self.directory, self.review_path)]
        self.assertEqual(kinds, ["dropped"])

    def test_should_name_the_category_of_a_dropped_finding(self) -> None:
        self.send_comment(DROP_FINDING_TEXT, finding="5-1")
        self.write_review(build_review(MISSING_TEST))
        decision = collect_decisions(self.directory, self.review_path)[0]
        assert isinstance(decision, DroppedFinding)
        self.assertEqual(decision.finding.category, "Logic / Correctness")

    def test_should_keep_the_path_of_a_dropped_finding_as_a_posix_path(self) -> None:
        self.send_comment(DROP_FINDING_TEXT, finding="5-1")
        self.write_review(build_review(MISSING_TEST))
        decision = collect_decisions(self.directory, self.review_path)[0]
        assert isinstance(decision, DroppedFinding)
        self.assertEqual(decision.finding.path, PurePosixPath("app.py"))

    def test_should_attach_the_reply_to_the_exchange(self) -> None:
        comment_id = self.send_comment(DROP_FINDING_TEXT, finding="5-1")
        write_reply(self.directory, comment_id, "Dropped.")
        self.write_review(build_review(MISSING_TEST))
        decision = collect_decisions(self.directory, self.review_path)[0]
        assert isinstance(decision, DroppedFinding)
        self.assertEqual(decision.exchanges[0].reply, "Dropped.")

    def test_should_report_a_finding_removed_after_a_dispute_as_withdrawn(self) -> None:
        self.send_comment("The caller already checks this.", finding="5-1")
        self.write_review(build_review(MISSING_TEST))
        self.assertIsInstance(collect_decisions(self.directory, self.review_path)[0], WithdrawnFinding)

    def test_should_report_a_rewritten_finding_with_both_versions(self) -> None:
        self.send_comment("Only line 2 matters.", finding="5-1")
        self.write_review(build_review({**OFF_BY_ONE, "body": "Use `<=` on line 2 only."}, MISSING_TEST))
        decision = collect_decisions(self.directory, self.review_path)[0]
        assert isinstance(decision, RevisedFinding)
        self.assertEqual((decision.before.body, decision.after.body), ("Use `<=`.", "Use `<=` on line 2 only."))

    def test_should_report_a_discussed_finding_left_unchanged_as_kept(self) -> None:
        self.send_comment("Is this really a bug?", finding="5-1")
        self.assertIsInstance(collect_decisions(self.directory, self.review_path)[0], KeptFinding)

    def test_should_report_a_finding_the_user_asked_for_as_added(self) -> None:
        added: JsonObject = {"id": "5-2", "title": "Leaked handle", "path": "app.py", "line": 7, "body": "Close it."}
        self.write_review(build_review(OFF_BY_ONE, MISSING_TEST, added))
        decision = collect_decisions(self.directory, self.review_path)[0]
        assert isinstance(decision, AddedFinding)
        self.assertEqual(decision.finding.id, "5-2")

    def test_should_report_a_comment_on_a_diff_line_as_a_remark(self) -> None:
        self.send_comment("This leaks the handle.", path="app.py", line=7)
        decision = collect_decisions(self.directory, self.review_path)[0]
        assert isinstance(decision, UserRemark)
        self.assertEqual((decision.path, decision.line), (PurePosixPath("app.py"), 7))

    def test_should_skip_a_comment_the_user_retracted(self) -> None:
        comment = append_message(self.directory, kind=COMMENT_KIND, text="Hmm.", finding="5-1")
        retract_comment(self.directory, comment.id)
        self.assertEqual(collect_decisions(self.directory, self.review_path), ())

    def test_should_skip_a_comment_the_user_has_not_sent_yet(self) -> None:
        append_message(self.directory, kind=COMMENT_KIND, text="Hmm.", finding="5-1")
        self.assertEqual(collect_decisions(self.directory, self.review_path), ())

    def test_should_refuse_a_session_without_an_initial_snapshot(self) -> None:
        (self.directory / INITIAL_REVIEW_NAME).unlink()
        with self.assertRaises(ValueError):
            collect_decisions(self.directory, self.review_path)


class DecisionsCommandTest(DecisionTestCase):
    def setUp(self) -> None:
        super().setUp()
        session = SessionInfo(review_path=self.review_path, base="main", head="HEAD", pull_request=None)
        write_session_file(self.directory, session)

    def run_decisions(self) -> JsonObject:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = main(["decisions", str(self.directory)])
        self.assertEqual(status, 0)
        return require_object(json.loads(output.getvalue()), "the output")

    def test_should_print_each_decision_with_its_kind(self) -> None:
        self.send_comment(DROP_FINDING_TEXT, finding="5-1")
        self.write_review(build_review(MISSING_TEST))
        decisions = read_object_list(self.run_decisions(), "decisions")
        self.assertEqual(read_required_text(decisions[0], "kind"), "dropped")

    def test_should_print_the_path_of_a_finding_as_text(self) -> None:
        self.send_comment(DROP_FINDING_TEXT, finding="5-1")
        self.write_review(build_review(MISSING_TEST))
        decisions = read_object_list(self.run_decisions(), "decisions")
        finding = require_object(decisions[0]["finding"], "the finding")
        self.assertEqual(read_required_text(finding, "path"), "app.py")


if __name__ == "__main__":
    unittest.main()
