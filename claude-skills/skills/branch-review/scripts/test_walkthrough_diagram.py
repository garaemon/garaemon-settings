"""Tests for checking and drawing the approach flowchart.

Run with: uv run --project <skill_dir> -m unittest discover -s scripts -t scripts
"""

from __future__ import annotations

import re
import unittest
from typing import Any

from walkthrough_diagram import (
    MAX_EDGE_LABEL_UNITS,
    Box,
    Point,
    layout_diagram,
    measure_text_units,
    plan_edge_route,
    render_diagram_svg,
    validate_diagram,
    wrap_label,
)
from walkthrough_test_fixtures import build_sample_diagram

POINT_IDS = frozenset({"raise", "reuse"})
TONE_BY_POINT = {"raise": "tone-1", "reuse": "tone-2"}


def build_node(node_id: str, column: int, row: int) -> dict[str, Any]:
    return {"id": node_id, "label": node_id, "column": column, "row": row}


def build_grid_diagram(cells: dict[str, tuple[int, int]], edges: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "caption": "Grid.",
        "nodes": [build_node(node_id, column, row) for node_id, (column, row) in cells.items()],
        "edges": [
            {"from": source, "to": target, "label": "label " + "x" * 12}
            for source, target in edges
        ],
    }


def find_plan_kind(cells: dict[str, tuple[int, int]], source: str, target: str) -> str:
    diagram = build_grid_diagram(cells, [(source, target)])
    nodes = {node["id"]: node for node in diagram["nodes"]}
    return plan_edge_route(nodes[source], nodes[target], nodes.values()).kind


def is_intersecting(first: Box, second: Box) -> bool:
    return (
        first.left < second.right
        and second.left < first.right
        and first.top < second.bottom
        and second.top < first.bottom
    )


def build_segment_box(start: Point, end: Point) -> Box:
    left, right = sorted((start.x, end.x))
    top, bottom = sorted((start.y, end.y))
    return Box(left=left - 0.5, top=top - 0.5, right=right + 0.5, bottom=bottom + 0.5)


# Every node sits in a 3x3 grid with a hole in the middle row, and edges cover
# each routing case: straight, detours around a node, elbows, and channels.
CROWDED_CELLS = {
    "a": (0, 0), "b": (1, 0), "c": (2, 0),
    "d": (0, 1), "f": (2, 1),
    "g": (0, 2), "h": (1, 2), "i": (2, 2),
}
CROWDED_EDGES = [
    ("a", "b"), ("a", "c"), ("a", "g"), ("a", "i"), ("d", "f"),
    ("b", "h"), ("c", "g"), ("g", "c"), ("i", "a"), ("h", "f"),
]


class ValidateDiagramTest(unittest.TestCase):
    def test_should_accept_sample_diagram(self) -> None:
        validate_diagram(build_sample_diagram(), POINT_IDS, "diagram")

    def test_should_reject_blank_caption(self) -> None:
        diagram = build_sample_diagram()
        diagram["caption"] = " "

        with self.assertRaisesRegex(ValueError, "caption"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_diagram_without_nodes(self) -> None:
        diagram = build_sample_diagram()
        diagram["nodes"] = []
        diagram["edges"] = []

        with self.assertRaisesRegex(ValueError, "nodes"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_duplicate_node_id(self) -> None:
        diagram = build_sample_diagram()
        diagram["nodes"][1]["id"] = "limit"

        with self.assertRaisesRegex(ValueError, "twice"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_two_nodes_in_one_cell(self) -> None:
        diagram = build_sample_diagram()
        diagram["nodes"][2].update(column=0, row=0)

        with self.assertRaisesRegex(ValueError, "same cell"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_column_out_of_range(self) -> None:
        diagram = build_sample_diagram()
        diagram["nodes"][0]["column"] = 9

        with self.assertRaisesRegex(ValueError, "column"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_negative_row(self) -> None:
        diagram = build_sample_diagram()
        diagram["nodes"][0]["row"] = -1

        with self.assertRaisesRegex(ValueError, "row"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_label_needing_three_lines(self) -> None:
        diagram = build_sample_diagram()
        diagram["nodes"][0]["label"] = "word " * 20

        with self.assertRaisesRegex(ValueError, "label"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_node_with_unknown_point(self) -> None:
        diagram = build_sample_diagram()
        diagram["nodes"][0]["point"] = "ghost"

        with self.assertRaisesRegex(ValueError, "ghost"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_edge_to_unknown_node(self) -> None:
        diagram = build_sample_diagram()
        diagram["edges"][0]["to"] = "missing"

        with self.assertRaisesRegex(ValueError, "missing"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_edge_from_node_to_itself(self) -> None:
        diagram = build_sample_diagram()
        diagram["edges"][0]["to"] = "limit"

        with self.assertRaisesRegex(ValueError, "itself"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_repeated_edge(self) -> None:
        diagram = build_sample_diagram()
        diagram["edges"].append({"from": "limit", "to": "retries"})

        with self.assertRaisesRegex(ValueError, "merge them into one edge"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_edge_back_along_another_edge(self) -> None:
        diagram = build_sample_diagram()
        diagram["edges"].append({"from": "retries", "to": "limit", "label": "reply"})

        with self.assertRaisesRegex(ValueError, "merge them into one edge"):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_edges_of_other_nodes_drawn_along_one_line(self) -> None:
        cells = {"a": (0, 0), "b": (1, 0), "c": (2, 0), "d": (3, 0)}
        diagram = build_grid_diagram(cells, [("a", "c"), ("b", "d")])

        with self.assertRaisesRegex(ValueError, '"a -> c" and "b -> d"'):
            validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_accept_edges_of_other_nodes_in_separate_gaps(self) -> None:
        cells = {"a": (0, 0), "b": (1, 0), "c": (2, 0), "d": (3, 0)}
        diagram = build_grid_diagram(cells, [("a", "b"), ("c", "d")])

        validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_accept_edges_that_fan_out_from_one_node(self) -> None:
        cells = {"a": (0, 0), "b": (2, 0), "c": (2, 1)}
        diagram = build_grid_diagram(cells, [("a", "b"), ("a", "c")])

        validate_diagram(diagram, POINT_IDS, "diagram")

    def test_should_reject_edge_label_too_long(self) -> None:
        diagram = build_sample_diagram()
        diagram["edges"][0]["label"] = "x" * (MAX_EDGE_LABEL_UNITS + 1)

        with self.assertRaisesRegex(ValueError, "label"):
            validate_diagram(diagram, POINT_IDS, "diagram")


class MeasureTextTest(unittest.TestCase):
    def test_should_count_wide_characters_twice(self) -> None:
        self.assertEqual(measure_text_units("ab\u898b\u51fa"), 6)

    def test_should_keep_short_label_on_one_line(self) -> None:
        self.assertEqual(wrap_label("limit = 3", 18), ["limit = 3"])

    def test_should_wrap_label_at_space(self) -> None:
        self.assertEqual(
            wrap_label("modus-themes-heading-N theme face", 22),
            ["modus-themes-heading-N", "theme face"],
        )

    def test_should_prefer_space_over_hyphen_when_wrapping(self) -> None:
        self.assertEqual(wrap_label("load-theme ef-elea-dark", 18), ["load-theme", "ef-elea-dark"])

    def test_should_wrap_long_word_after_hyphen(self) -> None:
        self.assertEqual(
            wrap_label("ef-themes-headings-alist-value", 22),
            ["ef-themes-headings-", "alist-value"],
        )

    def test_should_break_wide_text_between_characters(self) -> None:
        lines = wrap_label("\u898b" * 14, 22)

        self.assertEqual([len(line) for line in lines], [11, 3])


class PlanEdgeRouteTest(unittest.TestCase):
    def test_should_draw_adjacent_cells_in_a_row_straight(self) -> None:
        self.assertEqual(find_plan_kind({"a": (0, 0), "b": (1, 0)}, "a", "b"), "straight")

    def test_should_draw_free_column_straight(self) -> None:
        self.assertEqual(find_plan_kind({"a": (0, 0), "b": (0, 2)}, "a", "b"), "straight")

    def test_should_detour_above_row_when_a_node_blocks_it(self) -> None:
        cells = {"a": (0, 0), "b": (1, 0), "c": (2, 0)}

        self.assertEqual(find_plan_kind(cells, "a", "c"), "detour-row")

    def test_should_detour_beside_column_when_a_node_blocks_it(self) -> None:
        cells = {"a": (0, 0), "b": (0, 1), "c": (0, 2)}

        self.assertEqual(find_plan_kind(cells, "a", "c"), "detour-column")

    def test_should_bend_once_for_diagonal_neighbor(self) -> None:
        self.assertEqual(find_plan_kind({"a": (0, 0), "b": (1, 1)}, "a", "b"), "elbow-horizontal")

    def test_should_leave_vertically_when_row_is_blocked(self) -> None:
        cells = {"a": (0, 0), "b": (1, 0), "c": (2, 2)}

        self.assertEqual(find_plan_kind(cells, "a", "c"), "elbow-vertical")

    def test_should_use_channels_when_row_and_column_are_blocked(self) -> None:
        cells = {"a": (0, 0), "b": (1, 0), "c": (0, 1), "d": (2, 2)}

        self.assertEqual(find_plan_kind(cells, "a", "d"), "channel")


class LayoutDiagramTest(unittest.TestCase):
    def test_should_start_straight_edge_at_source_right_side(self) -> None:
        layout = layout_diagram(build_grid_diagram({"a": (0, 0), "b": (1, 0)}, [("a", "b")]))

        self.assertEqual(layout.edges[0].points[0].x, layout.nodes[0].box.right)

    def test_should_end_straight_edge_at_target_left_side(self) -> None:
        layout = layout_diagram(build_grid_diagram({"a": (0, 0), "b": (1, 0)}, [("a", "b")]))

        self.assertEqual(layout.edges[0].points[-1].x, layout.nodes[1].box.left)

    def test_should_widen_gap_to_fit_edge_label(self) -> None:
        layout = layout_diagram(build_grid_diagram({"a": (0, 0), "b": (1, 0)}, [("a", "b")]))
        gap = layout.nodes[1].box.left - layout.nodes[0].box.right

        label_box = layout.edges[0].label_box
        assert label_box is not None
        self.assertGreaterEqual(gap, label_box.right - label_box.left)

    def test_should_keep_every_label_off_every_node(self) -> None:
        layout = layout_diagram(build_grid_diagram(CROWDED_CELLS, CROWDED_EDGES))

        overlaps = [
            (edge.source_id, edge.target_id, node.node_id)
            for edge in layout.edges
            for node in layout.nodes
            if edge.label_box is not None and is_intersecting(edge.label_box, node.box)
        ]

        self.assertEqual(overlaps, [])

    def test_should_route_no_edge_through_another_node(self) -> None:
        layout = layout_diagram(build_grid_diagram(CROWDED_CELLS, CROWDED_EDGES))

        crossings = [
            (edge.source_id, edge.target_id, node.node_id)
            for edge in layout.edges
            for node in layout.nodes
            if node.node_id not in (edge.source_id, edge.target_id)
            for start, end in zip(edge.points, edge.points[1:])
            if is_intersecting(build_segment_box(start, end), node.box)
        ]

        self.assertEqual(crossings, [])

    def test_should_route_edge_around_node_between_its_ends_on_one_row(self) -> None:
        layout = layout_diagram(build_grid_diagram({"a": (0, 0), "b": (1, 0), "c": (2, 0)}, [("a", "c")]))
        middle = layout.nodes[1].box

        crossings = [
            (start, end)
            for start, end in zip(layout.edges[0].points, layout.edges[0].points[1:])
            if is_intersecting(build_segment_box(start, end), middle)
        ]

        self.assertEqual(crossings, [])

    def test_should_draw_only_horizontal_and_vertical_segments(self) -> None:
        layout = layout_diagram(build_grid_diagram(CROWDED_CELLS, CROWDED_EDGES))

        diagonal_segments = [
            (start, end)
            for edge in layout.edges
            for start, end in zip(edge.points, edge.points[1:])
            if start.x != end.x and start.y != end.y
        ]

        self.assertEqual(diagonal_segments, [])


class RenderDiagramSvgTest(unittest.TestCase):
    def render(self) -> str:
        return render_diagram_svg(build_sample_diagram(), TONE_BY_POINT)

    def test_should_wrap_svg_in_figure(self) -> None:
        self.assertRegex(self.render(), r"^<figure class=\"diagram\">")

    def test_should_caption_figure(self) -> None:
        self.assertIn("<figcaption>The limit feeds the retry loop.</figcaption>", self.render())

    def test_should_size_svg_by_view_box(self) -> None:
        self.assertRegex(self.render(), r'<svg [^>]*viewBox="0 0 \d+ \d+"')

    def test_should_label_svg_as_group_of_operable_nodes(self) -> None:
        self.assertIn('role="group" aria-label="The limit feeds the retry loop."', self.render())

    def test_should_define_arrowhead_marker(self) -> None:
        self.assertIn('<marker id="diagram-arrow"', self.render())

    def test_should_fill_arrowhead_with_current_color(self) -> None:
        marker = re.search(r"<marker .*?</marker>", self.render(), re.DOTALL)

        self.assertIn('fill="currentColor"', marker.group(0) if marker else "")

    def test_should_point_every_edge_at_the_marker(self) -> None:
        self.assertEqual(self.render().count('marker-end="url(#diagram-arrow)"'), 2)

    def test_should_omit_script_style_and_foreign_object(self) -> None:
        self.assertIsNone(re.search(r"<(script|style|foreignObject)", self.render()))

    def test_should_color_node_by_its_point(self) -> None:
        self.assertIn('<g class="diagram-node tone-1" data-point="raise"', self.render())

    def test_should_make_node_with_point_operable_by_keyboard(self) -> None:
        self.assertIn(
            'data-point="raise" tabindex="0" role="button" aria-label="Idea A: limit = 3"', self.render()
        )

    def test_should_leave_node_without_point_neutral(self) -> None:
        self.assertIn('<g class="diagram-node">', self.render())

    def test_should_render_edge_label(self) -> None:
        self.assertIn(">bounds</text>", self.render())

    def test_should_escape_label_text(self) -> None:
        diagram = build_sample_diagram()
        diagram["nodes"][2]["label"] = "a < b"

        self.assertIn("a &lt; b", render_diagram_svg(diagram, TONE_BY_POINT))

    def test_should_keep_text_between_11_and_13_pixels(self) -> None:
        sizes = {int(size) for size in re.findall(r'font-size="(\d+)"', self.render())}

        self.assertTrue(sizes and all(11 <= size <= 13 for size in sizes), sizes)


if __name__ == "__main__":
    unittest.main()
