"""Field checks shared by the walkthrough.json validators.

Each function raises ValueError naming the field and where it sits, so the
author can find the mistake in the JSON.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def require_text(container: Mapping[str, Any], key: str, where: str) -> None:
    """Raise ValueError unless container[key] is a non-blank string."""
    value = container.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{where}: "{key}" must be a non-empty string')


def require_short_text(container: Mapping[str, Any], key: str, where: str, limit: int) -> None:
    """Raise ValueError unless container[key] is a non-blank string of at most limit characters."""
    require_text(container, key, where)
    if len(container[key]) > limit:
        raise ValueError(f'{where}: "{key}" must be at most {limit} characters')


def require_line_number(container: Mapping[str, Any], key: str, where: str) -> None:
    """Raise ValueError unless container[key] is an integer."""
    value = container.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'{where}: "{key}" must be an integer')


def require_object(container: Mapping[str, Any], key: str, where: str) -> dict[str, Any]:
    """Return container[key], or raise ValueError when it is not a JSON object."""
    value = container.get(key)
    if not isinstance(value, dict):
        raise ValueError(f'{where}: "{key}" must be an object')
    return value


def require_objects(container: Mapping[str, Any], key: str, where: str) -> list[Any]:
    """Return container[key] as a list of objects, or raise ValueError.

    A missing key counts as an empty list.
    """
    value = container.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f'{where}: "{key}" must be a list of objects')
    return value


def require_unique(values: Sequence[str], what: str, where: str) -> None:
    """Raise ValueError naming the first value that appears twice."""
    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise ValueError(f'{where}: {what} "{value}" appears twice')
        seen.add(value)
