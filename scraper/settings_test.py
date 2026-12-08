import importlib
import tempfile
import unittest
from collections.abc import Callable
from unittest import mock

from scrapy import Request, Spider, signals
from scrapy.core.downloader.middleware import DownloaderMiddlewareManager
from scrapy.http import Response
from scrapy.settings import Settings
from scrapy.utils.reactor import install_reactor
from scrapy.utils.test import get_crawler
from twisted.internet import defer
from twisted.python.failure import Failure

from scraper import settings as settings_module

install_reactor("twisted.internet.asyncioreactor.AsyncioSelectorReactor")

URL = "https://boards.example.com/api/search"
COOKIE = b"_vs=abc"


class _Board(Spider):
    name = "board"


class _CookieGatedServer:
    """Answers 429 with a cookie until a request sends it back, then 200."""

    def __init__(self) -> None:
        self.requests: list[Request] = []

    def download(self, request: Request, spider: Spider) -> "defer.Deferred[Response]":
        self.requests.append(request)
        if request.headers.get("Cookie") == COOKIE:
            return defer.succeed(
                Response(request.url, status=200, body=b'{"ok": 1}', request=request)
            )
        headers = {"Set-Cookie": "_vs=abc; Path=/"}
        return defer.succeed(
            Response(request.url, status=429, headers=headers, request=request)
        )


def _crawl(
    cache_enabled: bool, cache_dir: str
) -> tuple[Callable[[], Response], _CookieGatedServer, Settings]:
    with mock.patch.dict(
        "os.environ", {"SCRAPY_HTTPCACHE": "1" if cache_enabled else ""}
    ):
        module = importlib.reload(settings_module)
    settings = Settings()
    settings.setmodule(module, priority="project")
    settings.set("HTTPCACHE_DIR", cache_dir, priority="cmdline")
    settings.set("ROBOTSTXT_OBEY", False, priority="cmdline")
    crawler = get_crawler(_Board, settings_dict=dict(settings.copy_to_dict()))
    spider = _Board.from_crawler(crawler)
    crawler.spider = spider
    manager = DownloaderMiddlewareManager.from_crawler(crawler)
    crawler.signals.send_catch_log(signals.spider_opened, spider=spider)
    server = _CookieGatedServer()

    def fetch() -> Response:
        # A Request coming back is the engine's cue to schedule it again.
        current: Request = Request(URL)
        for _ in range(5):
            outcome: list[object] = []
            manager.download(server.download, current, spider).addBoth(outcome.append)
            if not outcome:
                raise AssertionError("the download never settled")
            result = outcome[0]
            if isinstance(result, Failure):
                result.raiseException()
            if isinstance(result, Response):
                return result
            assert isinstance(result, Request)
            current = result
        raise AssertionError("the request was retried without ever being answered")

    return fetch, server, crawler.settings


class TestDownloadSettings(unittest.TestCase):
    def tearDown(self) -> None:
        importlib.reload(settings_module)

    def test_429_setting_a_cookie_is_retried_with_it(self) -> None:
        for cache_enabled in (False, True):
            with (
                self.subTest(cache_enabled=cache_enabled),
                tempfile.TemporaryDirectory() as cache_dir,
            ):
                fetch, server, crawler_settings = _crawl(cache_enabled, cache_dir)
                self.assertEqual(
                    crawler_settings.getbool("HTTPCACHE_ENABLED"), cache_enabled
                )
                response = fetch()
                self.assertEqual(response.status, 200)
                self.assertEqual(len(server.requests), 2)
                self.assertEqual(server.requests[1].headers.get("Cookie"), COOKIE)
                if cache_enabled:
                    # The cache holds what the retry returned, not the 429.
                    self.assertEqual(fetch().status, 200)
                    self.assertEqual(len(server.requests), 2)


class TestRenderingSettings(unittest.TestCase):
    def test_rendered_requests_use_scrapy_playwright_as_the_crawler(self) -> None:
        module = importlib.reload(settings_module)
        handler = "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler"
        self.assertEqual(module.DOWNLOAD_HANDLERS, {"http": handler, "https": handler})
        self.assertEqual(
            module.TWISTED_REACTOR,
            "twisted.internet.asyncioreactor.AsyncioSelectorReactor",
        )
        self.assertEqual(module.PLAYWRIGHT_BROWSER_TYPE, "chromium")
        self.assertEqual(module.PLAYWRIGHT_WAIT_UNTIL, "networkidle")
        self.assertEqual(module.PLAYWRIGHT_MAX_CONTEXTS, 1)
        self.assertEqual(module.PLAYWRIGHT_MAX_PAGES_PER_CONTEXT, 1)
        self.assertTrue(module.PLAYWRIGHT_LAUNCH_OPTIONS["headless"])
        self.assertEqual(
            module.PLAYWRIGHT_CONTEXTS["default"]["user_agent"], module.USER_AGENT
        )


if __name__ == "__main__":
    unittest.main()
