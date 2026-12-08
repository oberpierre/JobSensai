"""Holds the rules for a Silver posting's ``metadata`` field."""

import math
import re
from collections.abc import Iterator

_METADATA_KEY = re.compile(r"[a-z][a-z0-9_]*")
_OTHER_SILVER_FIELDS = (
    "title",
    "company_name",
    "employment_type",
    "locations",
    "categories",
    "description",
)


def _is_empty(value: object) -> bool:
    """Whether *value* is null or an empty string, list or object."""
    return value is None or value == "" or value == [] or value == {}


def _is_metadata_value(value: object) -> bool:
    """Whether *value* is a string, a number or a list of those."""

    # NaN and infinities are excluded because the web app renders only finite numbers.
    def is_scalar(item: object) -> bool:
        return isinstance(item, str) or (
            isinstance(item, (int, float))
            and not isinstance(item, bool)
            and math.isfinite(item)
        )

    if isinstance(value, list):
        return all(is_scalar(item) for item in value)
    return is_scalar(value)


def _strings(value: object) -> Iterator[str]:
    """Every string in *value*, descending through lists and object values."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)


def metadata_violations(data: dict) -> list[str]:
    """What in *data*'s ``metadata`` breaks the rules for that field, in key order."""
    metadata = data.get("metadata")
    if metadata is None:
        return []
    if not isinstance(metadata, dict):
        return ["metadata is not an object"]
    violations: list[str] = []
    for key, value in metadata.items():
        if not isinstance(key, str) or _METADATA_KEY.fullmatch(key) is None:
            violations.append(f"metadata key {key!r} is not lower snake_case")
        if any(
            s.strip().lower().startswith(("http://", "https://"))
            for s in _strings(value)
        ):
            violations.append(f"metadata[{key!r}] holds a URL")
        if _is_empty(value):
            continue
        for field in _OTHER_SILVER_FIELDS:
            if field in data and data[field] == value:
                violations.append(f"metadata[{key!r}] repeats {field}")
                break
        if not _is_metadata_value(value):
            violations.append(
                f"metadata[{key!r}] is not a string, a number or a list of them"
            )
    return violations
