"""Learns the detail artifact of a board whose open PR carries only its index."""

from collections.abc import Callable

from llm.adapter_files import (
    AdapterNames,
    MappingNames,
    _adapter_names,
    _mapping_names,
    board_basename,
    staged_paths,
)
from publisher.publisher import FollowOn, Publisher


class BoardRechain:
    """Mixin of the learning-task runner, which supplies the members used here."""

    publisher: Publisher
    _chain_detail: Callable[..., tuple[FollowOn | None, str]]
    _chain_extraction: Callable[..., tuple[FollowOn | None, str]]
    _run_adapter_tests: Callable[[list[str]], tuple[bool, str]]

    def _rechain(
        self,
        domain: str,
        url: str,
        names: MappingNames | AdapterNames,
        kind: str,
        document: object,
        raw_html: str | None,
    ) -> None:
        """Commit the board's missing detail onto its open PR, if it can."""
        detail = (
            _mapping_names(domain, "detail")
            if kind == "mapping"
            else _adapter_names(domain, "extraction")
        )
        board = board_basename(domain)
        if not self.publisher.is_rechainable(
            board, kind, staged_paths(detail.basename, kind)[0]
        ):
            return

        def work() -> tuple[bool, str, FollowOn | None, str]:
            passed, output = self._run_adapter_tests(staged_paths(names.basename, kind))
            if kind == "mapping":
                follow_on, reason = self._chain_detail(domain, url, names, document)
            else:
                follow_on, reason = self._chain_extraction(
                    domain, url, names, raw_html or ""
                )
            return passed, output, follow_on, reason

        self.publisher.rechain(board, kind, domain, work)
