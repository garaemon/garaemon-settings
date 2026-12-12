"""Types for parsed JSON, and checks that narrow it to the values a script needs.

json.loads returns an untyped value. Scripts annotate it as JsonValue at the
boundary and narrow it with these checks, so no untyped value flows inward.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Union

# typing.Union keeps the alias valid at run time on Python 3.9, which the
# project still supports.
JsonValue = Union[None, bool, int, float, str, List["JsonValue"], Dict[str, "JsonValue"]]
JsonObject = Dict[str, JsonValue]


def require_object(value: JsonValue, what: str) -> JsonObject:
    """Return value as a JSON object, or raise ValueError naming what it is."""
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be a JSON object")
    return value


def read_optional_text(container: JsonObject, key: str) -> Optional[str]:
    """Return container[key] as text, or None when it is missing or null."""
    value = container.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f'"{key}" must be a string')
    return value


def read_optional_integer(container: JsonObject, key: str) -> Optional[int]:
    """Return container[key] as an integer, or None when it is missing or null.

    JSON true and false are not integers here, although Python counts bool as int.
    """
    value = container.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'"{key}" must be an integer')
    return value


def read_required_text(container: JsonObject, key: str) -> str:
    """Return container[key] as text, or raise ValueError when it is not text."""
    value = container.get(key)
    if not isinstance(value, str):
        raise ValueError(f'"{key}" must be a string')
    return value


def read_object_list(container: JsonObject, key: str) -> List[JsonObject]:
    """Return container[key] as a list of objects, or raise ValueError."""
    value = container.get(key)
    if not isinstance(value, list):
        raise ValueError(f'"{key}" must be a list of objects')
    objects: List[JsonObject] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError(f'"{key}" must be a list of objects')
        objects.append(item)
    return objects
