"""Shape checks for walkthrough.json, the input of render_walkthrough.py.

These checks need nothing but the JSON itself. The checks that read git or
the figure files live in render_walkthrough.py.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from json_fields import (
    require_line_number,
    require_object,
    require_objects,
    require_short_text,
    require_text,
    require_unique,
)
from walkthrough_diagram import validate_diagram

# One color token per point; the page defines this many.
MAX_POINT_COUNT = 6

POINT_ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
MAX_POINT_TITLE_LENGTH = 80
MAX_FIGURE_CAPTION_LENGTH = 200
# The summary heads the overview, so it must read as one short sentence.
MAX_SUMMARY_LENGTH = 160

REQUIRED_TEXT_FIELDS = ("title", "base", "head")
OPTIONAL_TEXT_FIELDS = ("language", "branch", "range", "pull_request")


def validate_figures(container: Mapping[str, Any], where: str) -> None:
    """Raise ValueError unless the optional "figures" list is well formed."""
    for index, figure in enumerate(require_objects(container, "figures", where), start=1):
        figure_where = f"{where}, figure {index}"
        require_text(figure, "path", figure_where)
        require_short_text(figure, "caption", figure_where, MAX_FIGURE_CAPTION_LENGTH)


def validate_points(approach: Mapping[str, Any]) -> list[str]:
    """Return the point ids in order; raise ValueError when a point is malformed."""
    points = require_objects(approach, "points", "approach")
    if not points:
        raise ValueError('approach: "points" must hold at least one point')
    if len(points) > MAX_POINT_COUNT:
        raise ValueError(f'approach: "points" may hold at most {MAX_POINT_COUNT} points')
    for index, point in enumerate(points, start=1):
        where = f"approach point {index}"
        point_id = point.get("id")
        if not isinstance(point_id, str) or not POINT_ID_PATTERN.match(point_id):
            raise ValueError(
                f'{where}: "id" must be 1-24 lowercase letters, digits or hyphens, '
                "starting with a letter"
            )
        require_short_text(point, "title", where, MAX_POINT_TITLE_LENGTH)
        require_text(point, "text", where)
        validate_figures(point, where)
    point_ids = [point["id"] for point in points]
    require_unique(point_ids, "point id", "approach")
    return point_ids


def validate_approach(walkthrough: Mapping[str, Any]) -> list[str]:
    """Return the point ids in order; raise ValueError when the approach is malformed."""
    approach = require_object(walkthrough, "approach", "walkthrough")
    require_text(approach, "summary", "approach")
    point_ids = validate_points(approach)
    if "diagram" in approach:
        validate_diagram(approach["diagram"], frozenset(point_ids), "approach.diagram")
    return point_ids


def validate_point_subset(
    container: Mapping[str, Any], allowed: Sequence[str], owner: str, where: str
) -> Sequence[str]:
    """Return the optional "points" of container, or allowed when it has none.

    Raises ValueError unless the list names one or more of the allowed ids,
    each once; owner names what holds the allowed ids, for the message.
    """
    if "points" not in container:
        return allowed
    named = container["points"]
    if not isinstance(named, list) or not named or not all(isinstance(item, str) for item in named):
        raise ValueError(f'{where}: "points" must list one or more point ids')
    for point_id in named:
        if point_id not in allowed:
            raise ValueError(f'{where}: "points" names "{point_id}", which its {owner} does not name')
    require_unique(named, "point id", where)
    return named


def validate_excerpt(excerpt: Mapping[str, Any], step_points: Sequence[str], where: str) -> None:
    """Raise ValueError when an excerpt is not shaped as the module doc says."""
    require_text(excerpt, "path", where)
    require_line_number(excerpt, "start_line", where)
    require_line_number(excerpt, "end_line", where)
    excerpt_points = validate_point_subset(excerpt, step_points, "step", where)
    for index, note in enumerate(require_objects(excerpt, "notes", where), start=1):
        note_where = f"{where}, note {index}"
        require_line_number(note, "line", note_where)
        require_text(note, "question", note_where)
        require_text(note, "answer", note_where)
        validate_point_subset(note, excerpt_points, "excerpt", note_where)


def validate_step_points(step: Mapping[str, Any], point_ids: Sequence[str], where: str) -> None:
    """Raise ValueError unless the step names one or more known points, each once."""
    named = step.get("points")
    if not isinstance(named, list) or not named or not all(isinstance(item, str) for item in named):
        raise ValueError(f'{where}: "points" must list the ids of the points the step implements')
    for point_id in named:
        if point_id not in point_ids:
            raise ValueError(f'{where}: "points" names "{point_id}", which no approach point has')
    require_unique(named, "point id", where)


def validate_steps(walkthrough: Mapping[str, Any], point_ids: Sequence[str]) -> None:
    """Raise ValueError when a step is malformed or a point has no step."""
    steps = require_objects(walkthrough, "steps", "walkthrough")
    if not steps:
        raise ValueError('walkthrough: "steps" must hold at least one step')
    for step_number, step in enumerate(steps, start=1):
        where = f"step {step_number}"
        require_text(step, "title", where)
        require_text(step, "summary", where)
        validate_step_points(step, point_ids, where)
        validate_figures(step, where)
        excerpts = require_objects(step, "excerpts", where)
        if not excerpts:
            raise ValueError(f'{where}: "excerpts" must hold at least one excerpt')
        for excerpt_number, excerpt in enumerate(excerpts, start=1):
            validate_excerpt(excerpt, step["points"], f"{where}, excerpt {excerpt_number}")
    implemented = {point_id for step in steps for point_id in step["points"]}
    for point_id in point_ids:
        if point_id not in implemented:
            raise ValueError(f'approach point "{point_id}" is implemented by no step')


def validate_walkthrough(walkthrough: Any) -> None:
    """Raise ValueError naming the first field that breaks the JSON shape."""
    if not isinstance(walkthrough, dict):
        raise ValueError("the walkthrough must be a JSON object")
    for key in REQUIRED_TEXT_FIELDS:
        require_text(walkthrough, key, "walkthrough")
    require_short_text(walkthrough, "summary", "walkthrough", MAX_SUMMARY_LENGTH)
    if "\n" in walkthrough["summary"]:
        raise ValueError('walkthrough: "summary" must be one line')
    for key in OPTIONAL_TEXT_FIELDS:
        if key in walkthrough and not isinstance(walkthrough[key], str):
            raise ValueError(f'walkthrough: "{key}" must be a string')
    motivation = require_object(walkthrough, "motivation", "walkthrough")
    require_text(motivation, "text", "motivation")
    validate_figures(motivation, "motivation")
    point_ids = validate_approach(walkthrough)
    validate_steps(walkthrough, point_ids)
    for index, entry in enumerate(require_objects(walkthrough, "skipped", "walkthrough"), start=1):
        require_text(entry, "path", f"skipped entry {index}")
        require_text(entry, "reason", f"skipped entry {index}")
