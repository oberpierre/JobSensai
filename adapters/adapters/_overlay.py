"""A company's overlay: the fields it lays over its host's detail mapping."""

from typing import Any
from urllib.parse import urlsplit

from adapters.adapters.mapping import MappedDetail, MappingError, _validate_version

_OVERLAY_KEYS = frozenset({"version", "type", "extends", "company_keys", "jmespath"})


def company_key(url: str) -> str | None:
    """Lowercase host and path of *url*, without scheme, query or trailing slash."""
    try:
        parts = urlsplit(url)
        if not parts.hostname:
            parts = urlsplit("//" + url)
        host = parts.hostname
    except ValueError:
        return None
    if not host:
        return None
    return (host + parts.path.rstrip("/")).lower()


def covers(prefix: str, key: str) -> bool:
    return key == prefix or key.startswith(prefix + "/")


def build_overlay(
    overlay: dict[str, Any], base_documents: dict[str, dict]
) -> tuple[list[str], MappedDetail]:
    """Return the overlay's company keys and its base merged with its fields.

    Raises MappingError when the overlay is malformed, names no loaded detail
    document, covers a host the base does not declare or states a non-detail field.
    """
    unknown = set(overlay) - _OVERLAY_KEYS
    if unknown:
        raise MappingError(f"unknown overlay key(s): {sorted(unknown)}")
    _validate_version(overlay)
    extends = overlay.get("extends")
    base = base_documents.get(extends) if isinstance(extends, str) else None
    if base is None:
        raise MappingError(
            f"overlay extends {extends!r}, which is not a detail document"
        )
    keys = overlay.get("company_keys")
    if (
        not isinstance(keys, list)
        or not keys
        or not all(isinstance(key, str) for key in keys)
    ):
        raise MappingError("'company_keys' must be a non-empty list of strings")
    normalised = []
    for key in keys:
        if any(mark in key for mark in ("://", "?", "#")):
            raise MappingError(f"company key {key!r} must be a host and path alone")
        normal = company_key(key)
        if normal is None or normal.split("/")[0] not in base["domains"]:
            raise MappingError(
                f"company key {key!r} is on a host {extends!r} does not declare"
            )
        normalised.append(normal)
    block = overlay.get("jmespath")
    if not isinstance(block, dict) or not block:
        raise MappingError("'jmespath' must be a non-empty object")
    merged = {
        **base,
        "jmespath": {**base["jmespath"], **block},
    }
    return normalised, MappedDetail(merged)
