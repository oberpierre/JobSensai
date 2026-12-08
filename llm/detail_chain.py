"""Samples postings from a board's index artifact to learn its detail artifact from."""

import logging
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from llm.board_chain import sample_postings
from llm.learning_errors import UnlearnablePage
from publisher.publisher import FollowOn

logger = logging.getLogger(__name__)


class DetailChain:
    """Mixin of the learning-task runner that drives one board's detail chain."""

    def _sample_postings(
        self, start_url: str, index_path: Path, render: bool = False
    ) -> list[dict]:
        return sample_postings(start_url, index_path, render)

    def _chain(
        self,
        domain: str,
        url: str,
        artifact_path: Path,
        noun: str,
        is_index_response: Callable[[str], bool],
        learn: Callable[[str, str, bool], FollowOn],
        retry_rendered: bool = False,
    ) -> tuple[FollowOn | None, str]:
        """Learn the board's detail artifact from a posting its index artifact finds.

        Returns the follow-on, or None with the reason there is none, so the index
        publishes alone and its pull request can say why. With *retry_rendered*, a
        truth agent that grounded nothing sends the chain to sample again rendered.
        """
        follow_on, reason, empty = self._chain_once(
            domain, url, artifact_path, noun, is_index_response, learn, False
        )
        if follow_on is not None or not (retry_rendered and empty):
            return follow_on, reason
        follow_on, again, _ = self._chain_once(
            domain, url, artifact_path, noun, is_index_response, learn, True
        )
        if follow_on is not None:
            return follow_on, ""
        return None, f"{reason}, and rendering the pages was tried, but {again}"

    def _chain_once(
        self,
        domain: str,
        url: str,
        artifact_path: Path,
        noun: str,
        is_index_response: Callable[[str], bool],
        learn: Callable[[str, str, bool], FollowOn],
        render: bool,
    ) -> tuple[FollowOn | None, str, bool]:
        """One sampling pass, also saying whether a truth agent grounded nothing."""
        try:
            if render:
                records = self._sample_postings(url, artifact_path, render=True)
            else:
                records = self._sample_postings(url, artifact_path)
        except Exception as exc:
            logger.error("Detail chain for %s did not run: %s", domain, exc)
            return None, f"the one-shot run failed: {exc}", False
        if not records:
            return None, "the one-shot run returned no records", False
        empty = False
        for record in records:
            try:
                raw = record["raw_content"]
                if not raw.strip():
                    reason = "the posting body was empty"
                    continue
                source = record["source_url"]
                if urlsplit(source).hostname != domain:
                    reason = f"the posting body came from another host, {source}"
                    continue
                if is_index_response(raw):
                    reason = "the posting body was the index response itself"
                    continue
                return learn(raw, source, render), "", False
            except Exception as exc:
                logger.error("Detail chain for %s failed on a body: %s", domain, exc)
                reason = f"learning the {noun} failed: {exc}"
                empty = empty or isinstance(exc, UnlearnablePage)
        return None, reason, empty
