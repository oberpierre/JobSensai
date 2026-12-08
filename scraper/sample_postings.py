#!/usr/bin/env python3
"""Print the postings an index mapping finds on a board's first page.

Usage:
    bazel run //scraper:sample_postings -- [--render] <start_url> <index_artifact_path>
    bazel run //scraper:sample_postings -- --page <url>

--render requests an HTML board's listing and every board's postings through
the browser, while an API board's listing stays plain because it is JSON. --page
fetches one page rendered, with no artifact, and prints it as the one record.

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
        mapping: IndexMapping | DiscoveryAdapter | None,
        *args: Any,
        render: bool = False,
        single_page: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.start_url = start_url
        self.render = render
        self.single_page = single_page
        self.registry = _FixedRegistry(mapping)  # type: ignore[assignment]
        self.records: list[dict[str, str]] = []
        self._queued: list[scrapy.Request] = []

    def start_requests(self) -> Iterator[scrapy.Request]:
        if self.single_page:
            yield scrapy.Request(
                self.start_url, callback=self.parse_job, meta=self._rendering_meta()
            )
            return
        if isinstance(self.registry._artifact, DiscoveryAdapter):
            yield scrapy.Request(
                self.start_url,
                callback=self.parse,
                meta=self._rendering_meta() if self.render else {},
            )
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
                self._queued.append(self._posting_request(result))
            elif result.callback == self.parse and result.url == response.url:
                # A shell listing's rendered retry, which would otherwise be dropped.
                yield result
        yield from self._next_requests()

    def _posting_request(self, request: scrapy.Request) -> scrapy.Request:
        meta = {**request.meta, **self._rendering_meta()} if self.render else None
        return request.replace(errback=self._failed, **({"meta": meta} if meta else {}))

    def parse_api(self, response: scrapy.http.Response) -> Iterator[scrapy.Request]:
        for result in super().parse_api(response):
            if isinstance(result, RawJobItem):
                self._keep(result)
            elif result.callback == self.parse_job:
                # Requests to a posting's own address go one by one, so a refused or
                # failed address leaves its place to the next rather than to nothing.
                self._queued.append(self._posting_request(result))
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
    args = argv[1:]
    render = "--render" in args
    single_page = "--page" in args
    args = [a for a in args if a not in ("--render", "--page")]
    if len(args) != (1 if single_page else 2):
        print(
            "usage: sample_postings [--render] <start_url> <index_artifact_path>\n"
            "       sample_postings --page <url>",
            file=sys.stderr,
        )
        return 2
    import scraper.settings as settings

    mapping = None if single_page else _load_artifact(Path(args[1]))
    conf = {k: v for k, v in vars(settings).items() if k.isupper()}
    # No pipeline: the records are printed, never pushed to Redis.
    conf.pop("ITEM_PIPELINES", None)
    process = CrawlerProcess(settings=conf)
    crawler = process.create_crawler(SamplingSpider)
    process.crawl(
        crawler,
        start_url=args[0],
        mapping=mapping,
        render=render,
        single_page=single_page,
    )
    process.start()
    print(json.dumps(crawler.spider.records, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
