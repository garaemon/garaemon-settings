"""Tests for the shape checks of walkthrough.json.

Run with: uv run --project <skill_dir> -m unittest discover -s scripts -t scripts
"""

from __future__ import annotations

import copy
import unittest
from typing import Any

from walkthrough_schema import MAX_POINT_COUNT, MAX_SUMMARY_LENGTH, validate_walkthrough
from walkthrough_test_fixtures import build_sample_walkthrough


def build_point(point_id: str) -> dict[str, Any]:
    return {"id": point_id, "title": f"Point {point_id}", "text": "Text."}


class ValidateTopLevelTest(unittest.TestCase):
    def test_should_accept_complete_walkthrough(self) -> None:
        validate_walkthrough(build_sample_walkthrough())

    def test_should_accept_walkthrough_without_diagram(self) -> None:
        walkthrough = build_sample_walkthrough()
        del walkthrough["approach"]["diagram"]

        validate_walkthrough(walkthrough)

    def test_should_reject_walkthrough_without_summary(self) -> None:
        walkthrough = build_sample_walkthrough()
        del walkthrough["summary"]

        with self.assertRaisesRegex(ValueError, "summary"):
            validate_walkthrough(walkthrough)

    def test_should_reject_summary_longer_than_limit(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["summary"] = "x" * (MAX_SUMMARY_LENGTH + 1)

        with self.assertRaisesRegex(ValueError, "summary"):
            validate_walkthrough(walkthrough)

    def test_should_reject_summary_spanning_lines(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["summary"] = "First line.\nSecond line."

        with self.assertRaisesRegex(ValueError, "summary"):
            validate_walkthrough(walkthrough)

    def test_should_reject_motivation_given_as_string(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["motivation"] = "The upstream API fails."

        with self.assertRaisesRegex(ValueError, "motivation"):
            validate_walkthrough(walkthrough)

    def test_should_reject_blank_motivation_text(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["motivation"]["text"] = "  "

        with self.assertRaisesRegex(ValueError, "motivation"):
            validate_walkthrough(walkthrough)


class ValidateApproachTest(unittest.TestCase):
    def test_should_reject_approach_given_as_string(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["approach"] = "Raise the limit."

        with self.assertRaisesRegex(ValueError, "approach"):
            validate_walkthrough(walkthrough)

    def test_should_reject_blank_approach_summary(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["approach"]["summary"] = ""

        with self.assertRaisesRegex(ValueError, "summary"):
            validate_walkthrough(walkthrough)

    def test_should_reject_approach_without_points(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["approach"]["points"] = []

        with self.assertRaisesRegex(ValueError, "points"):
            validate_walkthrough(walkthrough)

    def test_should_reject_point_id_with_uppercase(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["approach"]["points"][0]["id"] = "Raise"

        with self.assertRaisesRegex(ValueError, "id"):
            validate_walkthrough(walkthrough)

    def test_should_reject_duplicate_point_id(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["approach"]["points"][1]["id"] = "raise"

        with self.assertRaisesRegex(ValueError, "twice"):
            validate_walkthrough(walkthrough)

    def test_should_reject_more_points_than_colors(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["approach"]["points"] = [
            build_point(f"p{index}") for index in range(MAX_POINT_COUNT + 1)
        ]

        with self.assertRaisesRegex(ValueError, "at most"):
            validate_walkthrough(walkthrough)

    def test_should_reject_point_without_title(self) -> None:
        walkthrough = build_sample_walkthrough()
        del walkthrough["approach"]["points"][0]["title"]

        with self.assertRaisesRegex(ValueError, "title"):
            validate_walkthrough(walkthrough)

    def test_should_reject_point_no_step_implements(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["points"] = ["raise"]

        with self.assertRaisesRegex(ValueError, "reuse"):
            validate_walkthrough(walkthrough)

    def test_should_reject_invalid_diagram(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["approach"]["diagram"]["edges"][0]["to"] = "missing"

        with self.assertRaisesRegex(ValueError, "missing"):
            validate_walkthrough(walkthrough)


class ValidateStepTest(unittest.TestCase):
    def test_should_reject_step_without_points(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["points"] = []

        with self.assertRaisesRegex(ValueError, "points"):
            validate_walkthrough(walkthrough)

    def test_should_reject_step_naming_unknown_point(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["points"].append("ghost")

        with self.assertRaisesRegex(ValueError, "ghost"):
            validate_walkthrough(walkthrough)

    def test_should_reject_step_naming_point_twice(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["points"].append("raise")

        with self.assertRaisesRegex(ValueError, "twice"):
            validate_walkthrough(walkthrough)

    def test_should_accept_excerpt_naming_a_subset_of_step_points(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"][0]["points"] = ["reuse"]

        validate_walkthrough(walkthrough)

    def test_should_reject_excerpt_point_its_step_does_not_name(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["points"] = ["raise"]
        walkthrough["steps"].append(copy.deepcopy(walkthrough["steps"][0]))
        walkthrough["steps"][1]["points"] = ["reuse"]
        walkthrough["steps"][0]["excerpts"][0]["points"] = ["reuse"]

        with self.assertRaisesRegex(ValueError, "reuse"):
            validate_walkthrough(walkthrough)

    def test_should_reject_excerpt_with_empty_points(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"][0]["points"] = []

        with self.assertRaisesRegex(ValueError, "points"):
            validate_walkthrough(walkthrough)

    def test_should_accept_note_naming_one_excerpt_point(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"][0]["notes"][0]["points"] = ["raise"]

        validate_walkthrough(walkthrough)

    def test_should_reject_note_point_its_excerpt_does_not_name(self) -> None:
        walkthrough = build_sample_walkthrough()
        excerpt = walkthrough["steps"][0]["excerpts"][0]
        excerpt["points"] = ["raise"]
        excerpt["notes"][0]["points"] = ["reuse"]

        with self.assertRaisesRegex(ValueError, "reuse"):
            validate_walkthrough(walkthrough)

    def test_should_reject_step_without_excerpts(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"] = []

        with self.assertRaisesRegex(ValueError, "excerpts"):
            validate_walkthrough(walkthrough)

    def test_should_reject_note_without_answer(self) -> None:
        walkthrough = build_sample_walkthrough()
        del walkthrough["steps"][0]["excerpts"][0]["notes"][0]["answer"]

        with self.assertRaisesRegex(ValueError, "answer"):
            validate_walkthrough(walkthrough)

    def test_should_reject_non_integer_line(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["excerpts"][0]["start_line"] = "1"

        with self.assertRaisesRegex(ValueError, "start_line"):
            validate_walkthrough(walkthrough)


class ValidateFiguresTest(unittest.TestCase):
    def test_should_accept_figures_on_motivation_point_and_step(self) -> None:
        walkthrough = build_sample_walkthrough()
        figure = {"path": "shot.png", "caption": "Headings after the change."}
        walkthrough["motivation"]["figures"] = [figure]
        walkthrough["approach"]["points"][0]["figures"] = [figure]
        walkthrough["steps"][0]["figures"] = [figure]

        validate_walkthrough(walkthrough)

    def test_should_reject_figure_without_caption(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["steps"][0]["figures"] = [{"path": "shot.png"}]

        with self.assertRaisesRegex(ValueError, "caption"):
            validate_walkthrough(walkthrough)

    def test_should_reject_figures_that_are_not_a_list(self) -> None:
        walkthrough = build_sample_walkthrough()
        walkthrough["motivation"]["figures"] = {"path": "shot.png", "caption": "x"}

        with self.assertRaisesRegex(ValueError, "figures"):
            validate_walkthrough(walkthrough)


if __name__ == "__main__":
    unittest.main()
