"""Runs the one-shot crawl that fetches a board's postings for the detail chain."""

import json
import os
import subprocess
from pathlib import Path

# A hung fetch must not block the worker, which learns one task at a time.
SAMPLE_TIMEOUT_SECONDS = 120


def _sampler_binary() -> str:
    """The `//scraper:sample_postings` binary, found in this binary's runfiles."""
    override = os.environ.get("SAMPLE_POSTINGS_BIN")
    if override:
        return override
    from python.runfiles import runfiles

    found = runfiles.Create().Rlocation("_main/scraper/sample_postings")
    if not found:
        raise FileNotFoundError("sample_postings is not in this binary's runfiles")
    return found


def sample_postings(
    start_url: str, index_path: Path, render: bool = False
) -> list[dict]:
    """Records of the postings the index artifact finds on *start_url*'s first page.

    Raises on a non-zero exit, a timeout or output that is not a JSON list, so the
    caller never mistakes a failed run for a board with no postings. *render* has the
    run fetch the listing and each posting through the browser.
    """
    result = subprocess.run(
        [
            _sampler_binary(),
            *(["--render"] if render else []),
            start_url,
            str(index_path),
        ],
        capture_output=True,
        text=True,
        timeout=SAMPLE_TIMEOUT_SECONDS,
        check=True,
    )
    lines = result.stdout.strip().splitlines()
    records = json.loads(lines[-1]) if lines else None
    if not isinstance(records, list):
        raise ValueError("sample_postings printed no JSON list")
    return records
