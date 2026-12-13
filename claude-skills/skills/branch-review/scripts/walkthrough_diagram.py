"""Check and draw the flowchart of a walkthrough's approach as inline SVG.

The author places every node on a grid, so no layout engine is needed:

    {
      "caption": "The theme reads the heading sizes when it loads.",
      "nodes": [
        {"id": "sizes", "label": "ef-themes-headings", "column": 0, "row": 0,
         "point": "sizes"},
        {"id": "theme", "label": "load-theme", "column": 1, "row": 0}
      ],
      "edges": [{"from": "sizes", "to": "theme", "label": "read at load"}]
    }

Edges run along the gaps between the grid cells ("channels"), so an edge
never crosses a node, and a gap widens until the label written in it fits.
Validation rejects a diagram whose edges would be drawn over each other: a
second edge between the same two nodes, in either direction, or two edges of
unrelated nodes that run along the same stretch of a gap. Edges that share a
node may share a trunk.
Strokes, text and arrowheads use currentColor; the page stylesheet colors a
node through its tone class.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from json_fields import require_objects, require_short_text, require_text, require_unique
from render_review import escape_html

MAX_NODE_COUNT = 16
MAX_COLUMN = 4
MAX_ROW = 7
MAX_CAPTION_LENGTH = 200
NODE_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")

# A unit is the width of one narrow character; a wide (CJK) character takes two.
NODE_LINE_UNITS = 17
MAX_NODE_LINES = 2
MAX_EDGE_LABEL_UNITS = 24

# Pixels in the drawing's own coordinates; the SVG scales down on narrow screens.
NODE_WIDTH = 136
NODE_HEIGHT = 48
NODE_FONT_SIZE = 12
NODE_LINE_HEIGHT = 15
EDGE_FONT_SIZE = 11
EDGE_UNIT_PIXELS = 5.8
LABEL_PADDING_X = 6
LABEL_HEIGHT = 16
COLUMN_GAP = 40
ROW_GAP = 40
MARGIN = 10
# Room left beside a label so the arrow line stays visible on both sides.
LABEL_CLEARANCE = 16
KEY_RADIUS = 8
# Below this scale the 11px labels would shrink under 9.5px, so the drawing
# scrolls sideways instead of shrinking further.
MIN_DRAWING_SCALE = 0.85

BREAK_AFTER_CHARACTERS = " -/_."


@dataclass(frozen=True)
class Point:
    """A position in the drawing, in pixels from the top-left corner."""

    x: float
    y: float


@dataclass(frozen=True)
class Box:
    """An axis-aligned rectangle in the drawing."""

    left: float
    top: float
    right: float
    bottom: float


@dataclass(frozen=True)
class EdgeRoute:
    """How an edge travels between two cells, decided by grid occupancy alone.

    column_channel and row_channel name the gaps the edge runs along: column
    channel k is the vertical gap left of column k, row channel k the
    horizontal gap above row k. label_axis says which of the two holds the
    label.
    """

    kind: str
    column_channel: int | None
    row_channel: int | None
    label_axis: str


@dataclass(frozen=True)
class LaidOutNode:
    """One node with its box and its label already broken into lines."""

    node_id: str
    box: Box
    lines: tuple[str, ...]
    point: str | None


@dataclass(frozen=True)
class LaidOutEdge:
    """One edge as a polyline, with the box its label occupies."""

    source_id: str
    target_id: str
    points: tuple[Point, ...]
    label: str | None
    label_box: Box | None


@dataclass(frozen=True)
class DiagramLayout:
    """Everything needed to draw the diagram."""

    width: float
    height: float
    nodes: tuple[LaidOutNode, ...]
    edges: tuple[LaidOutEdge, ...]


def is_wide_character(character: str) -> bool:
    """Return whether the character takes two columns, as CJK characters do."""
    return unicodedata.east_asian_width(character) in ("W", "F")


def measure_text_units(text: str) -> int:
    """Return the width of the text in narrow-character units."""
    return sum(2 if is_wide_character(character) else 1 for character in text)


def find_break(line: str, next_character: str) -> int:
    """Return where a line may be cut before next_character joins it; 0 when nowhere.

    A cut may fall after a space, a hyphen or similar, and on either side of a
    wide character, which needs no space to separate words. A space in the
    second half of the line wins, so "load-theme ef-elea-dark" splits between
    its words rather than inside "ef-elea-dark".
    """
    space_index = line.rfind(" ") + 1
    if space_index * 2 >= len(line):
        return space_index
    for index in range(len(line), 0, -1):
        before = line[index - 1]
        after = line[index] if index < len(line) else next_character
        if before in BREAK_AFTER_CHARACTERS or is_wide_character(before) or is_wide_character(after):
            return index
    return 0


def wrap_label(label: str, max_units: int) -> list[str]:
    """Return the label broken into lines of at most max_units units."""
    lines: list[str] = []
    current = ""
    for character in label.strip():
        if measure_text_units(current + character) <= max_units:
            current += character
        elif character == " ":
            lines.append(current.rstrip())
            current = ""
        else:
            cut = find_break(current, character)
            lines.append(current[:cut].rstrip() if cut else current)
            current = (current[cut:].lstrip() if cut else "") + character
    if current:
        lines.append(current)
    return lines


def require_grid_index(node: Mapping[str, Any], key: str, limit: int, where: str) -> None:
    """Raise ValueError unless node[key] is an integer from 0 to limit."""
    value = node.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
        raise ValueError(f'{where}: "{key}" must be an integer from 0 to {limit}')


def validate_node(node: Mapping[str, Any], point_ids: frozenset[str], where: str) -> None:
    """Raise ValueError when one node is malformed."""
    node_id = node.get("id")
    if not isinstance(node_id, str) or not NODE_ID_PATTERN.match(node_id):
        raise ValueError(f'{where}: "id" must be 1-32 letters, digits, "_" or "-"')
    require_text(node, "label", where)
    if len(wrap_label(node["label"], NODE_LINE_UNITS)) > MAX_NODE_LINES:
        raise ValueError(
            f'{where}: "label" must fit {MAX_NODE_LINES} lines of {NODE_LINE_UNITS} '
            "characters (a CJK character counts twice); shorten it"
        )
    require_grid_index(node, "column", MAX_COLUMN, where)
    require_grid_index(node, "row", MAX_ROW, where)
    point = node.get("point")
    if point is not None and point not in point_ids:
        raise ValueError(f'{where}: "point" names "{point}", which no approach point has')


def validate_edge(edge: Mapping[str, Any], node_ids: frozenset[str], where: str) -> None:
    """Raise ValueError when one edge is malformed."""
    for key in ("from", "to"):
        node_id = edge.get(key)
        if not isinstance(node_id, str) or node_id not in node_ids:
            raise ValueError(f'{where}: "{key}" names node "{node_id}", which the diagram does not have')
    if edge["from"] == edge["to"]:
        raise ValueError(f"{where}: an edge cannot lead from a node to itself")
    if "label" in edge:
        require_text(edge, "label", where)
        if measure_text_units(edge["label"]) > MAX_EDGE_LABEL_UNITS:
            raise ValueError(
                f'{where}: "label" must be at most {MAX_EDGE_LABEL_UNITS} characters '
                "(a CJK character counts twice)"
            )


def validate_diagram(diagram: Any, point_ids: frozenset[str], where: str) -> None:
    """Raise ValueError naming the first part of the diagram that is malformed."""
    if not isinstance(diagram, dict):
        raise ValueError(f"{where}: the diagram must be an object")
    require_short_text(diagram, "caption", where, MAX_CAPTION_LENGTH)
    nodes = require_objects(diagram, "nodes", where)
    if not 1 <= len(nodes) <= MAX_NODE_COUNT:
        raise ValueError(f'{where}: "nodes" must hold 1 to {MAX_NODE_COUNT} nodes')
    for index, node in enumerate(nodes, start=1):
        validate_node(node, point_ids, f"{where}, node {index}")
    require_unique([node["id"] for node in nodes], "node id", where)
    occupied: dict[str, str] = {}
    for node in nodes:
        cell = f"column {node['column']}, row {node['row']}"
        if cell in occupied:
            raise ValueError(f'{where}: nodes "{occupied[cell]}" and "{node["id"]}" share the same cell ({cell})')
        occupied[cell] = node["id"]
    node_ids = frozenset(node["id"] for node in nodes)
    edges = require_objects(diagram, "edges", where)
    for index, edge in enumerate(edges, start=1):
        validate_edge(edge, node_ids, f"{where}, edge {index}")
    # Two edges between one pair of nodes take the same channel, so their lines
    # and labels would be drawn on top of each other.
    node_pairs = {frozenset((edge["from"], edge["to"])) for edge in edges}
    if len(node_pairs) < len(edges):
        raise ValueError(
            f"{where}: two edges join the same pair of nodes; the drawing would overlap "
            "them, so merge them into one edge whose label names both directions"
        )
    check_shared_stretches(layout_diagram(diagram).edges, where)


def measure_overlap(first: tuple[float, float], second: tuple[float, float]) -> float:
    """Return how long two intervals on one line overlap; 0 or less when they do not."""
    return min(max(first), max(second)) - max(min(first), min(second))


def has_shared_stretch(first: LaidOutEdge, second: LaidOutEdge) -> bool:
    """Return whether two edges draw part of one horizontal or vertical line."""
    for first_start, first_end in zip(first.points, first.points[1:]):
        for second_start, second_end in zip(second.points, second.points[1:]):
            on_one_row = first_start.y == first_end.y == second_start.y == second_end.y
            if on_one_row and measure_overlap(
                (first_start.x, first_end.x), (second_start.x, second_end.x)
            ) > 0:
                return True
            on_one_column = first_start.x == first_end.x == second_start.x == second_end.x
            if on_one_column and measure_overlap(
                (first_start.y, first_end.y), (second_start.y, second_end.y)
            ) > 0:
                return True
    return False


def check_shared_stretches(edges: Sequence[LaidOutEdge], where: str) -> None:
    """Raise ValueError when edges of unrelated nodes are drawn along one line.

    Edges that share a node may share a trunk, as a fan-out does; edges that
    share none would leave the reader unable to tell which end leads where.
    """
    for index, first in enumerate(edges):
        for second in edges[index + 1:]:
            shares_node = {first.source_id, first.target_id} & {second.source_id, second.target_id}
            if not shares_node and has_shared_stretch(first, second):
                raise ValueError(
                    f'{where}: edges "{first.source_id} -> {first.target_id}" and '
                    f'"{second.source_id} -> {second.target_id}" run along the same line; '
                    "move a node to another row or column so they take different gaps"
                )


def compute_sign(value: int) -> int:
    """Return -1, 0 or 1 by the sign of value."""
    return (value > 0) - (value < 0)


def is_run_free(cells: frozenset[str], fixed: int, start: int, end: int, along_row: bool) -> bool:
    """Return whether no node sits strictly between start and end on one line."""
    low, high = sorted((start, end))
    return all(
        (f"{index},{fixed}" if along_row else f"{fixed},{index}") not in cells
        for index in range(low + 1, high)
    )


def plan_edge_route(
    source: Mapping[str, Any], target: Mapping[str, Any], nodes: Iterable[Mapping[str, Any]]
) -> EdgeRoute:
    """Return the route of an edge: the simplest shape that passes no other node."""
    cells = frozenset(f"{node['column']},{node['row']}" for node in nodes)
    column, row = source["column"], source["row"]
    column_step = compute_sign(target["column"] - column)
    row_step = compute_sign(target["row"] - row)
    row_is_free = is_run_free(cells, row, column, target["column"], along_row=True)
    column_is_free = is_run_free(cells, column, row, target["row"], along_row=False)
    target_column_channel = target["column"] if column_step > 0 else target["column"] + 1
    target_row_channel = target["row"] if row_step > 0 else target["row"] + 1
    if row_step == 0:
        if row_is_free:
            channel = column + 1 if column_step > 0 else column
            return EdgeRoute("straight", channel, None, "column")
        return EdgeRoute("detour-row", None, row, "row")
    if column_step == 0:
        if column_is_free:
            return EdgeRoute("straight", None, row + 1 if row_step > 0 else row, "row")
        return EdgeRoute("detour-column", column + 1, None, "column")
    if row_is_free:
        return EdgeRoute("elbow-horizontal", target_column_channel, None, "column")
    if column_is_free:
        return EdgeRoute("elbow-vertical", None, target_row_channel, "row")
    source_column_channel = column + 1 if column_step > 0 else column
    return EdgeRoute("channel", source_column_channel, target_row_channel, "row")


def measure_label_width(label: str | None) -> float:
    """Return the drawn width of an edge label with its padding; 0 for no label."""
    if not label:
        return 0.0
    return float(math.ceil(measure_text_units(label) * EDGE_UNIT_PIXELS + 2 * LABEL_PADDING_X))


def measure_channel_sizes(
    count: int, interior_size: float, routes: Sequence[EdgeRoute], labels: Sequence[str | None], axis: str
) -> list[float]:
    """Return the size of each of the count + 1 channels along one axis.

    Margins stay thin unless an edge runs through them; a column channel also
    grows to fit every label written inside it.
    """
    sizes = [interior_size if 0 < index < count else float(MARGIN) for index in range(count + 1)]
    for route, label in zip(routes, labels):
        channel = route.column_channel if axis == "column" else route.row_channel
        if channel is None:
            continue
        sizes[channel] = max(sizes[channel], interior_size)
        if axis == "column" and route.label_axis == "column":
            sizes[channel] = max(sizes[channel], measure_label_width(label) + LABEL_CLEARANCE)
    return sizes


def locate_channel_centers(sizes: Sequence[float], cell_size: float) -> list[float]:
    """Return the center coordinate of each channel along one axis."""
    centers: list[float] = []
    offset = 0.0
    for index, size in enumerate(sizes):
        centers.append(offset + size / 2)
        offset += size + (cell_size if index < len(sizes) - 1 else 0)
    return centers


def build_node_box(column_centers: Sequence[float], row_centers: Sequence[float],
                   column_sizes: Sequence[float], row_sizes: Sequence[float],
                   column: int, row: int) -> Box:
    """Return the box of the cell at column and row."""
    left = column_centers[column] + column_sizes[column] / 2
    top = row_centers[row] + row_sizes[row] / 2
    return Box(left=left, top=top, right=left + NODE_WIDTH, bottom=top + NODE_HEIGHT)


def locate_center(box: Box) -> Point:
    """Return the center of a box."""
    return Point(x=(box.left + box.right) / 2, y=(box.top + box.bottom) / 2)


def locate_side_x(box: Box, direction: int) -> float:
    """Return the x of the box side facing direction (1 is right, -1 is left)."""
    return box.right if direction > 0 else box.left


def locate_side_y(box: Box, direction: int) -> float:
    """Return the y of the box side facing direction (1 is down, -1 is up)."""
    return box.bottom if direction > 0 else box.top


def trace_edge_points(
    route: EdgeRoute, source: Box, target: Box, channel_x: float, channel_y: float,
    column_step: int, row_step: int,
) -> list[Point]:
    """Return the corners of an edge from the source side to the target side."""
    start, end = locate_center(source), locate_center(target)
    if route.kind == "straight" and row_step == 0:
        return [Point(locate_side_x(source, column_step), start.y), Point(locate_side_x(target, -column_step), end.y)]
    if route.kind == "straight":
        return [Point(start.x, locate_side_y(source, row_step)), Point(end.x, locate_side_y(target, -row_step))]
    if route.kind == "detour-row":
        return [Point(start.x, source.top), Point(start.x, channel_y),
                Point(end.x, channel_y), Point(end.x, target.top)]
    if route.kind == "detour-column":
        return [Point(source.right, start.y), Point(channel_x, start.y),
                Point(channel_x, end.y), Point(target.right, end.y)]
    if route.kind == "elbow-horizontal":
        return [Point(locate_side_x(source, column_step), start.y), Point(channel_x, start.y),
                Point(channel_x, end.y), Point(locate_side_x(target, -column_step), end.y)]
    if route.kind == "elbow-vertical":
        return [Point(start.x, locate_side_y(source, row_step)), Point(start.x, channel_y),
                Point(end.x, channel_y), Point(end.x, locate_side_y(target, -row_step))]
    return [Point(locate_side_x(source, column_step), start.y), Point(channel_x, start.y),
            Point(channel_x, channel_y), Point(end.x, channel_y),
            Point(end.x, locate_side_y(target, -row_step))]


def place_label(route: EdgeRoute, points: Sequence[Point], label: str | None,
                channel_x: float, channel_y: float) -> Box | None:
    """Return the box of an edge label, centered on the channel that holds it."""
    if not label:
        return None
    width = measure_label_width(label)
    if route.label_axis == "column":
        center = Point(channel_x, (points[0].y + points[-1].y) / 2)
        if route.kind == "straight":
            center = Point(channel_x, points[0].y)
    else:
        horizontal = [(start, end) for start, end in zip(points, points[1:]) if start.y == end.y]
        middle_x = (horizontal[-1][0].x + horizontal[-1][1].x) / 2 if horizontal else points[0].x
        center = Point(middle_x, channel_y)
    return Box(left=center.x - width / 2, top=center.y - LABEL_HEIGHT / 2,
               right=center.x + width / 2, bottom=center.y + LABEL_HEIGHT / 2)


def layout_diagram(diagram: Mapping[str, Any]) -> DiagramLayout:
    """Return node boxes and edge polylines of a diagram that passes validation."""
    nodes = diagram["nodes"]
    node_by_id = {node["id"]: node for node in nodes}
    edges = diagram.get("edges", [])
    routes = [plan_edge_route(node_by_id[edge["from"]], node_by_id[edge["to"]], nodes) for edge in edges]
    labels = [edge.get("label") for edge in edges]
    column_count = max(node["column"] for node in nodes) + 1
    row_count = max(node["row"] for node in nodes) + 1
    column_sizes = measure_channel_sizes(column_count, COLUMN_GAP, routes, labels, "column")
    row_sizes = measure_channel_sizes(row_count, ROW_GAP, routes, labels, "row")
    column_centers = locate_channel_centers(column_sizes, NODE_WIDTH)
    row_centers = locate_channel_centers(row_sizes, NODE_HEIGHT)
    box_by_id = {
        node["id"]: build_node_box(column_centers, row_centers, column_sizes, row_sizes,
                                   node["column"], node["row"])
        for node in nodes
    }
    laid_out_edges: list[LaidOutEdge] = []
    for edge, route, label in zip(edges, routes, labels):
        source, target = node_by_id[edge["from"]], node_by_id[edge["to"]]
        channel_x = column_centers[route.column_channel] if route.column_channel is not None else 0.0
        channel_y = row_centers[route.row_channel] if route.row_channel is not None else 0.0
        points = trace_edge_points(
            route, box_by_id[edge["from"]], box_by_id[edge["to"]], channel_x, channel_y,
            compute_sign(target["column"] - source["column"]), compute_sign(target["row"] - source["row"]),
        )
        laid_out_edges.append(LaidOutEdge(
            source_id=edge["from"], target_id=edge["to"], points=tuple(points), label=label,
            label_box=place_label(route, points, label, channel_x, channel_y),
        ))
    laid_out_nodes = tuple(
        LaidOutNode(node_id=node["id"], box=box_by_id[node["id"]],
                    lines=tuple(wrap_label(node["label"], NODE_LINE_UNITS)), point=node.get("point"))
        for node in nodes
    )
    return DiagramLayout(
        width=sum(column_sizes) + column_count * NODE_WIDTH,
        height=sum(row_sizes) + row_count * NODE_HEIGHT,
        nodes=laid_out_nodes,
        edges=tuple(laid_out_edges),
    )


def format_number(value: float) -> str:
    """Return a coordinate without a trailing ".0"."""
    rounded = round(value, 1)
    return str(int(rounded)) if rounded == int(rounded) else str(rounded)


def format_point_key(tone: str) -> str:
    """Return the letter that names a point, from its tone class ("tone-2" is "B")."""
    return chr(ord("A") + int(tone.rsplit("-", 1)[1]) - 1)


def render_node(node: LaidOutNode, tone_by_point: Mapping[str, str]) -> str:
    """Return one node as an SVG group; a node of a point carries its tone and key."""
    box = node.box
    center = locate_center(box)
    first_baseline = center.y - (len(node.lines) - 1) * NODE_LINE_HEIGHT / 2 + NODE_FONT_SIZE / 3
    spans = "".join(
        f'<tspan x="{format_number(center.x)}" y="{format_number(first_baseline + index * NODE_LINE_HEIGHT)}">'
        f"{escape_html(line)}</tspan>"
        for index, line in enumerate(node.lines)
    )
    tone = tone_by_point.get(node.point or "")
    group_attributes = 'class="diagram-node"'
    if tone:
        label = escape_html(f"Idea {format_point_key(tone)}: {' '.join(node.lines)}")
        group_attributes = (
            f'class="diagram-node {tone}" data-point="{escape_html(node.point)}" '
            f'tabindex="0" role="button" aria-label="{label}"'
        )
    key = ""
    if tone:
        key = (
            f'<circle class="diagram-key-dot" cx="{format_number(box.left)}" cy="{format_number(box.top)}" '
            f'r="{KEY_RADIUS}" fill="currentColor"/>'
            f'<text class="diagram-key" x="{format_number(box.left)}" y="{format_number(box.top + 4)}" '
            f'font-size="{EDGE_FONT_SIZE}" text-anchor="middle">{format_point_key(tone)}</text>'
        )
    return (
        f"<g {group_attributes}>"
        f'<rect x="{format_number(box.left)}" y="{format_number(box.top)}" width="{NODE_WIDTH}" '
        f'height="{NODE_HEIGHT}" rx="6" fill="none" stroke="currentColor" stroke-width="1.25"/>'
        f'<text font-size="{NODE_FONT_SIZE}" text-anchor="middle" fill="currentColor">{spans}</text>'
        f"{key}</g>"
    )


def render_edge(edge: LaidOutEdge) -> str:
    """Return one edge as an SVG path ending in the shared arrowhead."""
    path = " ".join(
        f"{'M' if index == 0 else 'L'}{format_number(point.x)} {format_number(point.y)}"
        for index, point in enumerate(edge.points)
    )
    return (
        f'<path class="diagram-edge" d="{path}" fill="none" stroke="currentColor" '
        'stroke-width="1.25" marker-end="url(#diagram-arrow)"/>'
    )


def render_edge_label(edge: LaidOutEdge) -> str:
    """Return the label of one edge on a backdrop that hides the line behind it."""
    if edge.label_box is None or edge.label is None:
        return ""
    box = edge.label_box
    center = locate_center(box)
    return (
        f'<rect class="diagram-label-bg" x="{format_number(box.left)}" y="{format_number(box.top)}" '
        f'width="{format_number(box.right - box.left)}" height="{LABEL_HEIGHT}" rx="3" fill="none"/>'
        f'<text class="diagram-edge-label" x="{format_number(center.x)}" '
        f'y="{format_number(center.y + EDGE_FONT_SIZE / 3)}" font-size="{EDGE_FONT_SIZE}" '
        f'text-anchor="middle" fill="currentColor">{escape_html(edge.label)}</text>'
    )


def render_diagram_svg(diagram: Mapping[str, Any], tone_by_point: Mapping[str, str]) -> str:
    """Return the diagram as a captioned figure holding an inline SVG."""
    layout = layout_diagram(diagram)
    width, height = format_number(layout.width), format_number(layout.height)
    caption = escape_html(diagram["caption"])
    marker = (
        '<defs><marker id="diagram-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
        'markerHeight="7" orient="auto-start-reverse" markerUnits="userSpaceOnUse">'
        '<path d="M0 0L10 5L0 10z" fill="currentColor"/></marker></defs>'
    )
    edges = "".join(render_edge(edge) for edge in layout.edges)
    labels = "".join(render_edge_label(edge) for edge in layout.edges)
    nodes = "".join(render_node(node, tone_by_point) for node in layout.nodes)
    minimum_width = format_number(layout.width * MIN_DRAWING_SCALE)
    return (
        '<figure class="diagram">'
        f'<div class="diagram-scroll"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" style="min-width:{minimum_width}px" '
        f'role="group" aria-label="{caption}">'
        f"{marker}<g>{edges}</g><g>{nodes}</g><g>{labels}</g></svg></div>"
        f"<figcaption>{caption}</figcaption></figure>"
    )
