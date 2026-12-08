#!/usr/bin/env python3
"""Print the postings an index mapping finds on a board's first page.

Usage:
    bazel run //scraper:sample_postings -- <start_url> <index_artifact_path>

The artifact is an index mapping (.json) for an API board or a discovery adapter
(.py) for an HTML board.

Prints one line of JSON, a list of up to three records in Bronze's form
(raw_content, content_type, source_url), so a learning run sees exactly what a
crawl would store. Nothing is queued or persisted.
"""

import importlib.util
import inspect
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import scrapy
from scrapy.crawler import CrawlerProcess

from adapters.adapters.base import DiscoveryAdapter, IndexMapping
from adapters.adapters.mapping import load_mapping_file
from scraper.items import RawJobItem
from scraper.spiders.discovery_spider import DiscoverySpider

SAMPLE_LIMIT = 3


class _FixedRegistry:
    """Answers every lookup with the one artifact under test."""

    def __init__(self, artifact: IndexMapping | DiscoveryAdapter) -> None:
        self._artifact = artifact

    def get_index_mapping(self, url: str) -> IndexMapping | DiscoveryAdapter:
        return self._artifact

    def get_discovery_adapter(self, url: str) -> IndexMapping | DiscoveryAdapter:
        return self._artifact

    def get_extraction_adapter(self, url: str) -> None:
        return None


class SamplingSpider(DiscoverySpider):
    """Reads one page through the spider's own posting rules and keeps the records."""

    name = "sample_postings"

    def __init__(
        self,
        start_url: str,
        mapping: IndexMapping | DiscoveryAdapter,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.start_url = start_url
        self.registry = _FixedRegistry(mapping)  # type: ignore[assignment]
        self.records: list[dict[str, str]] = []
        self._queued: list[scrapy.Request] = []

    def start_requests(self) -> Iterator[scrapy.Request]:
        if isinstance(self.registry._artifact, DiscoveryAdapter):
            yield scrapy.Request(self.start_url, callback=self.parse)
            return
        yield scrapy.Request(
            self.start_url,
            callback=self.parse_api,
            meta={"stored_url": self.start_url},
        )

    def parse(self, response: scrapy.http.Response) -> Iterator[scrapy.Request]:
        for result in super().parse(response):
            # Pagination is left alone, since one page holds enough postings.
            if result.callback == self.parse_job:
                self._queued.append(result.replace(errback=self._failed))
        yield from self._next_requests()

    def parse_api(self, response: scrapy.http.Response) -> Iterator[scrapy.Request]:
        for result in super().parse_api(response):
            if isinstance(result, RawJobItem):
                self._keep(result)
            elif result.callback == self.parse_job:
                # Requests to a posting's own address go one by one, so a refused or
                # failed address leaves its place to the next rather than to nothing.
                self._queued.append(result.replace(errback=self._failed))
        yield from self._next_requests()

    def parse_job(self, response: scrapy.http.Response) -> Iterator[scrapy.Request]:
        try:
            for item in super().parse_job(response):
                self._keep(item)
        finally:
            # A posting that fails here must not strand the ones queued behind it.
            yield from self._next_requests()

    def _failed(self, failure: Any) -> Iterator[scrapy.Request]:
        yield from self._next_requests()

    def _keep(self, item: RawJobItem) -> None:
        if len(self.records) < SAMPLE_LIMIT:
            self.records.append(
                {
                    "raw_content": item["raw_content"],
                    "content_type": item["content_type"],
                    "source_url": item["source_url"],
                }
            )

    def _next_requests(self) -> Iterator[scrapy.Request]:
        if len(self.records) < SAMPLE_LIMIT and self._queued:
            # The duplicate filter drops a repeated address without calling the errback.
            yield self._queued.pop(0).replace(dont_filter=True)

    def _trigger_discovery_learning(self, response: scrapy.http.Response) -> None:
        """Queues nothing, because a one-shot run must not feed the real queue."""

    def _trigger_mapping_learning(
        self, response: scrapy.http.Response, hostname: str
    ) -> None:
        """Queues nothing, for the same reason as the discovery trigger."""


def _load_artifact(path: Path) -> IndexMapping | DiscoveryAdapter:
    """The mapping a .json file describes, or the adapter a .py file defines."""
    if path.suffix != ".py":
        return load_mapping_file(path)
    spec = importlib.util.spec_from_file_location(path.stem, path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for _, cls in inspect.getmembers(module, inspect.isclass):
        if issubclass(cls, DiscoveryAdapter) and cls is not DiscoveryAdapter:
            return cls()
    raise ValueError(f"{path} defines no DiscoveryAdapter")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(
            "usage: sample_postings <start_url> <index_artifact_path>", file=sys.stderr
        )
        return 2
    import scraper.settings as settings

    mapping = _load_artifact(Path(argv[2]))
    conf = {k: v for k, v in vars(settings).items() if k.isupper()}
    # No pipeline: the records are printed, never pushed to Redis.
    conf.pop("ITEM_PIPELINES", None)
    process = CrawlerProcess(settings=conf)
    crawler = process.create_crawler(SamplingSpider)
    process.crawl(crawler, start_url=argv[1], mapping=mapping)
    process.start()
    print(json.dumps(crawler.spider.records, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
