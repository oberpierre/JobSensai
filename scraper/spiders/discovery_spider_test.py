import os
import unittest
import uuid
from unittest.mock import MagicMock, patch

from scrapy.http import HtmlResponse, Request, TextResponse
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from scraper import sqlite_test_types  # noqa: F401
from scraper.models import (
    START_URL_TYPE_API,
    START_URL_TYPE_HTML_CRAWL,
    Base,
    StartUrl,
)
from scraper.spiders.discovery_spider import DiscoverySpider


class TestLoadStartUrls(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)()

    def test_returns_both_html_crawl_and_api_rows_ordered_by_name(self):
        self.session.add_all(
            [
                StartUrl(
                    name="zeta",
                    url="https://zeta.example.com",
                    type=START_URL_TYPE_HTML_CRAWL,
                ),
                StartUrl(
                    name="alpha",
                    url="https://alpha.example.com",
                    type=START_URL_TYPE_HTML_CRAWL,
                ),
                StartUrl(
                    name="beta-api",
                    url="https://beta.example.com/api",
                    type=START_URL_TYPE_API,
                ),
            ]
        )
        self.session.commit()

        rows = DiscoverySpider.load_start_urls(self.session)

        self.assertEqual(
            [(url, t) for _id, url, t, _r in rows],
            [
                ("https://alpha.example.com", START_URL_TYPE_HTML_CRAWL),
                ("https://beta.example.com/api", START_URL_TYPE_API),
                ("https://zeta.example.com", START_URL_TYPE_HTML_CRAWL),
            ],
        )

    def test_returns_only_active_html_crawl_rows(self):
        self.session.add_all(
            [
                StartUrl(
                    name="active-one",
                    url="https://active.example.com",
                    type=START_URL_TYPE_HTML_CRAWL,
                    active=True,
                ),
                StartUrl(
                    name="inactive-one",
                    url="https://inactive.example.com",
                    type=START_URL_TYPE_HTML_CRAWL,
                    active=False,
                ),
            ]
        )
        self.session.commit()

        rows = DiscoverySpider.load_start_urls(self.session)

        self.assertEqual(
            [url for _id, url, _t, _r in rows], ["https://active.example.com"]
        )

    def test_warns_once_when_every_row_is_inactive(self):
        self.session.add_all(
            [
                StartUrl(
                    name="alpha",
                    url="https://alpha.example.com",
                    type=START_URL_TYPE_HTML_CRAWL,
                    active=False,
                ),
                StartUrl(
                    name="beta",
                    url="https://beta.example.com",
                    type=START_URL_TYPE_HTML_CRAWL,
                    active=False,
                ),
            ]
        )
        self.session.commit()

        with self.assertLogs(
            "scraper.spiders.discovery_spider", level="WARNING"
        ) as logs:
            rows = DiscoverySpider.load_start_urls(self.session)

        self.assertEqual(rows, [])
        self.assertEqual(len(logs.output), 1)
        # The one warning has to name inactivity, or a later rewrite can drop that
        # cause and leave an operator reading a line about the wrong one.
        self.assertIn("active", logs.output[0])

    def test_empty_table_yields_no_pairs_and_logs(self):
        with self.assertLogs(
            "scraper.spiders.discovery_spider", level="WARNING"
        ) as logs:
            rows = DiscoverySpider.load_start_urls(self.session)

        self.assertEqual(rows, [])
        # The count, not just the warning: one message now covers the empty table and
        # the table whose every row was filtered out, and only the number tells an
        # operator which of the two they are looking at.
        self.assertIn("out of 0 configured", logs.output[0])

    def test_table_holding_only_api_rows_yields_them_and_does_not_warn(self):
        self.session.add(
            StartUrl(
                name="only-api",
                url="https://api.example.com",
                type=START_URL_TYPE_API,
            )
        )
        self.session.commit()

        with self.assertNoLogs("scraper.spiders.discovery_spider", level="WARNING"):
            rows = DiscoverySpider.load_start_urls(self.session)

        self.assertEqual(
            [(url, t) for _id, url, t, _r in rows],
            [("https://api.example.com", START_URL_TYPE_API)],
        )

    def test_does_not_warn_when_html_crawl_rows_are_returned(self):
        self.session.add(
            StartUrl(
                name="alpha",
                url="https://alpha.example.com",
                type=START_URL_TYPE_HTML_CRAWL,
            )
        )
        self.session.commit()

        with self.assertNoLogs("scraper.spiders.discovery_spider", level="WARNING"):
            rows = DiscoverySpider.load_start_urls(self.session)

        self.assertEqual(len(rows), 1)


class TestDiscoverySpiderFromCrawler(unittest.TestCase):
    def _make_crawler(
        self, redis_host: str = "cluster-redis", redis_port: int = 6380
    ) -> MagicMock:
        crawler = MagicMock()
        crawler.settings.get.return_value = redis_host
        crawler.settings.getint.return_value = redis_port
        return crawler

    @patch("scraper.spiders.discovery_spider.redis.Redis")
    def test_from_crawler_passes_credentials_from_env(self, mock_redis_cls):
        crawler = self._make_crawler()
        with patch.dict(
            os.environ, {"REDIS_USERNAME": "user", "REDIS_PASSWORD": "password"}
        ):
            DiscoverySpider.from_crawler(crawler)

        self.assertEqual(mock_redis_cls.call_args.kwargs["host"], "cluster-redis")
        self.assertEqual(mock_redis_cls.call_args.kwargs["port"], 6380)
        self.assertEqual(mock_redis_cls.call_args.kwargs["username"], "user")
        self.assertEqual(mock_redis_cls.call_args.kwargs["password"], "password")

    @patch("scraper.spiders.discovery_spider.redis.Redis")
    def test_from_crawler_passes_none_credentials_when_unset(self, mock_redis_cls):
        crawler = self._make_crawler()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("REDIS_USERNAME", None)
            os.environ.pop("REDIS_PASSWORD", None)
            DiscoverySpider.from_crawler(crawler)

        self.assertIsNone(mock_redis_cls.call_args.kwargs["username"])
        self.assertIsNone(mock_redis_cls.call_args.kwargs["password"])


class TestStartRequests(unittest.TestCase):
    @patch("scraper.spiders.discovery_spider.SessionLocal")
    def test_yields_one_request_per_html_crawl_row_tagged_with_its_start_url_id(
        self, mock_session_local
    ):
        spider = DiscoverySpider()
        first_id = uuid.uuid4()
        rows = [
            (first_id, "https://a.example.com", START_URL_TYPE_HTML_CRAWL, False),
            (None, "https://b.example.com", START_URL_TYPE_HTML_CRAWL, False),
        ]
        with patch.object(DiscoverySpider, "load_start_urls", return_value=rows):
            requests = list(spider.start_requests())

        self.assertEqual([r.url for r in requests], [url for _id, url, _t, _r in rows])
        self.assertEqual([r.callback for r in requests], [spider.parse, spider.parse])
        self.assertEqual(requests[0].meta["start_url_id"], first_id)
        self.assertIsNone(requests[1].meta["start_url_id"])
        mock_session_local.return_value.close.assert_called_once()

    @patch("scraper.spiders.discovery_spider.SessionLocal")
    def test_an_api_row_is_sent_to_parse_api_at_the_stripped_url(
        self, mock_session_local
    ):
        spider = DiscoverySpider()
        stored_id = uuid.uuid4()
        stored_url = "https://api.example.com/jobs?filter.offices[].name=Berlin&x=1"
        rows = [(stored_id, stored_url, START_URL_TYPE_API, False)]
        with patch.object(DiscoverySpider, "load_start_urls", return_value=rows):
            requests = list(spider.start_requests())

        self.assertEqual(requests[0].callback, spider.parse_api)
        self.assertEqual(requests[0].url, "https://api.example.com/jobs?x=1")
        self.assertEqual(requests[0].meta["start_url_id"], stored_id)
        self.assertEqual(requests[0].meta["stored_url"], stored_url)


def _html_response(url, *, headers=None, meta=None):
    """A real Response, not a mock, so header normalisation genuinely runs."""
    request = Request(url=url, meta=meta or {})
    return HtmlResponse(
        url=url,
        body=b"<html>job</html>",
        encoding="utf-8",
        headers=headers,
        request=request,
    )


class TestParseJob(unittest.TestCase):
    def test_carries_start_url_id_from_response_meta_into_the_item(self):
        spider = DiscoverySpider()
        start_url_id = uuid.uuid4()
        response = _html_response(
            "https://a.example.com/job/1", meta={"start_url_id": start_url_id}
        )

        items = list(spider.parse_job(response))

        self.assertEqual(items[0]["start_url_id"], str(start_url_id))

    def test_absent_start_url_id_stays_none(self):
        spider = DiscoverySpider()
        response = _html_response("https://a.example.com/job/1")

        items = list(spider.parse_job(response))

        self.assertIsNone(items[0]["start_url_id"])

    def test_sets_source_url_from_the_response(self):
        spider = DiscoverySpider()
        response = _html_response("https://a.example.com/job/1")

        items = list(spider.parse_job(response))

        self.assertEqual(items[0]["source_url"], "https://a.example.com/job/1")

    def test_strips_content_type_parameters_off_a_real_header(self):
        spider = DiscoverySpider()
        response = _html_response(
            "https://a.example.com/job/1",
            headers={"Content-Type": "text/html; charset=UTF-8"},
        )

        items = list(spider.parse_job(response))

        self.assertEqual(items[0]["content_type"], "text/html")

    def test_defaults_content_type_when_the_response_carries_no_header(self):
        spider = DiscoverySpider()
        response = _html_response("https://a.example.com/job/1")

        items = list(spider.parse_job(response))

        self.assertEqual(items[0]["content_type"], "text/html")


class TestShellListing(unittest.TestCase):
    SHELL = "<html><body><div id='root'></div><script>app()</script></body></html>"

    def _spider(self) -> DiscoverySpider:
        spider = DiscoverySpider()
        spider.redis_client = MagicMock()
        return spider

    def _response(self, meta: dict | None = None) -> HtmlResponse:
        url = "https://shell.example.com/jobs"
        request = Request(url, meta={"start_url_id": None, **(meta or {})})
        return HtmlResponse(url, body=self.SHELL, encoding="utf-8", request=request)

    def test_shell_listing_is_rendered_once_without_learning(self):
        spider = self._spider()

        retries = list(spider.parse(self._response()))

        self.assertEqual(len(retries), 1)
        self.assertEqual(retries[0].url, "https://shell.example.com/jobs")
        self.assertTrue(retries[0].meta["playwright"])
        self.assertTrue(retries[0].dont_filter)
        self.assertTrue(retries[0].meta["dont_cache"])
        self.assertEqual(
            retries[0].meta["playwright_page_goto_kwargs"],
            {"wait_until": "networkidle"},
        )
        spider.redis_client.lpush.assert_not_called()

        rendered = list(spider.parse(self._response({"playwright": True})))

        self.assertEqual(rendered, [])
        spider.redis_client.lpush.assert_not_called()


class TestFlaggedListing(unittest.TestCase):
    ANCHORED = "<html><body><a href='/job/1'>One</a></body></html>"

    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        self.session_factory = sessionmaker(bind=engine)
        session = self.session_factory()
        session.add(
            StartUrl(
                name="shell", url="https://shell.example.com/jobs", type="html_crawl"
            )
        )
        session.commit()
        session.close()
        self.spider = DiscoverySpider()
        self.spider.redis_client = MagicMock()
        adapter = MagicMock()
        adapter.get_job_links.return_value = []
        adapter.get_next_page_links.return_value = ["/jobs?page=2"]
        self.spider.registry = MagicMock()
        self.spider.registry.get_discovery_adapter.return_value = adapter

    def _flag(self) -> bool:
        session = self.session_factory()
        try:
            return session.query(StartUrl).one().requires_rendering
        finally:
            session.close()

    def _respond(self, request: Request) -> HtmlResponse:
        return HtmlResponse(
            request.url, body=self.ANCHORED, encoding="utf-8", request=request
        )

    def _first_requests(self) -> list:
        with patch(
            "scraper.spiders.discovery_spider.SessionLocal",
            self.session_factory,
        ):
            return list(self.spider.start_requests())

    def test_flagged_listing_renders_from_the_first_request(self):
        (plain,) = self._first_requests()
        self.assertFalse(plain.meta.get("playwright"))

        rendered_retry = plain.replace(
            meta={**plain.meta, "playwright": True}, dont_filter=True
        )
        with patch(
            "scraper.spiders.discovery_spider.SessionLocal",
            self.session_factory,
        ):
            (retry_next,) = list(self.spider.parse(self._respond(rendered_retry)))

        self.assertTrue(retry_next.meta["playwright"])
        self.assertTrue(self._flag())

        (first,) = self._first_requests()
        self.assertTrue(first.meta["playwright"])
        self.assertEqual(
            first.meta["playwright_page_goto_kwargs"], {"wait_until": "networkidle"}
        )

        (next_page,) = list(self.spider.parse(self._respond(first)))
        self.assertEqual(next_page.url, "https://shell.example.com/jobs?page=2")
        self.assertTrue(next_page.meta["playwright"])

    def test_an_already_flagged_board_is_not_written_again(self):
        (plain,) = self._first_requests()
        flagged = plain.replace(
            meta={**plain.meta, "playwright": True, "requires_rendering": True}
        )
        session_local = MagicMock()
        with patch("scraper.spiders.discovery_spider.SessionLocal", session_local):
            list(self.spider.parse(self._respond(flagged)))

        session_local.assert_not_called()

    def test_an_unrendered_listing_never_sets_the_flag(self):
        (plain,) = self._first_requests()

        with patch(
            "scraper.spiders.discovery_spider.SessionLocal",
            self.session_factory,
        ):
            (next_page,) = list(self.spider.parse(self._respond(plain)))

        self.assertFalse(self._flag())
        self.assertFalse(next_page.meta.get("playwright"))


class TestRenderedDetail(unittest.TestCase):
    LISTING = "<html><body><a href='/job/1'>One</a></body></html>"

    def test_detail_request_renders_when_its_adapter_says_so(self):
        class Rendered:
            rendered = True

        class Plain:
            rendered = False

        spider = DiscoverySpider()
        spider.redis_client = MagicMock()
        discovery = MagicMock()
        discovery.get_job_links.return_value = [
            "https://rendered.example.com/job/1",
            "https://plain.example.com/job/2",
            "https://unknown.example.com/job/3",
        ]
        discovery.get_next_page_links.return_value = []
        adapters = {"rendered.example.com": Rendered(), "plain.example.com": Plain()}
        spider.registry = MagicMock()
        spider.registry.get_discovery_adapter.return_value = discovery
        spider.registry.get_extraction_adapter.side_effect = lambda url: adapters.get(
            url.split("/")[2]
        )
        url = "https://rendered.example.com/jobs"
        response = HtmlResponse(
            url,
            body=self.LISTING,
            encoding="utf-8",
            request=Request(url, meta={"start_url_id": None}),
        )

        rendered, plain, unknown = list(spider.parse(response))

        self.assertTrue(rendered.meta["playwright"])
        self.assertTrue(rendered.meta["dont_cache"])
        self.assertEqual(
            rendered.meta["playwright_page_goto_kwargs"], {"wait_until": "networkidle"}
        )
        self.assertFalse(plain.meta.get("playwright"))
        self.assertFalse(unknown.meta.get("playwright"))

    def test_an_api_boards_html_postings_render_when_their_adapter_says_so(self):
        class Rendered:
            rendered = True

        class Plain:
            rendered = False

        spider = DiscoverySpider()
        spider.redis_client = MagicMock()
        refs = [
            MagicMock(url=u, content_url=None, document=None)
            for u in (
                "https://rendered.example.com/job/1",
                "https://plain.example.com/job/2",
            )
        ]
        mapping = MagicMock()
        mapping.references.return_value = refs
        mapping.next_page_url.return_value = None
        adapters = {"rendered.example.com": Rendered(), "plain.example.com": Plain()}
        spider.registry = MagicMock()
        spider.registry.get_index_mapping.return_value = mapping
        spider.registry.get_extraction_adapter.side_effect = lambda url: adapters.get(
            url.split("/")[2]
        )
        url = "https://api.example.com/jobs"
        response = TextResponse(
            url,
            body=b"[]",
            encoding="utf-8",
            request=Request(url, meta={"stored_url": url, "start_url_id": None}),
        )

        with patch(
            "scraper.spiders.discovery_spider.apply_filters",
            return_value=set(),
        ):
            rendered, plain = list(spider.parse_api(response))

        self.assertTrue(rendered.meta["playwright"])
        self.assertFalse(plain.meta.get("playwright"))


if __name__ == "__main__":
    unittest.main()
