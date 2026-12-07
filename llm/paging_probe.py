"""Checks with the server that a next page an index mapping was pinned to is a page."""

import json
import logging
from collections.abc import Callable
from pathlib import Path

from llm import adapter_files
from llm.adapter_files import MappingNames

logger = logging.getLogger(__name__)


def probe_next_page(
    names: MappingNames,
    url: str,
    sample: Callable[[str, Path], list[dict]],
) -> str:
    """Drop the snapshot's next page when it returns the postings the first page did.

    Returns what a reviewer is told, empty when there was nothing to say. A probe that
    fails keeps the page, because a failure proves nothing about a page that already
    cited a paging signal.
    """
    expected_path = (
        adapter_files._ADAPTERS_DIR / "fixtures" / names.basename / "expected.json"
    )
    try:
        expected = json.loads(expected_path.read_text())
    except (OSError, ValueError):
        return ""
    candidate = expected.get("next_page_url") if isinstance(expected, dict) else None
    if not isinstance(candidate, str) or not candidate:
        return ""
    artifact = adapter_files._mapping_path(names)
    try:
        first = sample(url, artifact)
        second = sample(candidate, artifact)
    except Exception as exc:
        logger.error("Next page probe for %s failed: %s", names.basename, exc)
        return (
            f"The next page probe failed ({exc}), so the next page `{candidate}` "
            "is kept unverified."
        )
    if not first or first != second:
        return ""
    del expected["next_page_url"]
    expected.pop("next_page_evidence", None)
    expected_path.write_text(json.dumps(expected, indent=2))
    return (
        f"The candidate next page `{candidate}` returned the same postings as the "
        "first page, so it was dropped."
    )
