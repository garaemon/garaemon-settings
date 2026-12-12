"""Tests for narrowing parsed JSON to typed values.

Run with: uv run --project <skill_dir> -m unittest discover -s scripts -t scripts
"""

from __future__ import annotations

import unittest

from json_value import (
    read_object_list,
    read_optional_integer,
    read_optional_text,
    read_required_text,
    require_object,
)


class RequireObjectTest(unittest.TestCase):
    def test_should_return_an_object(self) -> None:
        self.assertEqual(require_object({"a": 1}, "the body"), {"a": 1})

    def test_should_name_the_value_that_is_not_an_object(self) -> None:
        with self.assertRaisesRegex(ValueError, "the body must be a JSON object"):
            require_object([1], "the body")


class ReadOptionalTextTest(unittest.TestCase):
    def test_should_return_none_for_a_missing_key(self) -> None:
        self.assertIsNone(read_optional_text({}, "path"))

    def test_should_return_the_text(self) -> None:
        self.assertEqual(read_optional_text({"path": "a.py"}, "path"), "a.py")

    def test_should_refuse_a_number(self) -> None:
        with self.assertRaisesRegex(ValueError, '"path" must be a string'):
            read_optional_text({"path": 3}, "path")


class ReadOptionalIntegerTest(unittest.TestCase):
    def test_should_return_none_for_null(self) -> None:
        self.assertIsNone(read_optional_integer({"line": None}, "line"))

    def test_should_return_the_integer(self) -> None:
        self.assertEqual(read_optional_integer({"line": 4}, "line"), 4)

    def test_should_refuse_a_boolean(self) -> None:
        with self.assertRaisesRegex(ValueError, '"line" must be an integer'):
            read_optional_integer({"line": True}, "line")


class ReadRequiredTextTest(unittest.TestCase):
    def test_should_return_the_text(self) -> None:
        self.assertEqual(read_required_text({"title": "T"}, "title"), "T")

    def test_should_refuse_a_missing_key(self) -> None:
        with self.assertRaisesRegex(ValueError, '"title" must be a string'):
            read_required_text({}, "title")


class ReadObjectListTest(unittest.TestCase):
    def test_should_return_the_objects(self) -> None:
        self.assertEqual(read_object_list({"items": [{"a": 1}]}, "items"), [{"a": 1}])

    def test_should_refuse_a_list_holding_a_number(self) -> None:
        with self.assertRaisesRegex(ValueError, '"items" must be a list of objects'):
            read_object_list({"items": [1]}, "items")


if __name__ == "__main__":
    unittest.main()
